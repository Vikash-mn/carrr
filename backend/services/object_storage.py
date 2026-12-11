from dataclasses import dataclass
from functools import lru_cache
import logging
from pathlib import PurePosixPath
from urllib.parse import quote, urlsplit, urlunsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.config import Settings, get_settings

logger = logging.getLogger("catrent.storage")

ALLOWED_IMAGE_CONTENT_TYPES: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
ALLOWED_IMAGE_EXTENSIONS: frozenset[str] = frozenset(ALLOWED_IMAGE_CONTENT_TYPES.values())


class ObjectStorageError(RuntimeError):
    """Raised when object storage is unconfigured or an S3 operation fails."""


class ObjectNotFoundError(ObjectStorageError):
    """Raised when an object key does not exist in object storage."""


@dataclass(frozen=True, slots=True)
class StoredObject:
    """Object payload and metadata returned from object storage."""

    body: bytes
    content_type: str
    content_length: int


def is_legacy_local_path(value: str | None) -> bool:
    """Return True when a stored image_path refers to a legacy local /uploads/ file."""
    return bool(value and value.startswith("/uploads/"))


def is_s3_object_key(value: str | None) -> bool:
    """Return True when a stored image_path is a relative S3 object key."""
    if not value or value.startswith("/") or value.lower().startswith(("http://", "https://")):
        return False
    if "\\" in value or "?" in value or "#" in value:
        return False
    pure = PurePosixPath(value)
    if pure.is_absolute() or not pure.parts:
        return False
    return not any(part in {"", ".", ".."} for part in pure.parts)


def build_public_object_url(object_key: str, *, endpoint_url: str, bucket: str) -> str:
    """Build the path-style public HTTPS URL for a Neon public_read bucket object."""
    if not is_s3_object_key(object_key):
        raise ObjectStorageError("Object key is invalid.")
    clean_bucket = bucket.strip()
    if not clean_bucket or "/" in clean_bucket or "\\" in clean_bucket:
        raise ObjectStorageError("Object storage bucket name is invalid.")
    clean_endpoint = endpoint_url.strip().rstrip("/")
    parsed = urlsplit(clean_endpoint)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ObjectStorageError("Object storage endpoint URL is invalid.")
    base_path = parsed.path.rstrip("/")
    encoded_bucket = quote(clean_bucket, safe="")
    encoded_key = quote(object_key, safe="/")
    full_path = f"{base_path}/{encoded_bucket}/{encoded_key}"
    return urlunsplit((parsed.scheme, parsed.netloc, full_path, "", ""))


def image_csp_source(settings: Settings | None = None) -> str | None:
    """Return the scheme://host origin of the Neon S3 endpoint for CSP img-src."""
    cfg = settings or get_settings()
    endpoint = str(getattr(cfg, "neon_s3_endpoint", "") or "").strip()
    if not endpoint:
        return None
    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        return None
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def resolve_image_url(stored_path: str | None, settings: Settings | None = None) -> str:
    """Resolve a stored CarImage.image_path (legacy /uploads/ or S3 object key) into a browser URL."""
    if not stored_path:
        return ""
    if is_legacy_local_path(stored_path) or stored_path.lower().startswith(("https://", "http://")):
        return stored_path
    cfg = settings or get_settings()
    bucket = str(getattr(cfg, "neon_s3_bucket", "") or "").strip()
    endpoint = str(getattr(cfg, "neon_s3_endpoint", "") or "").strip().rstrip("/")
    if not bucket or not endpoint:
        raise ObjectStorageError(
            "Neon object storage public URL settings (NEON_S3_BUCKET, NEON_S3_ENDPOINT) are not configured."
        )
    return build_public_object_url(stored_path, endpoint_url=endpoint, bucket=bucket)


@lru_cache(maxsize=4)
def _build_s3_client(
    endpoint_url: str,
    region_name: str,
    access_key_id: str,
    secret_access_key: str,
):
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=region_name or "us-east-2",
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


