from __future__ import annotations

import json

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from cardengine import config
from cardengine.ebay import client as ebay_client
from cardengine.handlers import HANDLERS
from cardengine.jobqueue import run_one
from cardengine.main import app

from .conftest import WRESTLER_CARD, card_face, encode_jpeg, place_on_background

TILTED = np.array([[300, 250], [830, 320], [780, 1090], [230, 1010]], np.float32)


def drain() -> int:
    count = 0
    while run_one("test-worker", HANDLERS):
        count += 1
    return count


class FakeEbay:
    """Answers the eBay REST endpoints the engine calls and records every request."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body: dict = {}
        if request.content and request.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(request.content)
        self.requests.append((request.method, path, body))
        if path == "/identity/v1/oauth2/token":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            if form["grant_type"] == "authorization_code":
                return httpx.Response(
                    200,
                    json={"access_token": "user-at", "expires_in": 7200, "refresh_token": "user-rt", "refresh_token_expires_in": 47304000},
                )
            return httpx.Response(200, json={"access_token": "app-at", "expires_in": 7200})
        if path == "/buy/browse/v1/item_summary/search":
            assert request.headers["authorization"] == "Bearer app-at"
            items = [
                {
                    "itemId": f"v1|{i}|0",
                    "title": f"2023 Panini Prizm WWE Roman Reigns #12 RC {i}",
                    "price": {"value": str(p), "currency": "USD"},
                    "shippingOptions": [{"shippingCost": {"value": "1.00"}}],
                    "itemWebUrl": f"https://www.ebay.com/itm/{i}",
                }
                for i, p in enumerate([8.0, 9.5, 10.0, 11.0, 12.0])
            ]
            items.append({"itemId": "v1|lot|0", "title": "Roman Reigns lot of 10 cards 2023", "price": {"value": "30", "currency": "USD"}})
            return httpx.Response(200, json={"itemSummaries": items})
        if path == "/commerce/media/v1_beta/image/create_image_from_file":
            assert b'name="image"' in request.content
            n = sum(1 for r in self.requests if r[1] == path)
            return httpx.Response(201, headers={"Location": f"https://apim.ebay.com/commerce/media/v1_beta/image/img{n}"})
        if path.startswith("/commerce/media/v1_beta/image/img"):
            return httpx.Response(200, json={"imageUrl": f"https://i.ebayimg.com/images/g/{path.rsplit('/', 1)[1]}/s-l1600.jpg"})
        if path.startswith("/sell/inventory/v1/location/"):
            return httpx.Response(
                404 if request.method == "GET" else 204,
                json={"errors": [{"errorId": 25805, "message": "not found"}]} if request.method == "GET" else None,
            )
        if path.startswith("/sell/account/v1/"):
            kind = path.rsplit("/", 1)[1].replace("_policy", "")
            key = {"fulfillment": "fulfillmentPolicies", "payment": "paymentPolicies", "return": "returnPolicies"}[kind]
            return httpx.Response(200, json={key: [{f"{kind}PolicyId": f"{kind}-1", "name": f"{kind} default"}]})
        if path.startswith("/sell/inventory/v1/inventory_item/"):
            assert request.headers["content-language"] == "en-US"
            return httpx.Response(204)
        if path == "/sell/inventory/v1/offer" and request.method == "GET":
            return httpx.Response(404, json={"errors": [{"errorId": 25713, "message": "This Offer is not available."}]})
        if path == "/sell/inventory/v1/offer":
            return httpx.Response(201, json={"offerId": "9000123"})
        if path == "/sell/inventory/v1/offer/9000123/publish":
            return httpx.Response(200, json={"listingId": "110555666777"})
        return httpx.Response(500, json={"errors": [{"message": f"unexpected {request.method} {path}"}]})


@pytest.fixture
def fake_ebay(monkeypatch):
    monkeypatch.setenv("EBAY_CLIENT_ID", "CardCrop-app-PRD")
    monkeypatch.setenv("EBAY_CLIENT_SECRET", "secret")
    monkeypatch.setenv("EBAY_RU_NAME", "CardCrop-RuName")
    monkeypatch.setenv("EBAY_LOCATION_POSTAL_CODE", "10001")
    config.reload_settings()
    fake = FakeEbay()
    ebay_client._client = ebay_client.EbayClient(transport=httpx.MockTransport(fake))
    return fake


def upload(api: TestClient, images: list[bytes], pairing: str = "none") -> dict:
    files = [("files", (f"card{i}.jpg", data, "image/jpeg")) for i, data in enumerate(images)]
    response = api.post("/v1/batches", files=files, data={"name": "Saturday show pickups", "pairing": pairing})
    assert response.status_code == 200, response.text
    return response.json()


def test_engine_key_is_enforced(monkeypatch):
    monkeypatch.setenv("ENGINE_API_KEY", "k" * 32)
    config.reload_settings()
    with TestClient(app) as api:
        assert api.get("/v1/inventory").status_code == 401
        assert api.get("/v1/inventory", headers={"X-Engine-Key": "k" * 32}).status_code == 200
        assert api.get("/health").status_code == 200


def test_photo_to_published_ebay_listing(fake_ebay):
    photo = encode_jpeg(place_on_background(card_face(WRESTLER_CARD), TILTED))
    with TestClient(app) as api:
        batch = upload(api, [photo])
        assert batch["status"] == "queued" and len(batch["job_ids"]) == 1

        original_id = batch["original_ids"][0]
        original = api.get(f"/v1/assets/{original_id}")
        assert original.content == photo
        assert original.headers["x-asset-kind"] == "original"

        assert drain() == 2  # process + comps
        detail = api.get(f"/v1/batches/{batch['id']}").json()
        assert detail["status"] == "done"
        assert [j["kind"] for j in detail["job_list"]] == ["process", "comps"]
        item = detail["item_list"][0]
        assert item["fields"]["wrestler"] == "Roman Reigns"
        assert item["fields"]["year"] == 2023
        assert item["fields"]["set"] == "Prizm WWE"
        assert item["fields"]["rookie"] is True
        assert item["front_original_id"] == original_id

        full = api.get(f"/v1/inventory/{item['id']}").json()
        assert full["detection"]["front"]["method"] in {"opencv", "yolo-seg", "yolo-seg+opencv", "opencv+yolo-seg"}
        assert full["qc"]["status"] in {"pass", "review"}
        enhanced = api.get(f"/v1/assets/{item['front_image_id']}")
        assert enhanced.headers["x-asset-kind"] == "enhanced"
        assert full["comps_summary"]["active"]["count"] == 5
        assert all("lot" not in c["title"].lower() for c in full["comparables"])
        assert full["suggested_price"] == 9.99

        patched = api.patch(
            f"/v1/inventory/{item['id']}",
            json={"fields": {"card_number": "12"}, "condition": {"type": "ungraded", "card_condition": "near_mint_or_better"}},
        )
        assert patched.status_code == 200 and patched.json()["confidence"]["card_number"] == 1.0

        listing = api.post(f"/v1/inventory/{item['id']}/listing", params={"rebuild": True}).json()
        assert listing["title"] == "2023 Panini Prizm WWE Roman Reigns #12 RC"
        assert listing["price"] == 9.99
        assert listing["aspects"]["Sport"] == ["Wrestling"]

        assert api.post(f"/v1/listings/{listing['id']}/publish").status_code == 409
        connect = api.get("/v1/ebay/connect").json()["url"]
        assert connect.startswith("https://auth.ebay.com/oauth2/authorize?client_id=CardCrop-app-PRD")
        state = httpx.URL(connect).params["state"]
        assert api.post("/v1/ebay/callback", json={"code": "c", "state": "forged.state.sig"}).status_code == 400
        assert api.post("/v1/ebay/callback", json={"code": "v^1.1#code", "state": state}).json()["connected"] is True

        edited = api.patch(f"/v1/listings/{listing['id']}", json={"price": 11.5, "title": listing["title"]}).json()
        assert edited["status"] == "draft"
        approved = api.post(f"/v1/listings/{listing['id']}/approve")
        assert approved.status_code == 200, approved.text
        queued = api.post(f"/v1/listings/{listing['id']}/publish")
        assert queued.status_code == 200
        assert drain() == 1

        published = api.get(f"/v1/inventory/{item['id']}").json()
        assert published["status"] == "listed"
        assert published["listing"]["status"] == "published"
        assert published["listing"]["ebay_listing_id"] == "110555666777"

    calls = {(m, p): b for m, p, b in fake_ebay.requests}
    inventory = next(b for (m, p), b in calls.items() if p.startswith("/sell/inventory/v1/inventory_item/"))
    assert inventory["condition"] == "USED_VERY_GOOD"
    assert inventory["conditionDescriptors"] == [{"name": "40001", "values": ["400010"]}]
    assert inventory["product"]["imageUrls"] == ["https://i.ebayimg.com/images/g/img1/s-l1600.jpg"]
    assert inventory["product"]["aspects"]["Player/Athlete"] == ["Roman Reigns"]
    offer = calls[("POST", "/sell/inventory/v1/offer")]
    assert offer["categoryId"] == "261328"
    assert offer["pricingSummary"]["price"] == {"value": "11.50", "currency": "USD"}
    assert offer["listingPolicies"] == {
        "fulfillmentPolicyId": "fulfillment-1",
        "paymentPolicyId": "payment-1",
        "returnPolicyId": "return-1",
    }
    assert ("POST", "/sell/inventory/v1/location/cardcrop-default") in calls


def test_front_back_pairing_makes_one_item(fake_ebay):
    front = encode_jpeg(place_on_background(card_face(WRESTLER_CARD), TILTED))
    back = encode_jpeg(
        place_on_background(
            card_face([("© 2023 PANINI AMERICA", 0.8, 120), ("ROMAN REIGNS", 0.9, 200), ("12", 1.0, 60)], color=(200, 200, 200)),
            TILTED,
            seed=9,
        )
    )
    with TestClient(app) as api:
        assert api.post("/v1/batches", files=[("files", ("a.jpg", front, "image/jpeg"))], data={"pairing": "alternate"}).status_code == 400
        batch = upload(api, [front, back], pairing="alternate")
        drain()
        items = api.get(f"/v1/batches/{batch['id']}").json()["item_list"]
        assert len(items) == 1
        assert items[0]["back_image_id"] and items[0]["back_original_id"] == batch["original_ids"][1]
        assert items[0]["fields"]["year"] == 2023


def test_photos_can_be_added_one_request_at_a_time():
    photo = encode_jpeg(place_on_background(card_face(WRESTLER_CARD), TILTED))
    other = encode_jpeg(place_on_background(card_face(WRESTLER_CARD, color=(40, 90, 160)), TILTED, seed=4))
    with TestClient(app) as api:
        batch = api.post("/v1/batches", data={"name": "Phone dump", "pairing": "alternate"}).json()
        assert batch["photos"] == 0 and batch["status"] == "queued"
        url = f"/v1/batches/{batch['id']}/photos"
        assert api.post(url, files=[("files", ("a.jpg", photo, "image/jpeg"))]).status_code == 400
        added = api.post(url, files=[("files", ("a.jpg", photo, "image/jpeg")), ("files", ("b.jpg", other, "image/jpeg"))]).json()
        assert added["photos"] == 2 and len(added["job_ids"]) == 1
        assert api.post("/v1/batches/missing/photos", files=[("files", ("a.jpg", photo, "image/jpeg"))]).status_code == 404
        drain()
        detail = api.get(f"/v1/batches/{batch['id']}").json()
        assert detail["items"] == 1
        item = api.get(f"/v1/inventory/{detail['item_list'][0]['id']}").json()
        assert "not configured" in item["comps_summary"]["skipped"]


def test_publish_failure_is_recorded_and_not_retried(fake_ebay):
    photo = encode_jpeg(place_on_background(card_face(WRESTLER_CARD), TILTED))
    with TestClient(app) as api:
        batch = upload(api, [photo])
        drain()
        item = api.get(f"/v1/batches/{batch['id']}").json()["item_list"][0]
        listing = api.post(f"/v1/inventory/{item['id']}/listing").json()
        api.patch(f"/v1/listings/{listing['id']}", json={"price": 5})
        assert api.post(f"/v1/listings/{listing['id']}/approve", params={"override_qc": True}).status_code == 200
        state = httpx.URL(api.get("/v1/ebay/connect").json()["url"]).params["state"]
        api.post("/v1/ebay/callback", json={"code": "x", "state": state})

        original = fake_ebay.__call__

        def reject_offer(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/sell/inventory/v1/offer" and request.method == "POST":
                return httpx.Response(
                    400,
                    json={
                        "errors": [
                            {"errorId": 25007, "longMessage": "Please add at least one valid shipping service option to your listing."}
                        ]
                    },
                )
            return original(request)

        ebay_client._client = ebay_client.EbayClient(transport=httpx.MockTransport(reject_offer))
        api.post(f"/v1/listings/{listing['id']}/publish")
        assert drain() == 1
        failed = api.get(f"/v1/inventory/{item['id']}").json()
        assert failed["listing"]["status"] == "failed"
        assert "25007" in failed["listing"]["error"]
        assert failed["jobs"][0]["status"] == "failed" and failed["jobs"][0]["attempts"] == 1


def test_health_reports_models_and_ocr():
    with TestClient(app) as api:
        health = api.get("/health").json()
    assert health["ok"] is True
    assert health["database"] == "sqlite"
    assert "rapidocr" in health["ocr_engines"]
    assert health["yolo_seg"]["path"] == "card-seg.onnx"


def test_reference_lists_ebay_condition_values():
    with TestClient(app) as api:
        ref = api.get("/v1/reference").json()
    assert ref["title_limit"] == 80
    assert "PSA" in ref["graders"] and "BECKETT" not in ref["graders"]
    assert ref["grades"][0] == "10" and "Authentic" in ref["grades"]
    assert ref["card_conditions"][0] == {"value": "near_mint_or_better", "label": "Near Mint or Better"}


def test_status_read_drains_queue_when_inline_budget_is_set(monkeypatch):
    from cardengine import config, main
    from cardengine.db import Job, session_scope
    from cardengine.jobqueue import enqueue

    monkeypatch.setenv("ENGINE_INLINE_BUDGET_S", "30")
    config.reload_settings()
    seen: list[int] = []
    monkeypatch.setitem(main.HANDLERS, "comps", lambda job, stage: seen.append(job.id) or {"ok": True})
    job_id = enqueue("comps", {})
    try:
        with TestClient(app) as api:
            assert api.get("/v1/batches").status_code == 200
        assert seen == [job_id]
        with session_scope() as session:
            assert session.get(Job, job_id).status == "done"
    finally:
        monkeypatch.delenv("ENGINE_INLINE_BUDGET_S")
        config.reload_settings()
