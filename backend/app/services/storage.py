from abc import ABC, abstractmethod
from collections.abc import Iterator
from pathlib import Path
import re
from typing import BinaryIO, Optional
from uuid import UUID, uuid4

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import ClientError

from app.core.config import Settings, get_settings


MAX_PRESIGN_EXPIRY_SECONDS = 900
ALLOWED_UPLOAD_EXTENSIONS: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class StorageAccessError(PermissionError):
    """Raised when an object key violates workspace isolation boundaries."""


def validate_upload_file_metadata(filename: str, mime_type: str, byte_size: int, max_bytes: int) -> str:
    """Validate extension, MIME type, and size for M1 document metadata reservation."""
    clean_name = Path(filename).name.strip()
    if not clean_name:
        raise ValueError("Filename cannot be empty.")

    ext = Path(clean_name).suffix.lower()
    expected_mime = ALLOWED_UPLOAD_EXTENSIONS.get(ext)
    if expected_mime is None:
        raise ValueError("Only .pdf and .docx files are supported.")
    if mime_type != expected_mime:
        raise ValueError(f"MIME type does not match extension {ext}.")
    if byte_size <= 0:
        raise ValueError("File size must be greater than zero.")
    if byte_size > max_bytes:
        raise ValueError(f"File exceeds maximum allowed size of {max_bytes} bytes.")
    return ext


def workspace_key_prefix(workspace_id: UUID) -> str:
    return f"workspaces/{workspace_id}/"


def build_workspace_object_key(
    workspace_id: UUID,
    document_id: UUID,
    version_number: int,
    filename: str,
) -> str:
    """Build a collision-safe, traversal-proof, workspace-scoped object key."""
    if version_number < 1:
        raise ValueError("version_number must be >= 1.")
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise ValueError("Unsupported file extension for object key.")
    safe_stem = _SAFE_FILENAME_RE.sub("_", Path(filename).stem)[:48].strip("._") or "document"
    return (
        f"workspaces/{workspace_id}/documents/{document_id}/"
        f"v{version_number}/{uuid4().hex}_{safe_stem}{ext}"
    )


def assert_key_in_workspace(workspace_id: UUID, object_key: str) -> None:
    """Strictly reject path traversal or cross-workspace object key access."""
    if ".." in object_key or object_key.startswith("/") or "\\" in object_key:
        raise StorageAccessError("Invalid object key path.")
    prefix = workspace_key_prefix(workspace_id)
    if not object_key.startswith(prefix):
        raise StorageAccessError("Object key does not belong to the authorized workspace.")


