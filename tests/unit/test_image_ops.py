"""Unit tests for in-memory image hardening (magic bytes, EXIF strip, resize, size cap)."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.core.errors import AppError, ErrorCode
from app.platform.image_ops import (
    MAX_UPLOAD_BYTES,
    detect_image_mime,
    harden_image_bytes,
)


def _make_image_bytes(
    fmt: str,
    size: tuple[int, int] = (200, 100),
    *,
    exif_orientation: int | None = None,
) -> bytes:
    img = Image.new("RGB", size, color=(20, 120, 200))
    buf = io.BytesIO()
    try:
        if fmt == "JPEG" and exif_orientation is not None:
            exif = img.getexif()
            exif[274] = exif_orientation  # Orientation tag (6 = rotate 90 CW)
            exif[270] = "Secret GPS Note"  # ImageDescription
            img.save(buf, format="JPEG", exif=exif.tobytes())
        else:
            img.save(buf, format=fmt)
        return buf.getvalue()
    finally:
        img.close()
        buf.close()


def test_detect_image_mime_uses_magic_bytes() -> None:
    assert detect_image_mime(_make_image_bytes("JPEG")) == "image/jpeg"
    assert detect_image_mime(_make_image_bytes("PNG")) == "image/png"
    assert detect_image_mime(_make_image_bytes("WEBP")) == "image/webp"
    assert detect_image_mime(b"%PDF-1.7 fake pdf") is None
    assert detect_image_mime(b"<html>not an image</html>") is None


def test_harden_strips_exif_and_transposes_orientation() -> None:
    raw = _make_image_bytes("JPEG", size=(400, 200), exif_orientation=6)
    hardened = harden_image_bytes(raw)
    assert hardened.mime_type == "image/jpeg"
    assert hardened.file_ext == "jpg"
    # Orientation 6 swaps width/height (400x200 -> 200x400)
    assert (hardened.width, hardened.height) == (200, 400)
    assert len(hardened.sha256) == 64

    with Image.open(io.BytesIO(hardened.data)) as out:
        assert len(out.getexif()) == 0
        assert "exif" not in out.info


def test_harden_resizes_long_edge_to_max_1568() -> None:
    raw = _make_image_bytes("PNG", size=(2400, 1200))
    hardened = harden_image_bytes(raw, max_edge_px=1568)
    assert max(hardened.width, hardened.height) == 1568
    assert hardened.width == 1568
    assert hardened.height == 784


def test_harden_rejects_corrupt_unsupported_and_oversized() -> None:
    with pytest.raises(AppError) as exc_bad:
        harden_image_bytes(b"not an image")
    assert exc_bad.value.code == ErrorCode.UPLOAD_FAILED

    # Valid JPEG magic bytes but corrupt body
    with pytest.raises(AppError) as exc_corrupt:
        harden_image_bytes(b"\xff\xd8\xff\xe0" + b"garbage" * 20)
    assert exc_corrupt.value.code == ErrorCode.UPLOAD_FAILED

    # Over 10 MB cap -> 413
    with pytest.raises(AppError) as exc_big:
        harden_image_bytes(b"\xff\xd8\xff" + b"0" * MAX_UPLOAD_BYTES)
    assert exc_big.value.code == ErrorCode.UPLOAD_FAILED
    assert exc_big.value.status_code == 413
