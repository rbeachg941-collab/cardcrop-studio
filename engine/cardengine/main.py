from __future__ import annotations

import hmac
import ipaddress
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from . import __version__
from .config import get_settings
from .db import Asset, Batch, Comparable, InventoryItem, Job, Listing, session_scope, utcnow
from .ebay.client import EbayError, EbayNotConfigured, EbayNotConnected, get_client
from .handlers import HANDLERS, draft_listing
from .jobqueue import WorkerPool, drain, enqueue
from .pipeline.ocr import available_engines
from .pipeline.segment_yolo import get_segmenter, segmenter_status
from .storage import load_bytes, store_bytes
from .wrestling.listing import TITLE_LIMIT, ebay_condition
from .wrestling.reference import GRADE_IDS, GRADERS, UNGRADED_CONDITIONS, UNGRADED_LABELS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
pool: WorkerPool | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    global pool
    cfg = get_settings()
    get_segmenter(cfg.seg_model_path)
    if cfg.workers > 0:
        pool = WorkerPool(HANDLERS, cfg.workers)
        pool.start()
    yield
    if pool is not None:
        pool.stop()
        pool = None


app = FastAPI(title="CardCrop Engine", version=__version__, lifespan=lifespan)


def require_key(request: Request) -> None:
    key = get_settings().api_key
    if key:
        supplied = request.headers.get("x-engine-key", "")
        if not hmac.compare_digest(supplied.encode(), key.encode()):
            raise HTTPException(401, "invalid engine key")
        return
    host = request.client.host if request.client else ""
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        if host in {"testclient", "localhost"}:
            return
    raise HTTPException(401, "ENGINE_API_KEY is not set; only loopback clients are allowed")


Auth = Depends(require_key)


def iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def job_json(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "stage": job.stage,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "error": (job.error or "").split("\n")[0] or None,
        "result": job.result,
        "payload": job.payload,
        "created_at": iso(job.created_at),
        "finished_at": iso(job.finished_at),
    }


def item_summary(item: InventoryItem) -> dict[str, Any]:
    values = item.fields.get("values", {})
    return {
        "id": item.id,
        "sku": item.sku,
        "batch_id": item.batch_id,
        "status": item.status,
        "qc_status": item.qc.get("status"),
        "qc_reasons": (item.qc.get("front") or {}).get("reasons", []) + ((item.qc.get("back") or {}).get("reasons", [])),
        "fields": values,
        "confidence": item.fields.get("confidence", {}),
        "condition": item.condition,
        "suggested_price": item.suggested_price,
        "front_image_id": item.front_image_id,
        "back_image_id": item.back_image_id,
        "front_original_id": item.front_original_id,
        "back_original_id": item.back_original_id,
        "created_at": iso(item.created_at),
        "updated_at": iso(item.updated_at),
    }


def listing_json(listing: Listing) -> dict[str, Any]:
    return {
        "id": listing.id,
        "item_id": listing.item_id,
        "status": listing.status,
        "title": listing.title,
        "description": listing.description,
        "price": listing.price,
        "currency": listing.currency,
        "quantity": listing.quantity,
        "category_id": listing.category_id,
        "aspects": listing.aspects,
        "condition": listing.condition,
        "ebay_offer_id": listing.ebay_offer_id,
        "ebay_listing_id": listing.ebay_listing_id,
        "error": listing.error,
        "approved_at": iso(listing.approved_at),
        "published_at": iso(listing.published_at),
        "updated_at": iso(listing.updated_at),
    }