class StorageService(ABC):
    """S3-compatible object storage abstraction (SeaweedFS locally, AWS S3 in cloud)."""

    @abstractmethod
    def ensure_bucket(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def put_object(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        data: bytes,
        content_type: str,
        metadata: Optional[dict[str, str]] = None,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def put_object_stream(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        stream: BinaryIO,
        content_type: str,
        metadata: Optional[dict[str, str]] = None,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def iter_object_chunks(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        chunk_size: int = 65536,
    ) -> Iterator[bytes]:
        raise NotImplementedError

    @abstractmethod
    def get_object_metadata(self, *, workspace_id: UUID, object_key: str) -> dict[str, object]:
        raise NotImplementedError

    @abstractmethod
    def delete_object(self, *, workspace_id: UUID, object_key: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def generate_presigned_put_url(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        content_type: str,
        expires_in: Optional[int] = None,
    ) -> tuple[str, int]:
        raise NotImplementedError

    @abstractmethod
    def generate_presigned_get_url(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        download_filename: Optional[str] = None,
        expires_in: Optional[int] = None,
    ) -> tuple[str, int]:
        raise NotImplementedError

    @abstractmethod
    def ping(self) -> bool:
        raise NotImplementedError


def _clamp_expiry(expires_in: Optional[int], default_seconds: int) -> int:
    ttl = default_seconds if expires_in is None else expires_in
    if ttl < 1 or ttl > MAX_PRESIGN_EXPIRY_SECONDS:
        raise ValueError(f"Presigned URL expiry must be between 1 and {MAX_PRESIGN_EXPIRY_SECONDS} seconds.")
    return ttl


class S3CompatibleStorageService(StorageService):
    """boto3 S3 adapter compatible with local SeaweedFS S3 gateway and AWS S3 (IAM role or explicit keys)."""

    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.storage_bucket
        self.default_expiry = settings.storage_presign_expire_seconds
        self._use_custom_endpoint = bool(settings.storage_endpoint_url)
        client_kwargs: dict[str, object] = {
            "service_name": "s3",
            "region_name": settings.storage_region,
            "config": BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=settings.storage_connect_timeout_seconds,
                read_timeout=settings.storage_read_timeout_seconds,
                retries={"total_max_attempts": 2, "mode": "standard"},
            ),
        }
        if settings.storage_endpoint_url:
            client_kwargs["endpoint_url"] = settings.storage_endpoint_url
        if not settings.storage_use_iam and settings.storage_access_key and settings.storage_secret_key:
            client_kwargs["aws_access_key_id"] = settings.storage_access_key
            client_kwargs["aws_secret_access_key"] = settings.storage_secret_key

        self.client = boto3.client(**client_kwargs)

    def ensure_bucket(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchBucket"}:
                self.client.create_bucket(Bucket=self.bucket)
            else:
                raise

    def put_object(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        data: bytes,
        content_type: str,
        metadata: Optional[dict[str, str]] = None,
    ) -> None:
        assert_key_in_workspace(workspace_id, object_key)
        safe_meta = {"workspace-id": str(workspace_id)}
        if metadata:
            safe_meta.update({str(k): str(v) for k, v in metadata.items()})
        kwargs: dict[str, object] = {
            "Bucket": self.bucket,
            "Key": object_key,
            "Body": data,
            "ContentType": content_type,
            "Metadata": safe_meta,
        }
        if not self._use_custom_endpoint:
            kwargs["ServerSideEncryption"] = "AES256"
        self.client.put_object(**kwargs)

    def put_object_stream(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        stream: BinaryIO,
        content_type: str,
        metadata: Optional[dict[str, str]] = None,
    ) -> None:
        assert_key_in_workspace(workspace_id, object_key)
        stream.seek(0)
        safe_meta = {"workspace-id": str(workspace_id)}
        if metadata:
            safe_meta.update({str(k): str(v) for k, v in metadata.items()})
        kwargs: dict[str, object] = {
            "Bucket": self.bucket,
            "Key": object_key,
            "Body": stream,
            "ContentType": content_type,
            "Metadata": safe_meta,
        }
        if not self._use_custom_endpoint:
            kwargs["ServerSideEncryption"] = "AES256"
        self.client.put_object(**kwargs)

    def iter_object_chunks(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        chunk_size: int = 65536,
    ) -> Iterator[bytes]:
        assert_key_in_workspace(workspace_id, object_key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=object_key)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"NoSuchKey", "404", "NotFound"}:
                raise FileNotFoundError(object_key) from exc
            raise
        body = response["Body"]
        try:
            for chunk in body.iter_chunks(chunk_size=chunk_size):
                if chunk:
                    yield chunk
        finally:
            body.close()

    def get_object_metadata(self, *, workspace_id: UUID, object_key: str) -> dict[str, object]:
        assert_key_in_workspace(workspace_id, object_key)
        try:
            response = self.client.head_object(Bucket=self.bucket, Key=object_key)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"NoSuchKey", "404", "NotFound"}:
                raise FileNotFoundError(object_key) from exc
            raise
        return {
            "content_type": response.get("ContentType"),
            "content_length": response.get("ContentLength"),
            "etag": response.get("ETag"),
            "metadata": response.get("Metadata", {}),
        }

    def delete_object(self, *, workspace_id: UUID, object_key: str) -> None:
        assert_key_in_workspace(workspace_id, object_key)
        self.client.delete_object(Bucket=self.bucket, Key=object_key)

    def generate_presigned_put_url(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        content_type: str,
        expires_in: Optional[int] = None,
    ) -> tuple[str, int]:
        assert_key_in_workspace(workspace_id, object_key)
        ttl = _clamp_expiry(expires_in, self.default_expiry)
        url = self.client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": object_key,
                "ContentType": content_type,
            },
            ExpiresIn=ttl,
        )
        return url, ttl

    def generate_presigned_get_url(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        download_filename: Optional[str] = None,
        expires_in: Optional[int] = None,
    ) -> tuple[str, int]:
        assert_key_in_workspace(workspace_id, object_key)
        ttl = _clamp_expiry(expires_in, self.default_expiry)
        params: dict[str, str] = {"Bucket": self.bucket, "Key": object_key}
        if download_filename:
            safe_name = _SAFE_FILENAME_RE.sub("_", Path(download_filename).name)[:120]
            params["ResponseContentDisposition"] = f'attachment; filename="{safe_name}"'
        url = self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=ttl)
        return url, ttl

    def ping(self) -> bool:
        try:
            self.client.head_bucket(Bucket=self.bucket)
            return True
        except Exception:
            return False


