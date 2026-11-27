from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import cv2
import httpx
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import Asset

ALLOWED_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


class StorageBackend(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise ValueError("storage key escapes root")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
        if key.startswith("originals/"):
            os.chmod(path, 0o444)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()


class S3Storage:
    def __init__(self, bucket: str, endpoint: str, region: str, prefix: str) -> None:
        import boto3

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.client = boto3.client("s3", endpoint_url=endpoint or None, region_name=region or None)

    def _key(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def put(self, key: str, data: bytes, content_type: str) -> None:
        if self.exists(key):
            return
        self.client.put_object(
            Bucket=self.bucket,
            Key=self._key(key),
            Body=data,
            ContentType=content_type,
            CacheControl="private, max-age=31536000, immutable",
        )

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise


class BlobStorage:
    """Vercel Blob over its REST API; the store id is the segment after `vercel_blob_rw_` in the token."""

    API_URL = "https://vercel.com/api/blob/"
    API_VERSION = "13"

    def __init__(self, token: str, access: str = "private", client: httpx.Client | None = None) -> None:
        parts = token.split("_")
        if len(parts) < 5 or not token.startswith("vercel_blob_rw_"):
            raise ValueError("BLOB_READ_WRITE_TOKEN is not a Vercel Blob read-write token")
        if access not in {"private", "public"}:
            raise ValueError("ENGINE_BLOB_ACCESS must be private or public")
        self.token = token
        self.store_id = parts[3]
        self.access = access
        self.client = client or httpx.Client(timeout=60)

    def _url(self, key: str) -> str:
        return f"https://{self.store_id}.{self.access}.blob.vercel-storage.com/{key}"

    def _auth(self) -> dict[str, str]:
        return {"authorization": f"Bearer {self.token}", "x-api-version": self.API_VERSION}

    def put(self, key: str, data: bytes, content_type: str) -> None:
        response = self.client.put(
            self.API_URL,
            params={"pathname": key},
            content=data,
            headers={
                **self._auth(),
                "x-vercel-blob-access": self.access,
                "x-content-type": content_type,
                "x-add-random-suffix": "0",
                "x-allow-overwrite": "1",
                "x-cache-control-max-age": "31536000",
            },
        )
        response.raise_for_status()

    def get(self, key: str) -> bytes:
        response = self.client.get(self._url(key), headers=self._auth())
        response.raise_for_status()
        return response.content

    def exists(self, key: str) -> bool:
        response = self.client.head(self._url(key), headers=self._auth())
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return True


_backend: StorageBackend | None = None


def backend() -> StorageBackend:
    global _backend
    if _backend is None:
        cfg = get_settings()
        if cfg.storage_backend == "blob":
            _backend = BlobStorage(cfg.blob_token, cfg.blob_access)
        elif cfg.storage_backend == "s3":
            if not cfg.s3_bucket:
                raise RuntimeError("ENGINE_STORAGE=s3 requires ENGINE_S3_BUCKET")
            _backend = S3Storage(cfg.s3_bucket, cfg.s3_endpoint, cfg.s3_region, cfg.s3_prefix)
        else:
            _backend = LocalStorage(cfg.data_dir / "objects")
    return _backend


def reset_backend() -> None:
    global _backend
    _backend = None


def sniff_content_type(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode_image(data: bytes) -> np.ndarray:
    array = np.frombuffer(data, dtype=np.uint8)
    image = cv2.imdecode(array, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("could not decode image")
    return image


@dataclass
class StoredAsset:
    asset: Asset
    created: bool


def store_bytes(session: Session, kind: str, data: bytes, filename: str | None = None) -> StoredAsset:
    content_type = sniff_content_type(data)
    if content_type is None:
        raise ValueError("unsupported image type; use JPEG, PNG, or WebP")
    sha = hashlib.sha256(data).hexdigest()
    existing = session.scalar(select(Asset).where(Asset.kind == kind, Asset.sha256 == sha))
    if existing is not None:
        return StoredAsset(existing, False)
    image = decode_image(data)
    height, width = image.shape[:2]
    key = f"{'originals' if kind == 'original' else 'derived/' + kind}/{sha[:2]}/{sha}{ALLOWED_TYPES[content_type]}"
    backend().put(key, data, content_type)
    asset = Asset(
        kind=kind,
        sha256=sha,
        content_type=content_type,
        width=width,
        height=height,
        bytes=len(data),
        storage_key=key,
        filename=filename,
    )
    session.add(asset)
    session.flush()
    return StoredAsset(asset, True)


def store_image(session: Session, kind: str, image: np.ndarray, quality: int = 95) -> Asset:
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encode failed")
    return store_bytes(session, kind, encoded.tobytes()).asset


def load_bytes(asset: Asset) -> bytes:
    return backend().get(asset.storage_key)


def load_image(asset: Asset) -> np.ndarray:
    return decode_image(load_bytes(asset))