def batch_progress(session: Any, batch: Batch) -> dict[str, Any]:
    rows = session.execute(select(Job.kind, Job.status, func.count()).where(Job.batch_id == batch.id).group_by(Job.kind, Job.status)).all()
    counts: dict[str, dict[str, int]] = {}
    for kind, status, count in rows:
        counts.setdefault(kind, {})[status] = count
    process = counts.get("process", {})
    total = sum(process.values())
    finished = process.get("done", 0) + process.get("failed", 0)
    if total and finished == total:
        status = "done" if not process.get("failed") else ("failed" if process.get("failed") == total else "partial")
    elif process.get("running") or finished:
        status = "processing"
    else:
        status = "queued"
    items = session.scalar(select(func.count()).select_from(InventoryItem).where(InventoryItem.batch_id == batch.id))
    return {
        "id": batch.id,
        "name": batch.name,
        "pairing": batch.pairing,
        "status": status,
        "photos": batch.total,
        "jobs": counts,
        "items": items,
        "created_at": iso(batch.created_at),
    }


@app.get("/health")
def health() -> dict[str, Any]:
    cfg = get_settings()
    db_ok = True
    queue: dict[str, int] = {}
    try:
        with session_scope() as session:
            session.execute(text("select 1"))
            for status, count in session.execute(select(Job.status, func.count()).group_by(Job.status)).all():
                queue[status] = count
    except Exception:  # noqa: BLE001 - reported as a status
        db_ok = False
    ebay = get_client()
    return {
        "ok": db_ok,
        "version": __version__,
        "database": cfg.database_url.split(":", 1)[0],
        "storage": cfg.storage_backend,
        "yolo_seg": {"path": cfg.seg_model_path.name, **segmenter_status()},
        "ocr_engines": available_engines(),
        "workers": cfg.workers,
        "queue": queue,
        "ebay": {"configured": ebay.cfg.configured, "environment": ebay.cfg.environment, "insights": ebay.cfg.use_marketplace_insights},
        "auth": "key" if cfg.api_key else "loopback-only",
    }


async def _read_uploads(files: list[UploadFile], pairing: str) -> list[tuple[str, bytes]]:
    cfg = get_settings()
    if not files:
        raise HTTPException(400, "attach at least one image")
    if pairing == "alternate" and len(files) % 2:
        raise HTTPException(400, "front/back pairing needs an even number of photos")
    payloads = []
    for upload in files:
        data = await upload.read()
        if len(data) > cfg.max_upload_bytes:
            raise HTTPException(413, f"{upload.filename} is larger than {cfg.max_upload_bytes} bytes")
        payloads.append((upload.filename or "upload", data))
    return payloads


def _ingest(batch_id: str, payloads: list[tuple[str, bytes]], pairing: str) -> dict[str, Any]:
    with session_scope() as session:
        batch = session.get(Batch, batch_id)
        if batch is None:
            raise HTTPException(404, "batch not found")
        originals = []
        for filename, data in payloads:
            try:
                originals.append(store_bytes(session, "original", data, filename).asset)
            except ValueError as error:
                raise HTTPException(415, f"{filename}: {error}") from error
        batch.total += len(payloads)
        asset_ids = [a.id for a in originals]

    pairs = (
        [(asset_ids[i], asset_ids[i + 1]) for i in range(0, len(asset_ids), 2)]
        if pairing == "alternate"
        else [(a, None) for a in asset_ids]
    )
    job_ids = [enqueue("process", {"front_asset_id": front, "back_asset_id": back}, batch_id=batch_id) for front, back in pairs]
    with session_scope() as session:
        batch = session.get(Batch, batch_id)
        assert batch is not None
        return {**batch_progress(session, batch), "job_ids": job_ids, "original_ids": asset_ids}


@app.get("/v1/reference", dependencies=[Auth])
def reference() -> dict[str, Any]:
    return {
        "title_limit": TITLE_LIMIT,
        "graders": sorted(set(GRADERS) - {"BECKETT"}),
        "grades": list(GRADE_IDS),
        "card_conditions": [{"value": k, "label": UNGRADED_LABELS[k]} for k in UNGRADED_CONDITIONS],
    }


