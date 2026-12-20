"""OpenCV Stage 2 quality gate and Stage 4 in-memory region cropping (zero disk writes)."""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
from PIL import Image

from app.core.errors import AppError, ErrorCode

BLUR_VARIANCE_THRESHOLD = 45.0
DARK_CLIP_RATIO_THRESHOLD = 0.35
BRIGHT_CLIP_RATIO_THRESHOLD = 0.35
GLARE_RATIO_THRESHOLD = 0.22


@dataclass(frozen=True, slots=True)
class ImageQualityResult:
    """Persisted Stage 2 OpenCV quality assessment on fault_attachments.quality_result."""

    usable: bool
    issues: list[str]
    blur_score: float
    dark_clip_ratio: float
    bright_clip_ratio: float
    glare_ratio: float

    def to_dict(self) -> dict[str, object]:
        return {
            "usable": self.usable,
            "issues": self.issues,
            "blur_score": self.blur_score,
            "dark_clip_ratio": self.dark_clip_ratio,
            "bright_clip_ratio": self.bright_clip_ratio,
            "glare_ratio": self.glare_ratio,
        }


def assess_image_quality(raw: bytes) -> ImageQualityResult:
    """Evaluate blur (Laplacian variance), exposure clipping, and specular glare in memory."""
    arr = np.frombuffer(raw, dtype=np.uint8)
    gray: Any = None
    bgr: Any = None
    try:
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            return ImageQualityResult(
                usable=False,
                issues=["unreadable_image"],
                blur_score=0.0,
                dark_clip_ratio=0.0,
                bright_clip_ratio=0.0,
                glare_ratio=0.0,
            )
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        total_px = float(gray.size)

        blur_score = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        dark_clip = float(np.count_nonzero(gray <= 15)) / total_px
        bright_clip = float(np.count_nonzero(gray >= 245)) / total_px

        # Specular glare: saturated bright pixels with very low color saturation.
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        glare_mask = (hsv[:, :, 2] >= 245) & (hsv[:, :, 1] <= 30)
        glare_ratio = float(np.count_nonzero(glare_mask)) / total_px

        issues: list[str] = []
        if blur_score < BLUR_VARIANCE_THRESHOLD:
            issues.append("blurry")
        if dark_clip > DARK_CLIP_RATIO_THRESHOLD:
            issues.append("underexposed")
        if bright_clip > BRIGHT_CLIP_RATIO_THRESHOLD:
            issues.append("overexposed")
        if glare_ratio > GLARE_RATIO_THRESHOLD:
            issues.append("high_glare")

        return ImageQualityResult(
            usable=len(issues) == 0,
            issues=issues,
            blur_score=round(blur_score, 2),
            dark_clip_ratio=round(dark_clip, 4),
            bright_clip_ratio=round(bright_clip, 4),
            glare_ratio=round(glare_ratio, 4),
        )
    finally:
        del arr
        if gray is not None:
            del gray
        if bgr is not None:
            del bgr


def crop_normalized_region(
    raw: bytes,
    box_ymin_xmin_ymax_xmax: tuple[float, float, float, float],
    *,
    padding: float = 0.15,
) -> bytes:
    """Crop a normalized [0,1] bounding box with padding in memory and return clean JPEG bytes."""
    ymin, xmin, ymax, xmax = box_ymin_xmin_ymax_xmax
    ymin = max(0.0, min(1.0, ymin))
    xmin = max(0.0, min(1.0, xmin))
    ymax = max(ymin + 0.01, min(1.0, ymax))
    xmax = max(xmin + 0.01, min(1.0, xmax))

    pad_h = (ymax - ymin) * padding
    pad_w = (xmax - xmin) * padding
    y0 = max(0.0, ymin - pad_h)
    x0 = max(0.0, xmin - pad_w)
    y1 = min(1.0, ymax + pad_h)
    x1 = min(1.0, xmax + pad_w)

    src_buf = io.BytesIO(raw)
    out_buf = io.BytesIO()
    img: Image.Image | None = None
    cropped: Image.Image | None = None
    try:
        img = Image.open(src_buf).convert("RGB")
        w, h = img.size
        left = int(x0 * w)
        top = int(y0 * h)
        right = max(left + 1, int(x1 * w))
        bottom = max(top + 1, int(y1 * h))
        cropped = img.crop((left, top, right, bottom))
        cropped.save(out_buf, format="JPEG", quality=88, optimize=True)
        return out_buf.getvalue()
    except Exception as exc:
        raise AppError(
            code=ErrorCode.UPLOAD_FAILED,
            message="Failed to crop ambiguous image region",
        ) from exc
    finally:
        if cropped is not None:
            cropped.close()
        if img is not None:
            img.close()
        out_buf.close()
        src_buf.close()
