from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np
from sqlalchemy import delete

from . import comps as comps_mod
from .config import get_settings
from .db import Asset, Comparable, InventoryItem, Job, Listing, session_scope, utcnow
from .ebay.client import EbayError, EbayNotConfigured, EbayNotConnected, get_client, iso_to_datetime
from .jobqueue import PermanentError, enqueue
from .pipeline.enhance import enhance
from .pipeline.ocr import OcrResult, read_card
from .pipeline.quality import assess
from .pipeline.rectify import Detection, detect_cards, rectify
from .storage import load_bytes, load_image, store_image
from .wrestling.listing import build_aspects, build_description, build_title, ebay_condition
from .wrestling.parse import Line, parse_card

log = logging.getLogger("cardengine.handlers")
Stage = Callable[[str], None]


def new_sku() -> str:
    return f"CC-{time.strftime('%y%m%d')}-{secrets.token_hex(3).upper()}"


def _lines(result: OcrResult) -> list[Line]:
    return [Line(o.text, o.confidence, o.height, o.top) for o in result.lines]


def _process_side(image: np.ndarray, detection: Detection, stage: Stage, timings: dict[str, float]) -> dict[str, Any]:
    cfg = get_settings()
    t = time.perf_counter()
    stage("rectify")
    flat = rectify(image, detection.quad)
    timings["rectify"] = timings.get("rectify", 0) + time.perf_counter() - t

    t = time.perf_counter()
    stage("enhance")
    enhanced, enhance_report = enhance(flat, cfg.upscale_model_path, cfg.upscale_min_side)
    timings["enhance"] = timings.get("enhance", 0) + time.perf_counter() - t

    t = time.perf_counter()
    stage("quality")
    report = assess(flat, enhanced, detection)
    timings["quality"] = timings.get("quality", 0) + time.perf_counter() - t

    t = time.perf_counter()
    stage("ocr")
    ocr = read_card(enhanced, cfg.ocr_engine)
    if ocr.rotation == 180:
        enhanced = cv2.rotate(enhanced, cv2.ROTATE_180)
        flat = cv2.rotate(flat, cv2.ROTATE_180)
    timings["ocr"] = timings.get("ocr", 0) + time.perf_counter() - t
    return {"flat": flat, "enhanced": enhanced, "enhance": enhance_report.to_json(), "qc": report, "ocr": ocr}


def _best(detections: list[Detection]) -> Detection:
    return max(detections, key=lambda d: (not d.fallback, d.confidence, abs(cv2.contourArea(d.quad))))