@app.post("/v1/batches", dependencies=[Auth])
async def create_batch(
    files: list[UploadFile] = File(default=[]),
    name: str = Form(""),
    pairing: Literal["none", "alternate"] = Form("none"),
) -> dict[str, Any]:
    """Create a batch. Files are optional so large uploads can follow one photo (or pair) at a time."""
    payloads = await _read_uploads(files, pairing) if files else []
    with session_scope() as session:
        batch = Batch(name=name.strip() or f"Batch {utcnow():%Y-%m-%d %H:%M}", pairing=pairing, total=0)
        session.add(batch)
        session.flush()
        batch_id = batch.id
    if not payloads:
        with session_scope() as session:
            batch = session.get(Batch, batch_id)
            assert batch is not None
            return {**batch_progress(session, batch), "job_ids": [], "original_ids": []}
    return _ingest(batch_id, payloads, pairing)


@app.post("/v1/batches/{batch_id}/photos", dependencies=[Auth])
async def add_photos(batch_id: str, files: list[UploadFile] = File(...)) -> dict[str, Any]:
    with session_scope() as session:
        batch = session.get(Batch, batch_id)
        if batch is None:
            raise HTTPException(404, "batch not found")
        pairing = batch.pairing
    return _ingest(batch_id, await _read_uploads(files, pairing), pairing)


def _pump_inline() -> None:
    cfg = get_settings()
    if pool is None and cfg.inline_budget_s > 0:
        drain(HANDLERS, cfg.inline_budget_s)


@app.get("/v1/batches", dependencies=[Auth])
def list_batches(limit: int = Query(25, le=100)) -> dict[str, Any]:
    _pump_inline()
    with session_scope() as session:
        batches = session.scalars(select(Batch).order_by(Batch.created_at.desc()).limit(limit)).all()
        return {"batches": [batch_progress(session, b) for b in batches]}


@app.get("/v1/batches/{batch_id}", dependencies=[Auth])
def get_batch(batch_id: str) -> dict[str, Any]:
    _pump_inline()
    with session_scope() as session:
        batch = session.get(Batch, batch_id)
        if batch is None:
            raise HTTPException(404, "batch not found")
        jobs = session.scalars(select(Job).where(Job.batch_id == batch_id).order_by(Job.id)).all()
        items = session.scalars(select(InventoryItem).where(InventoryItem.batch_id == batch_id).order_by(InventoryItem.created_at)).all()
        return {
            **batch_progress(session, batch),
            "job_list": [job_json(j) for j in jobs],
            "item_list": [item_summary(i) for i in items],
        }


@app.post("/v1/jobs/{job_id}/retry", dependencies=[Auth])
def retry_job(job_id: int) -> dict[str, Any]:
    with session_scope() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "job not found")
        if job.status != "failed":
            raise HTTPException(409, f"job is {job.status}")
        job.status, job.attempts, job.error, job.run_after, job.finished_at = "queued", 0, None, utcnow(), None
        return job_json(job)


@app.get("/v1/assets/{asset_id}", dependencies=[Auth])
def get_asset(asset_id: str, request: Request) -> Response:
    with session_scope() as session:
        asset = session.get(Asset, asset_id)
        if asset is None:
            raise HTTPException(404, "asset not found")
        session.expunge(asset)
    etag = f'"{asset.sha256}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=31536000, immutable", "X-Asset-Kind": asset.kind}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(load_bytes(asset), media_type=asset.content_type, headers=headers)


@app.get("/v1/inventory", dependencies=[Auth])
def list_inventory(
    status: str | None = None,
    q: str | None = None,
    batch_id: str | None = None,
    limit: int = Query(50, le=200),
    offset: int = 0,
) -> dict[str, Any]:
    with session_scope() as session:
        query = select(InventoryItem)
        if status:
            query = query.where(InventoryItem.status == status)
        if batch_id:
            query = query.where(InventoryItem.batch_id == batch_id)
        items = session.scalars(query.order_by(InventoryItem.created_at.desc())).all()
        if q:
            needle = q.lower()
            items = [i for i in items if needle in (i.sku + " " + " ".join(str(v) for v in i.fields.get("values", {}).values())).lower()]
        total = len(items)
        counts = dict(session.execute(select(InventoryItem.status, func.count()).group_by(InventoryItem.status)).all())
        return {"total": total, "counts": counts, "items": [item_summary(i) for i in items[offset : offset + limit]]}


