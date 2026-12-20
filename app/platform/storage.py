"""Private authenticated object storage protocol and Cloudinary adapter."""

from __future__ import annotations

import asyncio
import io
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urlparse

import cloudinary
import cloudinary.uploader
import cloudinary.utils
import httpx

from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger
from app.platform.image_ops import MAX_UPLOAD_BYTES

logger = get_logger(__name__)

ResourceType = Literal["image", "raw"]
StorageFolder = Literal["faults", "equipment", "avatars", "logos", "manuals"]

DEFAULT_SIGNED_URL_TTL_SECONDS = 900  # 15 minutes


@dataclass(frozen=True, slots=True)
class StoredObject:
    """Result returned after storing an object in private storage."""

    public_id: str
    resource_type: ResourceType
    format: str
    byte_size: int


class StorageService(Protocol):
    """Protocol for org-scoped private authenticated object storage."""

    async def upload_bytes(
        self,
        *,
        organization_id: uuid.UUID,
        folder: StorageFolder,
        object_id: str,
        data: bytes,
        file_ext: str,
        resource_type: ResourceType = "image",
    ) -> StoredObject: ...

    def get_signed_url(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
        file_ext: str = "jpg",
        ttl_seconds: int = DEFAULT_SIGNED_URL_TTL_SECONDS,
        attachment: bool = False,
    ) -> str | None: ...

    async def delete_asset(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
    ) -> None: ...

    async def download_bytes(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
        file_ext: str = "jpg",
        max_bytes: int = MAX_UPLOAD_BYTES,
    ) -> bytes: ...