def handle_process(job: Job, stage: Stage) -> dict[str, Any]:
    cfg = get_settings()
    payload = job.payload
    with session_scope() as session:
        front_asset = session.get(Asset, payload["front_asset_id"])
        back_asset = session.get(Asset, payload["back_asset_id"]) if payload.get("back_asset_id") else None
        if front_asset is None:
            raise PermanentError("original image missing")
        session.expunge(front_asset)
        if back_asset is not None:
            session.expunge(back_asset)

    timings: dict[str, float] = {}
    t = time.perf_counter()
    stage("detect")
    front_image = load_image(front_asset)
    front_detections, front_report = detect_cards(front_image, cfg.seg_model_path)
    back_image = load_image(back_asset) if back_asset else None
    back_detections, back_report = detect_cards(back_image, cfg.seg_model_path) if back_image is not None else ([], {})
    timings["detect"] = time.perf_counter() - t

    if back_image is not None:
        pairs: list[tuple[Detection, Detection | None]] = [(_best(front_detections), _best(back_detections))]
    else:
        pairs = [(d, None) for d in front_detections]

    prepared: list[dict[str, Any]] = []
    for front_detection, back_detection in pairs:
        front = _process_side(front_image, front_detection, stage, timings)
        back = _process_side(back_image, back_detection, stage, timings) if back_detection is not None and back_image is not None else None

        stage("identify")
        t = time.perf_counter()
        parsed = parse_card(_lines(front["ocr"]), _lines(back["ocr"]) if back else None)
        timings["identify"] = timings.get("identify", 0) + time.perf_counter() - t

        qc_front = front["qc"].to_json()
        qc_back = back["qc"].to_json() if back else None
        statuses = {qc_front["status"]} | ({qc_back["status"]} if qc_back else set())
        overall = "fail" if "fail" in statuses else ("review" if "review" in statuses else "pass")
        wrestler = parsed.fields.get("wrestler")
        identified = bool(wrestler and wrestler.confidence >= 0.6 and parsed.value("year"))

        condition: dict[str, Any] = {"type": "ungraded", "card_condition": "near_mint_or_better"}
        if parsed.value("grader") and parsed.value("grade"):
            condition = {
                "type": "graded",
                "grader": parsed.value("grader"),
                "grade": parsed.value("grade"),
                "cert_number": parsed.value("cert_number"),
            }
        prepared.append(
            {
                "front": front,
                "back": back,
                "front_detection": front_detection,
                "back_detection": back_detection,
                "qc": {"status": overall, "front": qc_front, "back": qc_back, "enhance": front["enhance"]},
                "fields": parsed.to_json(),
                "condition": condition,
                "ready": overall == "pass" and identified,
            }
        )

    # One transaction for every card in the photo, so a retry never duplicates inventory.
    stage("inventory")
    created: list[str] = []
    with session_scope() as session:
        for card in prepared:
            front, back = card["front"], card["back"]
            front_enhanced = store_image(session, "enhanced", front["enhanced"])
            back_enhanced = store_image(session, "enhanced", back["enhanced"]) if back else None
            item = InventoryItem(
                sku=new_sku(),
                batch_id=job.batch_id,
                status="ready" if card["ready"] else "needs_review",
                front_original_id=front_asset.id,
                back_original_id=back_asset.id if back_asset else None,
                front_image_id=front_enhanced.id,
                back_image_id=back_enhanced.id if back_enhanced else None,
                detection={
                    "front": {**card["front_detection"].to_json(), **front_report},
                    "back": {**card["back_detection"].to_json(), **back_report} if card["back_detection"] else None,
                    "cards_in_photo": len(front_detections),
                },
                qc=card["qc"],
                ocr={"front": front["ocr"].to_json(), "back": back["ocr"].to_json() if back else None},
                fields=card["fields"],
                condition=card["condition"],
            )
            session.add(item)
            session.flush()
            created.append(item.id)

    for item_id in created:
        enqueue("comps", {"item_id": item_id}, batch_id=job.batch_id, priority=200)
    return {"items": created, "timings_s": {k: round(v, 3) for k, v in timings.items()}}


def _skip_comps(item_id: str, reason: str) -> dict[str, Any]:
    with session_scope() as session:
        item = session.get(InventoryItem, item_id)
        if item is not None:
            item.comps_summary = {"skipped": reason, "sold": None, "active": None, "suggested_price": None, "basis": None}
    return {"skipped": reason}


def handle_comps(job: Job, stage: Stage) -> dict[str, Any]:
    item_id = job.payload["item_id"]
    with session_scope() as session:
        item = session.get(InventoryItem, item_id)
        if item is None:
            raise PermanentError("inventory item missing")
        values = dict(item.fields.get("values", {}))
        condition = dict(item.condition)

    client = get_client()
    if not client.cfg.configured:
        return _skip_comps(item_id, "eBay credentials are not configured on the engine (EBAY_CLIENT_ID, EBAY_CLIENT_SECRET)")
    queries = comps_mod.build_queries(values)
    if not queries:
        return _skip_comps(item_id, "wrestler not identified; fill in the fields and refresh comps")

    stage("comps")
    found: list[dict[str, Any]] = []
    used_query = None
    sold_error = None
    for query in queries:
        batch: list[dict[str, Any]] = []
        if client.cfg.use_marketplace_insights:
            try:
                batch.extend(client.search_sold(query))
            except EbayError as error:
                sold_error = str(error)
        batch.extend(client.search_active(query))
        batch = [c for c in batch if comps_mod.relevant(c["title"], values, condition)]
        if len(batch) >= 3 or query == queries[-1]:
            found, used_query = batch, query
            break

    found = comps_mod.drop_outliers(found)
    summary = comps_mod.summarize(found)
    summary["query"] = used_query
    if sold_error:
        summary["sold_error"] = sold_error

    with session_scope() as session:
        session.execute(delete(Comparable).where(Comparable.item_id == item_id))
        for comp in found:
            session.add(
                Comparable(
                    item_id=item_id,
                    source=comp["source"],
                    external_id=comp["external_id"],
                    title=comp["title"][:500],
                    price=comp["price"],
                    shipping=comp.get("shipping"),
                    currency=comp["currency"],
                    condition=comp.get("condition"),
                    sold_at=iso_to_datetime(comp.get("sold_at")),
                    url=comp.get("url"),
                    image_url=comp.get("image_url"),
                    included=1 if comp.get("included", True) else 0,
                )
            )
        item = session.get(InventoryItem, item_id)
        assert item is not None
        item.comps_summary = summary
        item.suggested_price = summary["suggested_price"]
    return {"comparables": len(found), **summary}


