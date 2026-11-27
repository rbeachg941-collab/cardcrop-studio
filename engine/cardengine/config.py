from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def _int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class EbaySettings:
    environment: str
    client_id: str
    client_secret: str
    ru_name: str
    marketplace_id: str
    category_id: str
    currency: str
    merchant_location_key: str
    location_postal_code: str
    location_country: str
    fulfillment_policy_id: str
    payment_policy_id: str
    return_policy_id: str
    use_marketplace_insights: bool

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def sandbox(self) -> bool:
        return self.environment == "sandbox"

    @property
    def api_base(self) -> str:
        return "https://api.sandbox.ebay.com" if self.sandbox else "https://api.ebay.com"

    @property
    def media_base(self) -> str:
        return "https://apim.sandbox.ebay.com" if self.sandbox else "https://apim.ebay.com"

    @property
    def auth_base(self) -> str:
        return "https://auth.sandbox.ebay.com" if self.sandbox else "https://auth.ebay.com"


@dataclass(frozen=True)
class Settings:
    database_url: str
    api_key: str
    data_dir: Path
    storage_backend: str
    s3_bucket: str
    s3_endpoint: str
    s3_region: str
    s3_prefix: str
    blob_token: str
    blob_access: str
    inline_budget_s: int
    seg_model_path: Path
    upscale_model_path: Path
    upscale_min_side: int
    ocr_engine: str
    workers: int
    max_attempts: int
    lock_timeout_s: int
    max_upload_bytes: int
    ebay: EbaySettings = field(repr=False)


def on_vercel() -> bool:
    return bool(_env("VERCEL"))


def load_settings() -> Settings:
    data_dir = Path(_env("ENGINE_DATA_DIR", "/tmp/cardcrop-engine" if on_vercel() else str(ENGINE_ROOT / "data")))
    models = ENGINE_ROOT / "models"
    public_models = ENGINE_ROOT.parent / "public" / "models"
    blob_token = _env("BLOB_READ_WRITE_TOKEN")
    if _env("ENGINE_STORAGE"):
        storage_backend = _env("ENGINE_STORAGE")
    elif _env("ENGINE_S3_BUCKET"):
        storage_backend = "s3"
    elif blob_token:
        storage_backend = "blob"
    else:
        storage_backend = "local"
    return Settings(
        database_url=_env("ENGINE_DATABASE_URL") or _env("DATABASE_URL") or f"sqlite:///{data_dir / 'engine.db'}",
        api_key=_env("ENGINE_API_KEY"),
        data_dir=data_dir,
        storage_backend=storage_backend,
        s3_bucket=_env("ENGINE_S3_BUCKET"),
        s3_endpoint=_env("ENGINE_S3_ENDPOINT"),
        s3_region=_env("ENGINE_S3_REGION", "auto"),
        s3_prefix=_env("ENGINE_S3_PREFIX", "cardcrop"),
        blob_token=blob_token,
        blob_access=_env("ENGINE_BLOB_ACCESS", "private"),
        inline_budget_s=_int("ENGINE_INLINE_BUDGET_S", 200 if on_vercel() else 0),
        seg_model_path=Path(_env("ENGINE_SEG_MODEL", str(models / "card-seg.onnx"))),
        upscale_model_path=Path(_env("ENGINE_UPSCALE_MODEL", str(public_models / "realesr-general-x4v3.onnx"))),
        upscale_min_side=_int("ENGINE_UPSCALE_MIN_SIDE", 0),
        ocr_engine=_env("ENGINE_OCR", "rapidocr"),
        workers=_int("ENGINE_WORKERS", 0 if on_vercel() else 2),
        max_attempts=_int("ENGINE_MAX_ATTEMPTS", 3),
        lock_timeout_s=_int("ENGINE_LOCK_TIMEOUT_S", 600),
        max_upload_bytes=_int("ENGINE_MAX_UPLOAD_BYTES", 40 * 1024 * 1024),
        ebay=EbaySettings(
            environment=_env("EBAY_ENV", "production").lower(),
            client_id=_env("EBAY_CLIENT_ID"),
            client_secret=_env("EBAY_CLIENT_SECRET"),
            ru_name=_env("EBAY_RU_NAME"),
            marketplace_id=_env("EBAY_MARKETPLACE_ID", "EBAY_US"),
            category_id=_env("EBAY_CATEGORY_ID", "261328"),
            currency=_env("EBAY_CURRENCY", "USD"),
            merchant_location_key=_env("EBAY_MERCHANT_LOCATION_KEY", "cardcrop-default"),
            location_postal_code=_env("EBAY_LOCATION_POSTAL_CODE"),
            location_country=_env("EBAY_LOCATION_COUNTRY", "US"),
            fulfillment_policy_id=_env("EBAY_FULFILLMENT_POLICY_ID"),
            payment_policy_id=_env("EBAY_PAYMENT_POLICY_ID"),
            return_policy_id=_env("EBAY_RETURN_POLICY_ID"),
            use_marketplace_insights=_bool("EBAY_MARKETPLACE_INSIGHTS", False),
        ),
    )


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def reload_settings() -> Settings:
    global _settings
    _settings = load_settings()
    return _settings
