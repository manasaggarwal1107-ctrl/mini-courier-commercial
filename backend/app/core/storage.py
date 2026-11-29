"""Object storage abstraction for proof-of-delivery files.

Binary files are never stored in PostgreSQL; only metadata (``stored_objects``).

Backends:
* ``LocalDevObjectStorage`` writes to a local directory. It is a DEVELOPMENT/TEST
  convenience only: the factory refuses it in preview/production, and every
  object it stores is labelled ``local_dev``.
* ``UnconfiguredObjectStorage`` (default outside development/test) rejects uploads
  with a clear "not configured" error instead of pretending to store files.
* ``S3CompatibleObjectStorage`` (Phase 12) speaks the S3 REST API with AWS
  Signature V4 (no SDK dependency): private PUT/GET/DELETE and short-lived
  presigned GET URLs. Works with AWS S3, Cloudflare R2, MinIO, Backblaze B2, ...
  STATUS: IMPLEMENTED - NOT VERIFIED against a live bucket (no bucket or
  credentials were authorised). The signing code is verified against AWS's
  published SigV4 presigned-URL example (tests/test_storage.py).

Business code depends only on the ``ObjectStorage`` protocol; provider settings
live in ``COURIER_OBJECT_STORAGE_*`` environment variables. Keys are server
generated and always prefixed with the owning organization id. Storage failures
surface as 503 ``storage_unavailable`` - never as a fake success.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol

from ..errors import ApiError

_KEY = re.compile(r"^[a-z0-9][a-z0-9/_.-]{0,199}$")
MAX_PROOF_BYTES = 700_000
ALLOWED_CONTENT_TYPES = ("image/png", "image/jpeg")


class ObjectStorage(Protocol):
    backend: str

    def put(self, key: str, data: bytes, content_type: str) -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...


def validate_object_key(key: str) -> str:
    if not _KEY.match(key) or ".." in key or "//" in key:
        raise ValueError("invalid object key")
    return key


class UnconfiguredObjectStorage:
    backend = "unconfigured"

    def put(self, key: str, data: bytes, content_type: str) -> None:
        raise ApiError(503, "storage_not_configured",
                       "File storage is not configured for this environment; proof files cannot be uploaded")

    def get(self, key: str) -> bytes:
        raise ApiError(503, "storage_not_configured", "File storage is not configured for this environment")

    def delete(self, key: str) -> None:
        raise ApiError(503, "storage_not_configured", "File storage is not configured for this environment")


class LocalDevObjectStorage:
    backend = "local_dev"

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        validate_object_key(key)
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise ValueError("object key escapes the storage root")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise ValueError("object already exists")
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        path = self._path(key)
        if not path.is_file():
            raise ApiError(404, "file_not_found", "File not found")
        return path.read_bytes()

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.is_file():
            path.unlink()


# ------------------------------------------------------------ S3-compatible
def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _quote(value: str, safe: str = "-_.~") -> str:
    return urllib.parse.quote(value, safe=safe)


@dataclass(frozen=True)
class S3Config:
    endpoint: str                  # e.g. https://s3.eu-west-1.amazonaws.com
    bucket: str
    region: str
    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)
    path_style: bool = True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect not followed", headers, fp)


class S3CompatibleObjectStorage:
    backend = "s3"

    def __init__(self, config: S3Config, *, timeout_s: float = 10.0, opener=None) -> None:
        if not config.endpoint.startswith("https://"):
            raise RuntimeError("COURIER_OBJECT_STORAGE_ENDPOINT must use https")
        self.config, self.timeout_s = config, timeout_s
        self._open = opener or urllib.request.build_opener(_NoRedirect).open   # never follow redirects

    def _host_and_path(self, key: str) -> tuple[str, str]:
        host = urllib.parse.urlparse(self.config.endpoint).netloc
        if self.config.path_style:
            return host, f"/{self.config.bucket}/{_quote(key, '/-_.~')}"
        return f"{self.config.bucket}.{host}", f"/{_quote(key, '/-_.~')}"

    def _signing_key(self, date: str) -> bytes:
        k = _hmac(("AWS4" + self.config.secret_access_key).encode(), date)
        for part in (self.config.region, "s3", "aws4_request"):
            k = _hmac(k, part)
        return k

    def presign(self, method: str, key: str, expires_s: int, now: Optional[datetime] = None,
                *, validate_key: bool = True) -> str:
        """AWS SigV4 query-string presigned URL (UNSIGNED-PAYLOAD, host header only)."""
        if not 1 <= expires_s <= 604800:
            raise ValueError("expiry out of range")
        now = now or datetime.now(timezone.utc)
        amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        host, path = self._host_and_path(validate_object_key(key) if validate_key else key)
        scope = f"{date}/{self.config.region}/s3/aws4_request"
        params = {"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{self.config.access_key_id}/{scope}",
                  "X-Amz-Date": amz_date, "X-Amz-Expires": str(expires_s), "X-Amz-SignedHeaders": "host"}
        query = "&".join(f"{_quote(k)}={_quote(v)}" for k, v in sorted(params.items()))
        canonical = "\n".join([method, path, query, f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"])
        to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        signature = hmac.new(self._signing_key(date), to_sign.encode(), hashlib.sha256).hexdigest()
        scheme = urllib.parse.urlparse(self.config.endpoint).scheme
        return f"{scheme}://{host}{path}?{query}&X-Amz-Signature={signature}"

    def _request(self, method: str, key: str, data: bytes | None = None, content_type: str | None = None) -> bytes:
        req = urllib.request.Request(self.presign(method, key, 300), data=data, method=method)
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with self._open(req, timeout=self.timeout_s) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ApiError(404, "file_not_found", "File not found") from None
            raise ApiError(503, "storage_unavailable", "File storage is temporarily unavailable") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ApiError(503, "storage_unavailable", "File storage is temporarily unavailable") from None

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self._request("PUT", key, data, content_type)

    def get(self, key: str) -> bytes:
        return self._request("GET", key)

    def delete(self, key: str) -> None:
        self._request("DELETE", key)

    def signed_download_url(self, key: str, expires_s: int = 300) -> str:
        if expires_s > 900:
            raise ValueError("download URLs are limited to 15 minutes")
        return self.presign("GET", key, expires_s)


_S3_ENV = {"endpoint": "COURIER_OBJECT_STORAGE_ENDPOINT", "bucket": "COURIER_OBJECT_STORAGE_BUCKET",
           "region": "COURIER_OBJECT_STORAGE_REGION", "access_key_id": "COURIER_OBJECT_STORAGE_ACCESS_KEY_ID",
           "secret_access_key": "COURIER_OBJECT_STORAGE_SECRET_ACCESS_KEY"}


def _s3_from_env() -> S3CompatibleObjectStorage:
    values = {k: os.getenv(v, "") for k, v in _S3_ENV.items()}
    missing = [_S3_ENV[k] for k, v in values.items() if not v]
    if missing:
        raise RuntimeError(f"COURIER_OBJECT_STORAGE=s3 requires: {', '.join(missing)}")
    return S3CompatibleObjectStorage(S3Config(
        path_style=os.getenv("COURIER_OBJECT_STORAGE_PATH_STYLE", "true").lower() != "false", **values))


def build_storage(environment: str, backend: str | None, root: str | None) -> ObjectStorage:
    if backend == "s3":
        return _s3_from_env()
    if backend in (None, "", "local_dev"):
        if environment in {"development", "test"}:
            return LocalDevObjectStorage(root or Path(__file__).resolve().parents[2] / ".local-object-store")
        if backend == "local_dev":
            raise RuntimeError("COURIER_OBJECT_STORAGE=local_dev is not allowed in preview/production")
        return UnconfiguredObjectStorage()
    if backend == "none":
        return UnconfiguredObjectStorage()
    raise RuntimeError(f"Unknown object storage backend '{backend}'")


PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"


def sniff_image(data: bytes, declared: str) -> str:
    """Accept only real PNG/JPEG bytes matching the declared type."""
    if data.startswith(PNG) and declared == "image/png":
        return declared
    if data.startswith(JPEG) and declared == "image/jpeg":
        return declared
    raise ApiError(422, "invalid_file", "Only PNG or JPEG images are accepted and the content must match the type")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