def draft_listing(item: InventoryItem, category_id: str, currency: str) -> Listing:
    values = item.fields.get("values", {})
    title = build_title(values, item.condition)
    return Listing(
        item_id=item.id,
        status="draft",
        title=title,
        description=build_description(title, values, item.condition, item.notes),
        price=item.suggested_price,
        currency=currency,
        quantity=item.quantity,
        category_id=category_id,
        aspects=build_aspects(values, item.condition),
        condition=item.condition,
    )


def _ebay_image(asset: Asset) -> str:
    if asset.ebay_image_url:
        return asset.ebay_image_url
    url = get_client().upload_image(load_bytes(asset), f"{asset.sha256[:16]}.jpg", asset.content_type)
    with session_scope() as session:
        row = session.get(Asset, asset.id)
        if row is not None:
            row.ebay_image_url = url
    return url


def handle_publish(job: Job, stage: Stage) -> dict[str, Any]:
    listing_id = job.payload["listing_id"]
    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            raise PermanentError("listing missing")
        if listing.status not in {"approved", "publishing", "failed"}:
            raise PermanentError(f"listing is {listing.status}; approve it first")
        item = session.get(InventoryItem, listing.item_id)
        assert item is not None
        assets = [session.get(Asset, a) for a in (item.front_image_id, item.back_image_id) if a]
        for asset in assets:
            session.expunge(asset)
        listing.status = "publishing"
        sku, snapshot = (
            item.sku,
            {
                "title": listing.title,
                "description": listing.description,
                "price": listing.price,
                "currency": listing.currency,
                "quantity": listing.quantity,
                "category_id": listing.category_id,
                "aspects": listing.aspects,
                "condition": listing.condition,
            },
        )

    client = get_client()
    try:
        if snapshot["price"] is None or snapshot["price"] <= 0:
            raise PermanentError("set a price before publishing")
        stage("images")
        image_urls = [_ebay_image(a) for a in assets if a is not None]
        stage("inventory_item")
        condition = ebay_condition(snapshot["condition"])
        client.put_inventory_item(
            sku,
            {
                "availability": {"shipToLocationAvailability": {"quantity": snapshot["quantity"]}},
                **condition,
                "product": {
                    "title": snapshot["title"],
                    "description": snapshot["description"],
                    "aspects": snapshot["aspects"],
                    "imageUrls": image_urls,
                },
            },
        )
        stage("offer")
        location = client.ensure_location()
        policies = client.resolve_policies()
        offer_id = client.upsert_offer(
            {
                "sku": sku,
                "marketplaceId": client.cfg.marketplace_id,
                "format": "FIXED_PRICE",
                "availableQuantity": snapshot["quantity"],
                "categoryId": snapshot["category_id"],
                "listingDescription": snapshot["description"],
                "listingPolicies": policies,
                "pricingSummary": {"price": {"value": f"{snapshot['price']:.2f}", "currency": snapshot["currency"]}},
                "merchantLocationKey": location,
            }
        )
        stage("publish")
        listing_ebay_id = client.publish_offer(offer_id)
    except (EbayNotConfigured, EbayNotConnected, ValueError, PermanentError) as error:
        _mark_failed(listing_id, str(error))
        raise PermanentError(str(error)) from error
    except EbayError as error:
        _mark_failed(listing_id, str(error))
        if 400 <= error.status < 500 and error.status != 429:
            raise PermanentError(str(error)) from error
        raise

    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        assert listing is not None
        listing.status = "published"
        listing.ebay_offer_id = offer_id
        listing.ebay_listing_id = listing_ebay_id
        listing.published_at = utcnow()
        listing.error = None
        item = session.get(InventoryItem, listing.item_id)
        if item is not None:
            item.status = "listed"
    return {"offer_id": offer_id, "listing_id": listing_ebay_id, "images": len(image_urls)}


def _mark_failed(listing_id: str, message: str) -> None:
    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        if listing is not None:
            listing.status = "failed"
            listing.error = message[:2000]


HANDLERS = {"process": handle_process, "comps": handle_comps, "publish": handle_publish}