@app.get("/v1/inventory/{item_id}", dependencies=[Auth])
def get_item(item_id: str) -> dict[str, Any]:
    with session_scope() as session:
        item = session.get(InventoryItem, item_id)
        if item is None:
            raise HTTPException(404, "item not found")
        comps = session.scalars(select(Comparable).where(Comparable.item_id == item_id).order_by(Comparable.price)).all()
        listing = session.scalar(select(Listing).where(Listing.item_id == item_id))
        jobs = session.scalars(select(Job).where(Job.kind.in_(["comps", "publish"])).order_by(Job.id.desc()).limit(200)).all()
        related = [j for j in jobs if j.payload.get("item_id") == item_id or (listing and j.payload.get("listing_id") == listing.id)]
        return {
            **item_summary(item),
            "detection": item.detection,
            "qc": item.qc,
            "ocr": item.ocr,
            "evidence": item.fields.get("evidence", {}),
            "notes": item.notes,
            "quantity": item.quantity,
            "cost_basis": item.cost_basis,
            "comps_summary": item.comps_summary,
            "comparables": [
                {
                    "id": c.id,
                    "source": c.source,
                    "title": c.title,
                    "price": c.price,
                    "shipping": c.shipping,
                    "currency": c.currency,
                    "condition": c.condition,
                    "sold_at": iso(c.sold_at),
                    "url": c.url,
                    "image_url": c.image_url,
                    "included": bool(c.included),
                }
                for c in comps
            ],
            "listing": listing_json(listing) if listing else None,
            "jobs": [job_json(j) for j in related[:10]],
        }


class ConditionIn(BaseModel):
    type: Literal["ungraded", "graded"]
    card_condition: Literal["near_mint_or_better", "excellent", "very_good", "poor"] | None = None
    grader: str | None = None
    grade: str | None = None
    cert_number: str | None = Field(None, max_length=30)


class ItemPatch(BaseModel):
    fields: dict[str, Any] | None = None
    condition: ConditionIn | None = None
    notes: str | None = None
    quantity: int | None = Field(None, ge=1, le=999)
    cost_basis: float | None = Field(None, ge=0)
    status: Literal["needs_review", "ready", "sold", "archived"] | None = None


def _validate_condition(condition: ConditionIn) -> dict[str, Any]:
    data = condition.model_dump(exclude_none=True)
    if condition.type == "graded":
        if (condition.grader or "").upper() not in GRADERS:
            raise HTTPException(422, f"grader must be one of {sorted(GRADERS)}")
        if condition.grade not in GRADE_IDS:
            raise HTTPException(422, f"grade must be one of {list(GRADE_IDS)}")
        data["grader"] = condition.grader.upper() if condition.grader else None
        data.pop("card_condition", None)
    else:
        data["card_condition"] = condition.card_condition or "near_mint_or_better"
        if data["card_condition"] not in UNGRADED_CONDITIONS:
            raise HTTPException(422, "unknown card condition")
        for key in ("grader", "grade", "cert_number"):
            data.pop(key, None)
    return data


@app.patch("/v1/inventory/{item_id}", dependencies=[Auth])
def patch_item(item_id: str, patch: ItemPatch) -> dict[str, Any]:
    with session_scope() as session:
        item = session.get(InventoryItem, item_id)
        if item is None:
            raise HTTPException(404, "item not found")
        if patch.fields is not None:
            values = dict(item.fields.get("values", {}))
            confidence = dict(item.fields.get("confidence", {}))
            for key, value in patch.fields.items():
                if value in (None, ""):
                    values.pop(key, None)
                    confidence.pop(key, None)
                else:
                    values[key] = value
                    confidence[key] = 1.0
            item.fields = {**item.fields, "values": values, "confidence": confidence}
        if patch.condition is not None:
            item.condition = _validate_condition(patch.condition)
        if patch.notes is not None:
            item.notes = patch.notes
        if patch.quantity is not None:
            item.quantity = patch.quantity
        if patch.cost_basis is not None:
            item.cost_basis = patch.cost_basis
        if patch.status is not None:
            item.status = patch.status
        session.flush()
        return item_summary(item)