class CloudinaryStorage:
    """Cloudinary private authenticated storage wrapped in a bounded thread pool."""

    def __init__(
        self,
        *,
        cloudinary_url: str,
        executor: ThreadPoolExecutor | None = None,
    ) -> None:
        self._cloudinary_url = cloudinary_url.strip()
        self._configured = False
        self._owns_executor = executor is None
        self._executor = executor or ThreadPoolExecutor(max_workers=2, thread_name_prefix="cloud")

        if self._cloudinary_url:
            self._configure_from_url(self._cloudinary_url)

    def _configure_from_url(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "cloudinary" or not parsed.hostname:
            logger.warning("cloudinary_url_invalid_scheme")
            return
        cloudinary.config(
            cloud_name=parsed.hostname,
            api_key=parsed.username or "",
            api_secret=parsed.password or "",
            secure=True,
        )
        self._configured = True

    def _require_configured(self) -> None:
        if not self._configured:
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Object storage is not configured on this server",
                status_code=503,
            )

    def _upload_sync(
        self,
        *,
        public_id: str,
        data: bytes,
        file_ext: str,
        resource_type: ResourceType,
    ) -> StoredObject:
        buf = io.BytesIO(data)
        try:
            upload_kwargs: dict[str, object] = {
                "public_id": public_id,
                "resource_type": resource_type,
                "type": "authenticated",
                "overwrite": True,
                "invalidate": False,
                "use_filename": False,
                "unique_filename": False,
            }
            if resource_type == "raw" and file_ext:
                upload_kwargs["public_id"] = f"{public_id}.{file_ext}"
            elif file_ext:
                upload_kwargs["format"] = file_ext

            result = cloudinary.uploader.upload(buf, **upload_kwargs)
            return StoredObject(
                public_id=str(result["public_id"]),
                resource_type=resource_type,
                format=str(result.get("format") or file_ext),
                byte_size=int(result.get("bytes") or len(data)),
            )
        finally:
            buf.close()

    async def upload_bytes(
        self,
        *,
        organization_id: uuid.UUID,
        folder: StorageFolder,
        object_id: str,
        data: bytes,
        file_ext: str,
        resource_type: ResourceType = "image",
    ) -> StoredObject:
        self._require_configured()
        # Strict org-scoped path prefix prevents cross-tenant path collisions.
        public_id = f"org/{organization_id}/{folder}/{object_id}"
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                self._executor,
                lambda: self._upload_sync(
                    public_id=public_id,
                    data=data,
                    file_ext=file_ext.lstrip("."),
                    resource_type=resource_type,
                ),
            )
        except AppError:
            raise
        except Exception as exc:
            logger.warning(
                "cloudinary_upload_failed",
                folder=folder,
                resource_type=resource_type,
                error=type(exc).__name__,
            )
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Failed to upload file to private storage",
                status_code=502,
            ) from exc

    def get_signed_url(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
        file_ext: str = "jpg",
        ttl_seconds: int = DEFAULT_SIGNED_URL_TTL_SECONDS,
        attachment: bool = False,
    ) -> str | None:
        if not public_id or not self._configured:
            return None
        expires_at = int(time.time()) + ttl_seconds
        ext = file_ext.lstrip(".").lower()
        clean_public_id = public_id
        if resource_type == "image":
            tail = public_id.rsplit("/", 1)[-1]
            if "." in tail:
                stem, suffix = tail.rsplit(".", 1)
                if suffix.lower() in ("jpg", "jpeg", "png", "webp"):
                    ext = suffix.lower()
                    prefix = public_id.rsplit("/", 1)[0] if "/" in public_id else ""
                    clean_public_id = f"{prefix}/{stem}" if prefix else stem
        elif resource_type == "raw" and "." in public_id.rsplit("/", 1)[-1]:
            ext = public_id.rsplit(".", 1)[-1].lower()
        url: str = cloudinary.utils.private_download_url(
            clean_public_id,
            ext,
            resource_type=resource_type,
            type="authenticated",
            expires_at=expires_at,
            attachment=attachment,
        )
        return url

    def _delete_sync(self, public_id: str, resource_type: ResourceType) -> None:
        cloudinary.uploader.destroy(
            public_id,
            resource_type=resource_type,
            type="authenticated",
            invalidate=True,
        )

    async def delete_asset(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
    ) -> None:
        if not self._configured or not public_id:
            return
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(
                self._executor,
                lambda: self._delete_sync(public_id, resource_type),
            )
        except Exception as exc:
            logger.warning("cloudinary_delete_failed", error=type(exc).__name__)

    async def download_bytes(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
        file_ext: str = "jpg",
        max_bytes: int = MAX_UPLOAD_BYTES,
    ) -> bytes:
        url = self.get_signed_url(
            public_id,
            resource_type=resource_type,
            file_ext=file_ext,
            ttl_seconds=120,
            attachment=False,
        )
        if not url:
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Object storage is not configured for downloading assets",
                status_code=503,
            )
        try:
            chunks: list[bytes] = []
            total = 0
            async with (
                httpx.AsyncClient(timeout=15.0) as client,
                client.stream("GET", url) as resp,
            ):
                resp.raise_for_status()
                async for chunk in resp.aiter_bytes(65536):
                    total += len(chunk)
                    if total > max_bytes:
                        raise AppError(
                            code=ErrorCode.UPLOAD_FAILED,
                            message="Stored asset exceeds maximum readable size",
                            status_code=413,
                        )
                    chunks.append(chunk)
            return b"".join(chunks)
        except AppError:
            raise
        except Exception as exc:
            logger.warning("cloudinary_download_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Failed to retrieve stored attachment",
                status_code=502,
            ) from exc

    def close(self) -> None:
        if self._owns_executor:
            self._executor.shutdown(wait=False)


def build_storage_service(
    cloudinary_url: str,
    executor: ThreadPoolExecutor | None = None,
) -> CloudinaryStorage:
    """Create the default Cloudinary private storage adapter."""
    return CloudinaryStorage(cloudinary_url=cloudinary_url, executor=executor)


def infer_image_ext_from_public_id(public_id: str | None) -> str:
    """Extract clean image extension for signed URL generation (defaults to 'jpg')."""
    if not public_id:
        return "jpg"
    tail = public_id.rsplit("/", 1)[-1]
    if "." in tail:
        candidate = tail.rsplit(".", 1)[-1].lower()
        if candidate in ("jpg", "jpeg", "png", "webp"):
            return candidate
    return "jpg"