class InMemoryStorageService(StorageService):
    """Deterministic in-memory adapter enforcing identical workspace isolation rules."""

    def __init__(self, default_expiry: int = 300) -> None:
        self.default_expiry = default_expiry
        self._objects: dict[str, tuple[bytes, str, dict[str, str]]] = {}

    def ensure_bucket(self) -> None:
        return None

    def put_object(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        data: bytes,
        content_type: str,
        metadata: Optional[dict[str, str]] = None,
    ) -> None:
        assert_key_in_workspace(workspace_id, object_key)
        safe_meta = {"workspace-id": str(workspace_id)}
        if metadata:
            safe_meta.update({str(k): str(v) for k, v in metadata.items()})
        self._objects[object_key] = (data, content_type, safe_meta)

    def put_object_stream(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        stream: BinaryIO,
        content_type: str,
        metadata: Optional[dict[str, str]] = None,
    ) -> None:
        assert_key_in_workspace(workspace_id, object_key)
        stream.seek(0)
        self.put_object(
            workspace_id=workspace_id,
            object_key=object_key,
            data=stream.read(),
            content_type=content_type,
            metadata=metadata,
        )

    def iter_object_chunks(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        chunk_size: int = 65536,
    ) -> Iterator[bytes]:
        assert_key_in_workspace(workspace_id, object_key)
        if object_key not in self._objects:
            raise FileNotFoundError(object_key)
        data = self._objects[object_key][0]
        for offset in range(0, len(data), chunk_size):
            yield data[offset : offset + chunk_size]

    def get_object_metadata(self, *, workspace_id: UUID, object_key: str) -> dict[str, object]:
        assert_key_in_workspace(workspace_id, object_key)
        if object_key not in self._objects:
            raise FileNotFoundError(object_key)
        data, content_type, meta = self._objects[object_key]
        return {
            "content_type": content_type,
            "content_length": len(data),
            "metadata": dict(meta),
        }

    def delete_object(self, *, workspace_id: UUID, object_key: str) -> None:
        assert_key_in_workspace(workspace_id, object_key)
        self._objects.pop(object_key, None)

    def generate_presigned_put_url(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        content_type: str,
        expires_in: Optional[int] = None,
    ) -> tuple[str, int]:
        assert_key_in_workspace(workspace_id, object_key)
        ttl = _clamp_expiry(expires_in, self.default_expiry)
        return f"memory://put/{object_key}?expires_in={ttl}&content_type={content_type}", ttl

    def generate_presigned_get_url(
        self,
        *,
        workspace_id: UUID,
        object_key: str,
        download_filename: Optional[str] = None,
        expires_in: Optional[int] = None,
    ) -> tuple[str, int]:
        assert_key_in_workspace(workspace_id, object_key)
        ttl = _clamp_expiry(expires_in, self.default_expiry)
        return f"memory://get/{object_key}?expires_in={ttl}", ttl

    def ping(self) -> bool:
        return True


def create_storage_service(settings: Settings | None = None) -> StorageService:
    """Create the configured S3-compatible storage client (SeaweedFS or AWS S3)."""
    cfg = settings or get_settings()
    if not cfg.storage_bucket:
        raise RuntimeError("STORAGE_BUCKET must be configured.")
    return S3CompatibleStorageService(cfg)