@app.post("/v1/inventory/{item_id}/comps", dependencies=[Auth])
def refresh_comps(item_id: str) -> dict[str, Any]:
    with session_scope() as session:
        item = session.get(InventoryItem, item_id)
        if item is None:
            raise HTTPException(404, "item not found")
        batch_id = item.batch_id
    return {"job_id": enqueue("comps", {"item_id": item_id}, batch_id=batch_id, priority=50)}


@app.post("/v1/inventory/{item_id}/listing", dependencies=[Auth])
def create_listing(item_id: str, rebuild: bool = False) -> dict[str, Any]:
    cfg = get_settings()
    with session_scope() as session:
        item = session.get(InventoryItem, item_id)
        if item is None:
            raise HTTPException(404, "item not found")
        existing = session.scalar(select(Listing).where(Listing.item_id == item_id))
        if existing and existing.status in {"publishing", "published"}:
            raise HTTPException(409, f"listing is {existing.status}")
        if existing and not rebuild:
            return listing_json(existing)
        fresh = draft_listing(item, cfg.ebay.category_id, cfg.ebay.currency)
        if existing:
            for attr in ("title", "description", "price", "currency", "quantity", "category_id", "aspects", "condition"):
                setattr(existing, attr, getattr(fresh, attr))
            existing.status, existing.error, existing.approved_at = "draft", None, None
            listing = existing
        else:
            session.add(fresh)
            listing = fresh
        session.flush()
        return listing_json(listing)


@app.get("/v1/listings", dependencies=[Auth])
def list_listings(status: str | None = None) -> dict[str, Any]:
    with session_scope() as session:
        query = select(Listing, InventoryItem).join(InventoryItem, InventoryItem.id == Listing.item_id)
        if status:
            query = query.where(Listing.status == status)
        rows = session.execute(query.order_by(Listing.updated_at.desc())).all()
        return {"listings": [{**listing_json(row), "item": item_summary(item)} for row, item in rows]}


class ListingPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=TITLE_LIMIT)
    description: str | None = None
    price: float | None = Field(None, gt=0, le=1_000_000)
    quantity: int | None = Field(None, ge=1, le=999)
    aspects: dict[str, list[str]] | None = None
    condition: ConditionIn | None = None


@app.patch("/v1/listings/{listing_id}", dependencies=[Auth])
def patch_listing(listing_id: str, patch: ListingPatch) -> dict[str, Any]:
    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            raise HTTPException(404, "listing not found")
        if listing.status in {"publishing", "published"}:
            raise HTTPException(409, f"listing is {listing.status}")
        for key in ("title", "description", "price", "quantity", "aspects"):
            value = getattr(patch, key)
            if value is not None:
                setattr(listing, key, value)
        if patch.condition is not None:
            listing.condition = _validate_condition(patch.condition)
        listing.status, listing.approved_at = "draft", None
        session.flush()
        return listing_json(listing)


def listing_problems(listing: Listing, item: InventoryItem) -> list[str]:
    problems = []
    if not listing.title.strip():
        problems.append("title is empty")
    if len(listing.title) > TITLE_LIMIT:
        problems.append(f"title is longer than {TITLE_LIMIT} characters")
    if not listing.price or listing.price <= 0:
        problems.append("price is not set")
    if not item.front_image_id:
        problems.append("no front photo")
    if not (listing.aspects.get("Player/Athlete") or [""])[0]:
        problems.append("wrestler (Player/Athlete) is missing")
    try:
        ebay_condition(listing.condition)
    except ValueError as error:
        problems.append(str(error))
    if item.qc.get("status") == "fail":
        problems.append("photo failed quality control: " + "; ".join((item.qc.get("front") or {}).get("reasons", [])))
    return problems