class S3ObjectStorage:
    """S3-compatible object storage adapter configured for Neon public_read buckets."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str,
        region_name: str,
        access_key_id: str,
        secret_access_key: str,
    ) -> None:
        self.bucket = bucket.strip()
        self.endpoint_url = endpoint_url.strip().rstrip("/")
        self._client = _build_s3_client(
            self.endpoint_url,
            region_name.strip() or "us-east-2",
            access_key_id.strip(),
            secret_access_key.strip(),
        )

    def public_url(self, key: str) -> str:
        """Return the persistent public URL for an object key in this bucket."""
        return build_public_object_url(key, endpoint_url=self.endpoint_url, bucket=self.bucket)

    def put(self, key: str, content: bytes, content_type: str) -> str:
        """Validate and upload image bytes to the bucket, returning its public URL."""
        if not is_s3_object_key(key):
            raise ObjectStorageError("Object key is invalid.")
        expected_ext = ALLOWED_IMAGE_CONTENT_TYPES.get(content_type)
        if not expected_ext or PurePosixPath(key).suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
            raise ObjectStorageError("Unsupported image content type or extension.")
        if not content:
            raise ObjectStorageError("Image content cannot be empty.")
        try:
            self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=content,
                ContentType=content_type,
                CacheControl="public, max-age=31536000, immutable",
            )
        except (BotoCoreError, ClientError) as exc:
            logger.error("Object storage upload failed (%s)", type(exc).__name__)
            raise ObjectStorageError("Unable to store image in object storage.") from exc
        return self.public_url(key)

    def get(self, key: str) -> StoredObject:
        """Download an object and its content metadata from the configured bucket."""
        if not is_s3_object_key(key):
            raise ObjectNotFoundError("Object key is invalid.")
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
            stream = response["Body"]
            try:
                body = stream.read()
            finally:
                stream.close()
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in {"NoSuchKey", "404", "NotFound"} or status == 404:
                raise ObjectNotFoundError("Image object was not found.") from exc
            logger.error("Object storage read failed (%s)", code or type(exc).__name__)
            raise ObjectStorageError("Unable to read image from object storage.") from exc
        except BotoCoreError as exc:
            logger.error("Object storage read failed (%s)", type(exc).__name__)
            raise ObjectStorageError("Unable to read image from object storage.") from exc

        return StoredObject(
            body=body,
            content_type=response.get("ContentType") or "application/octet-stream",
            content_length=len(body),
        )

    def delete(self, key: str) -> None:
        """Delete an S3 object from the configured bucket. Never accepts legacy local paths."""
        if is_legacy_local_path(key) or not is_s3_object_key(key):
            raise ObjectStorageError("Refusing to delete non-S3 path from object storage.")
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            logger.error("Object storage delete failed (%s)", type(exc).__name__)
            raise ObjectStorageError("Unable to delete image from object storage.") from exc


def get_object_storage(settings: Settings | None = None) -> S3ObjectStorage:
    """Return an S3ObjectStorage instance from application settings."""
    cfg = settings or get_settings()
    bucket = str(getattr(cfg, "neon_s3_bucket", "") or "").strip()
    endpoint = str(getattr(cfg, "neon_s3_endpoint", "") or "").strip().rstrip("/")
    region = str(getattr(cfg, "neon_s3_region", "") or "us-east-2").strip()
    access_key = str(getattr(cfg, "neon_s3_access_key_id", "") or "").strip()
    secret_key = str(getattr(cfg, "neon_s3_secret_access_key", "") or "").strip()
    if not (bucket and endpoint and access_key and secret_key):
        raise ObjectStorageError(
            "Neon object storage is not configured. Set NEON_S3_BUCKET, NEON_S3_ENDPOINT, "
            "NEON_S3_ACCESS_KEY_ID, and NEON_S3_SECRET_ACCESS_KEY."
        )
    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ObjectStorageError("NEON_S3_ENDPOINT must be a valid URL without embedded credentials.")
    return S3ObjectStorage(
        bucket=bucket,
        endpoint_url=endpoint,
        region_name=region,
        access_key_id=access_key,
        secret_access_key=secret_key,
    )
