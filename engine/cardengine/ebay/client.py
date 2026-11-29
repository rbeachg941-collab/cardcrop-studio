from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from ..config import EbaySettings, get_settings
from ..db import EbayToken, session_scope, utcnow

APP_SCOPE = "https://api.ebay.com/oauth/api_scope"
INSIGHTS_SCOPE = "https://api.ebay.com/oauth/api_scope/buy.marketplace.insights"
USER_SCOPES = [
    APP_SCOPE,
    "https://api.ebay.com/oauth/api_scope/sell.inventory",
    "https://api.ebay.com/oauth/api_scope/sell.account",
]


class EbayError(Exception):
    def __init__(self, status: int, message: str, body: Any = None) -> None:
        super().__init__(f"eBay {status}: {message}")
        self.status = status
        self.body = body


class EbayNotConfigured(Exception):
    pass


class EbayNotConnected(Exception):
    pass


def _raise_for(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    try:
        body = response.json()
    except ValueError:
        body = response.text
    message = response.text[:500]
    if isinstance(body, dict):
        errors = body.get("errors") or []
        if errors:
            message = "; ".join(f"{e.get('errorId', '')} {e.get('longMessage') or e.get('message', '')}".strip() for e in errors)
        elif body.get("error_description"):
            message = f"{body.get('error')}: {body['error_description']}"
    raise EbayError(response.status_code, message, body)


class EbayClient:
    def __init__(self, cfg: EbaySettings | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.cfg = cfg or get_settings().ebay
        self.http = httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), transport=transport)
        self._app_token: tuple[str, float] | None = None
        self._lock = threading.Lock()

    def _require(self) -> None:
        if not self.cfg.configured:
            raise EbayNotConfigured("set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET")

    def _basic(self) -> str:
        raw = f"{self.cfg.client_id}:{self.cfg.client_secret}".encode()
        return "Basic " + base64.b64encode(raw).decode()

    def _token_request(self, data: dict[str, str]) -> dict[str, Any]:
        self._require()
        response = self.http.post(
            f"{self.cfg.api_base}/identity/v1/oauth2/token",
            data=data,
            headers={"Authorization": self._basic(), "Content-Type": "application/x-www-form-urlencoded"},
        )
        _raise_for(response)
        return response.json()

    # ---- application token (Browse, Insights, Taxonomy) ----
    def app_token(self) -> str:
        with self._lock:
            if self._app_token and self._app_token[1] > time.time() + 60:
                return self._app_token[0]
            scopes = [APP_SCOPE] + ([INSIGHTS_SCOPE] if self.cfg.use_marketplace_insights else [])
            body = self._token_request({"grant_type": "client_credentials", "scope": " ".join(scopes)})
            self._app_token = (body["access_token"], time.time() + int(body.get("expires_in", 7200)))
            return self._app_token[0]

    # ---- seller consent (Sell APIs) ----
    def _state_key(self) -> bytes:
        return (get_settings().api_key or self.cfg.client_secret).encode()

    def consent_url(self) -> str:
        self._require()
        if not self.cfg.ru_name:
            raise EbayNotConfigured("set EBAY_RU_NAME to the RuName from the eBay developer portal")
        nonce = f"{int(time.time())}.{secrets.token_urlsafe(12)}"
        signature = hmac.new(self._state_key(), nonce.encode(), hashlib.sha256).hexdigest()[:32]
        query = urlencode(
            {
                "client_id": self.cfg.client_id,
                "redirect_uri": self.cfg.ru_name,
                "response_type": "code",
                "scope": " ".join(USER_SCOPES),
                "state": f"{nonce}.{signature}",
            },
            quote_via=quote,
        )
        return f"{self.cfg.auth_base}/oauth2/authorize?{query}"

    def verify_state(self, state: str, max_age_s: int = 900) -> bool:
        try:
            issued, token, signature = state.split(".", 2)
        except ValueError:
            return False
        expected = hmac.new(self._state_key(), f"{issued}.{token}".encode(), hashlib.sha256).hexdigest()[:32]
        return hmac.compare_digest(expected, signature) and time.time() - int(issued) <= max_age_s

    def exchange_code(self, code: str) -> None:
        body = self._token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": self.cfg.ru_name})
        now = utcnow()
        with session_scope() as session:
            row = session.get(EbayToken, self.cfg.environment) or EbayToken(environment=self.cfg.environment)
            row.refresh_token = body["refresh_token"]
            row.refresh_expires_at = now + timedelta(seconds=int(body.get("refresh_token_expires_in", 0) or 0))
            row.access_token = body["access_token"]
            row.access_expires_at = now + timedelta(seconds=int(body.get("expires_in", 7200)))
            row.scopes = " ".join(USER_SCOPES)
            session.merge(row)

    def connection(self) -> dict[str, Any]:
        with session_scope() as session:
            row = session.get(EbayToken, self.cfg.environment)
            if row is None:
                return {"connected": False, "environment": self.cfg.environment}
            return {
                "connected": True,
                "environment": self.cfg.environment,
                "refresh_expires_at": row.refresh_expires_at.isoformat() if row.refresh_expires_at else None,
            }

    def disconnect(self) -> None:
        with session_scope() as session:
            row = session.get(EbayToken, self.cfg.environment)
            if row is not None:
                session.delete(row)

    def user_token(self) -> str:
        with self._lock, session_scope() as session:
            row = session.get(EbayToken, self.cfg.environment)
            if row is None:
                raise EbayNotConnected("connect an eBay seller account first")
            expires = row.access_expires_at
            if expires is not None and expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            if row.access_token and expires and expires > utcnow() + timedelta(seconds=60):
                return row.access_token
            body = self._token_request({"grant_type": "refresh_token", "refresh_token": row.refresh_token, "scope": " ".join(USER_SCOPES)})
            row.access_token = body["access_token"]
            row.access_expires_at = utcnow() + timedelta(seconds=int(body.get("expires_in", 7200)))
            return row.access_token

    # ---- generic calls ----
    def _headers(self, token: str, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "X-EBAY-C-MARKETPLACE-ID": self.cfg.marketplace_id,
        }
        headers.update(extra or {})
        return headers

    def sell(self, method: str, path: str, json: Any = None, params: dict[str, Any] | None = None) -> httpx.Response:
        extra = {"Content-Language": "en-US", "Content-Type": "application/json"} if json is not None else {"Content-Language": "en-US"}
        response = self.http.request(
            method, f"{self.cfg.api_base}{path}", json=json, params=params, headers=self._headers(self.user_token(), extra)
        )
        _raise_for(response)
        return response

    # ---- market data ----
    def search_sold(self, query: str, limit: int = 50) -> list[dict[str, Any]]:
        response = self.http.get(
            f"{self.cfg.api_base}/buy/marketplace_insights/v1_beta/item_sales/search",
            params={"q": query, "category_ids": self.cfg.category_id, "limit": limit},
            headers=self._headers(self.app_token()),
        )
        _raise_for(response)
        out = []
        for item in response.json().get("itemSales", []):
            price = item.get("lastSoldPrice") or {}
            if not price.get("value"):
                continue
            out.append(
                {
                    "source": "ebay_sold",
                    "external_id": item.get("itemId", ""),
                    "title": item.get("title", ""),
                    "price": float(price["value"]),
                    "currency": price.get("currency", self.cfg.currency),
                    "shipping": None,
                    "condition": item.get("condition"),
                    "sold_at": item.get("lastSoldDate"),
                    "url": item.get("itemWebUrl"),
                    "image_url": (item.get("image") or {}).get("imageUrl"),
                }
            )
        return out

    def search_active(self, query: str, limit: int = 50) -> list[dict[str, Any]]:
        response = self.http.get(
            f"{self.cfg.api_base}/buy/browse/v1/item_summary/search",
            params={
                "q": query,
                "category_ids": self.cfg.category_id,
                "limit": limit,
                "filter": "buyingOptions:{FIXED_PRICE}",
            },
            headers=self._headers(self.app_token()),
        )
        _raise_for(response)
        out = []
        for item in response.json().get("itemSummaries", []):
            price = item.get("price") or {}
            if not price.get("value"):
                continue
            shipping = None
            for option in item.get("shippingOptions") or []:
                cost = (option.get("shippingCost") or {}).get("value")
                if cost is not None:
                    shipping = float(cost)
                    break
            out.append(
                {
                    "source": "ebay_active",
                    "external_id": item.get("itemId", ""),
                    "title": item.get("title", ""),
                    "price": float(price["value"]),
                    "currency": price.get("currency", self.cfg.currency),
                    "shipping": shipping,
                    "condition": item.get("condition"),
                    "sold_at": None,
                    "url": item.get("itemWebUrl"),
                    "image_url": (item.get("image") or {}).get("imageUrl"),
                }
            )
        return out

    def category_aspects(self, category_id: str | None = None) -> list[dict[str, Any]]:
        tree = self.http.get(
            f"{self.cfg.api_base}/commerce/taxonomy/v1/get_default_category_tree_id",
            params={"marketplace_id": self.cfg.marketplace_id},
            headers=self._headers(self.app_token()),
        )
        _raise_for(tree)
        tree_id = tree.json()["categoryTreeId"]
        response = self.http.get(
            f"{self.cfg.api_base}/commerce/taxonomy/v1/category_tree/{tree_id}/get_item_aspects_for_category",
            params={"category_id": category_id or self.cfg.category_id},
            headers=self._headers(self.app_token()),
        )
        _raise_for(response)
        aspects = []
        for aspect in response.json().get("aspects", []):
            constraint = aspect.get("aspectConstraint", {})
            aspects.append(
                {
                    "name": aspect.get("localizedAspectName"),
                    "required": bool(constraint.get("aspectRequired")),
                    "mode": constraint.get("aspectMode"),
                    "cardinality": constraint.get("itemToAspectCardinality"),
                    "values": [v.get("localizedValue") for v in aspect.get("aspectValues", [])[:50]],
                }
            )
        return aspects

    # ---- media ----
    def upload_image(self, data: bytes, filename: str, content_type: str) -> str:
        response = self.http.post(
            f"{self.cfg.media_base}/commerce/media/v1_beta/image/create_image_from_file",
            files={"image": (filename, data, content_type)},
            headers={"Authorization": f"Bearer {self.user_token()}"},
        )
        _raise_for(response)
        location = response.headers.get("Location") or response.headers.get("location")
        body: dict[str, Any] = {}
        if response.content:
            try:
                body = response.json()
            except ValueError:
                body = {}
        if body.get("imageUrl"):
            return str(body["imageUrl"])
        if not location:
            raise EbayError(response.status_code, "createImageFromFile returned no Location header")
        detail = self.http.get(location, headers={"Authorization": f"Bearer {self.user_token()}", "Accept": "application/json"})
        _raise_for(detail)
        return str(detail.json()["imageUrl"])

    # ---- account + inventory ----
    def policies(self) -> dict[str, list[dict[str, str]]]:
        out: dict[str, list[dict[str, str]]] = {}
        for kind, key, id_key in (
            ("fulfillment", "fulfillmentPolicies", "fulfillmentPolicyId"),
            ("payment", "paymentPolicies", "paymentPolicyId"),
            ("return", "returnPolicies", "returnPolicyId"),
        ):
            body = self.sell("GET", f"/sell/account/v1/{kind}_policy", params={"marketplace_id": self.cfg.marketplace_id}).json()
            out[kind] = [{"id": p[id_key], "name": p.get("name", "")} for p in body.get(key, [])]
        return out

    def resolve_policies(self) -> dict[str, str]:
        chosen = {
            "fulfillmentPolicyId": self.cfg.fulfillment_policy_id,
            "paymentPolicyId": self.cfg.payment_policy_id,
            "returnPolicyId": self.cfg.return_policy_id,
        }
        if all(chosen.values()):
            return chosen
        available = self.policies()
        for field, kind in (("fulfillmentPolicyId", "fulfillment"), ("paymentPolicyId", "payment"), ("returnPolicyId", "return")):
            if not chosen[field]:
                if not available[kind]:
                    raise EbayError(400, f"no {kind} business policy on this eBay account; create one in Seller Hub")
                chosen[field] = available[kind][0]["id"]
        return chosen

    def ensure_location(self) -> str:
        key = self.cfg.merchant_location_key
        try:
            self.sell("GET", f"/sell/inventory/v1/location/{quote(key)}")
            return key
        except EbayError as error:
            if error.status != 404:
                raise
        if not self.cfg.location_postal_code:
            raise EbayNotConfigured("set EBAY_LOCATION_POSTAL_CODE so an inventory location can be created")
        self.sell(
            "POST",
            f"/sell/inventory/v1/location/{quote(key)}",
            json={
                "location": {"address": {"postalCode": self.cfg.location_postal_code, "country": self.cfg.location_country}},
                "locationTypes": ["WAREHOUSE"],
                "merchantLocationStatus": "ENABLED",
                "name": "CardCrop Studio",
            },
        )
        return key

    def put_inventory_item(self, sku: str, body: dict[str, Any]) -> None:
        self.sell("PUT", f"/sell/inventory/v1/inventory_item/{quote(sku)}", json=body)

    def upsert_offer(self, offer: dict[str, Any]) -> str:
        existing = None
        try:
            found = self.sell(
                "GET", "/sell/inventory/v1/offer", params={"sku": offer["sku"], "marketplace_id": offer["marketplaceId"]}
            ).json()
            existing = next(iter(found.get("offers") or []), None)
        except EbayError as error:
            if error.status != 404:
                raise
        if existing:
            offer_id = existing["offerId"]
            update = {k: v for k, v in offer.items() if k not in {"sku", "marketplaceId", "format"}}
            self.sell("PUT", f"/sell/inventory/v1/offer/{offer_id}", json=update)
            return str(offer_id)
        return str(self.sell("POST", "/sell/inventory/v1/offer", json=offer).json()["offerId"])

    def publish_offer(self, offer_id: str) -> str:
        return str(self.sell("POST", f"/sell/inventory/v1/offer/{offer_id}/publish", json={}).json()["listingId"])

    def close(self) -> None:
        self.http.close()


_client: EbayClient | None = None


def get_client() -> EbayClient:
    global _client
    if _client is None:
        _client = EbayClient()
    return _client


def reset_client() -> None:
    global _client
    if _client is not None:
        _client.close()
    _client = None


def iso_to_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