@app.post("/v1/listings/{listing_id}/approve", dependencies=[Auth])
def approve_listing(listing_id: str, override_qc: bool = False) -> dict[str, Any]:
    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            raise HTTPException(404, "listing not found")
        item = session.get(InventoryItem, listing.item_id)
        assert item is not None
        problems = [p for p in listing_problems(listing, item) if not (override_qc and p.startswith("photo failed"))]
        if problems:
            raise HTTPException(422, {"problems": problems})
        listing.status, listing.approved_at, listing.error = "approved", utcnow(), None
        session.flush()
        return listing_json(listing)


@app.post("/v1/listings/{listing_id}/publish", dependencies=[Auth])
def publish_listing(listing_id: str) -> dict[str, Any]:
    client = get_client()
    if not client.cfg.configured:
        raise HTTPException(503, "eBay is not configured (EBAY_CLIENT_ID, EBAY_CLIENT_SECRET)")
    if not client.connection()["connected"]:
        raise HTTPException(409, "connect an eBay seller account first")
    with session_scope() as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            raise HTTPException(404, "listing not found")
        if listing.status not in {"approved", "failed"}:
            raise HTTPException(409, f"listing is {listing.status}; approve it first")
        if listing.status == "failed" and listing.approved_at is None:
            raise HTTPException(409, "re-approve the listing after editing")
        listing.status = "publishing"
        item = session.get(InventoryItem, listing.item_id)
        batch_id = item.batch_id if item else None
    return {"job_id": enqueue("publish", {"listing_id": listing_id}, batch_id=batch_id, priority=10, max_attempts=3)}


@app.get("/v1/ebay/status", dependencies=[Auth])
def ebay_status() -> dict[str, Any]:
    client = get_client()
    status = {"configured": client.cfg.configured, "has_ru_name": bool(client.cfg.ru_name), **client.connection()}
    status["marketplace_id"] = client.cfg.marketplace_id
    status["category_id"] = client.cfg.category_id
    return status


@app.get("/v1/ebay/connect", dependencies=[Auth])
def ebay_connect() -> dict[str, str]:
    try:
        return {"url": get_client().consent_url()}
    except EbayNotConfigured as error:
        raise HTTPException(503, str(error)) from error


class CallbackIn(BaseModel):
    code: str
    state: str


@app.post("/v1/ebay/callback", dependencies=[Auth])
def ebay_callback(body: CallbackIn) -> dict[str, Any]:
    client = get_client()
    if not client.verify_state(body.state):
        raise HTTPException(400, "state is invalid or expired; start the connection again")
    try:
        client.exchange_code(body.code)
    except EbayError as error:
        raise HTTPException(502, str(error)) from error
    return client.connection()


@app.delete("/v1/ebay/connection", dependencies=[Auth])
def ebay_disconnect() -> dict[str, Any]:
    client = get_client()
    client.disconnect()
    return client.connection()


@app.get("/v1/ebay/policies", dependencies=[Auth])
def ebay_policies() -> dict[str, Any]:
    try:
        return get_client().policies()
    except (EbayNotConfigured, EbayNotConnected) as error:
        raise HTTPException(409, str(error)) from error
    except EbayError as error:
        raise HTTPException(502, str(error)) from error


@app.get("/v1/ebay/aspects", dependencies=[Auth])
def ebay_aspects(category_id: str | None = None) -> dict[str, Any]:
    try:
        return {"aspects": get_client().category_aspects(category_id)}
    except EbayNotConfigured as error:
        raise HTTPException(503, str(error)) from error
    except EbayError as error:
        raise HTTPException(502, str(error)) from error
