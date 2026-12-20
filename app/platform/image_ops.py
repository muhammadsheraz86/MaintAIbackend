"""In-memory image validation, EXIF stripping, bomb guard, and resizing (zero disk writes)."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from typing import Literal

from fastapi import UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import AppError, ErrorCode

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB hard cap
_READ_CHUNK_BYTES = 64 * 1024  # 64 KB bounded stream chunks
MAX_IMAGE_EDGE_PX = 1568
MAX_IMAGE_PIXELS = 25_000_000  # ~25 MP decompression bomb guard

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

AllowedImageMime = Literal["image/jpeg", "image/png", "image/webp"]

_MIME_TO_FORMAT: dict[AllowedImageMime, tuple[str, str]] = {
    "image/jpeg": ("JPEG", "jpg"),
    "image/png": ("PNG", "png"),
    "image/webp": ("WEBP", "webp"),
}


@dataclass(frozen=True, slots=True)
class HardenedImage:
    """Validated, EXIF-stripped, resized image bytes ready for authenticated upload."""

    data: bytes
    sha256: str
    byte_size: int
    mime_type: AllowedImageMime
    file_ext: str
    width: int
    height: int


def detect_image_mime(raw: bytes) -> AllowedImageMime | None:
    """Detect image MIME strictly from magic bytes (never trust filename or Content-Type)."""
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


async def read_upload_bounded(
    upload: UploadFile,
    *,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> bytes:
    """Stream-read an UploadFile in memory with a hard cap (raises 413 UPLOAD_FAILED)."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message=f"File exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            )
        chunks.append(chunk)
    if total == 0:
        raise AppError(
            code=ErrorCode.UPLOAD_FAILED,
            message="Uploaded file is empty",
        )
    return b"".join(chunks)


def harden_image_bytes(
    raw: bytes,
    *,
    max_edge_px: int = MAX_IMAGE_EDGE_PX,
) -> HardenedImage:
    """Validate magic bytes, decode safely, fix EXIF orientation, strip metadata, and resize."""
    if not raw:
        raise AppError(code=ErrorCode.UPLOAD_FAILED, message="Uploaded image is empty")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise AppError(
            code=ErrorCode.UPLOAD_FAILED,
            message="Image exceeds maximum allowed size of 10 MB",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        )

    detected_mime = detect_image_mime(raw)
    if detected_mime is None:
        raise AppError(
            code=ErrorCode.UPLOAD_FAILED,
            message="Unsupported image format. Allowed formats: JPG, PNG, WEBP",
        )

    pil_format, file_ext = _MIME_TO_FORMAT[detected_mime]

    src_buf = io.BytesIO(raw)
    out_buf = io.BytesIO()
    img: Image.Image | None = None
    oriented: Image.Image | None = None
    clean: Image.Image | None = None

    try:
        try:
            with Image.open(src_buf) as probe:
                probe.verify()
        except Image.DecompressionBombError as exc:
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Image dimensions exceed safe processing limits",
            ) from exc
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Invalid or corrupted image file",
            ) from exc

        src_buf.seek(0)
        try:
            img = Image.open(src_buf)
            oriented = ImageOps.exif_transpose(img)
        except Image.DecompressionBombError as exc:
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Image dimensions exceed safe processing limits",
            ) from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise AppError(
                code=ErrorCode.UPLOAD_FAILED,
                message="Failed to decode uploaded image",
            ) from exc

        # Convert mode safely for target format and strip all metadata/EXIF/ICC/comments.
        if pil_format == "JPEG":
            converted = oriented.convert("RGB") if oriented.mode != "RGB" else oriented
        elif oriented.mode not in ("RGB", "RGBA", "L", "LA"):
            converted = oriented.convert("RGBA" if "A" in oriented.mode else "RGB")
        else:
            converted = oriented

        if converted is not oriented:
            oriented.close()
            oriented = converted

        # Resize long edge down while preserving aspect ratio (never upscale).
        width, height = oriented.size
        if max(width, height) > max_edge_px:
            oriented.thumbnail((max_edge_px, max_edge_px), Image.Resampling.LANCZOS)
            width, height = oriented.size

        # Rebuild a fresh image from raw pixel bytes (strips EXIF/XMP/ICC with ~25x less RAM
        # than materializing Python pixel tuples).
        clean = Image.frombytes(oriented.mode, oriented.size, oriented.tobytes())

        if pil_format == "JPEG":
            clean.save(out_buf, format="JPEG", quality=85, optimize=True)
        elif pil_format == "PNG":
            clean.save(out_buf, format="PNG", optimize=True)
        else:
            clean.save(out_buf, format="WEBP", quality=85, method=4)
        encoded = out_buf.getvalue()
        digest = hashlib.sha256(encoded).hexdigest()

        return HardenedImage(
            data=encoded,
            sha256=digest,
            byte_size=len(encoded),
            mime_type=detected_mime,
            file_ext=file_ext,
            width=width,
            height=height,
        )
    finally:
        if clean is not None:
            clean.close()
        if oriented is not None:
            oriented.close()
        if img is not None:
            img.close()
        out_buf.close()
        src_buf.close()
