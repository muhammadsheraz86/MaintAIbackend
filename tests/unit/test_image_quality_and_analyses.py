"""Unit tests for OpenCV quality gate, region crop, analysis policies, and Phase 4 OpenAPI."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.main import create_app
from app.models.core import MemberRole
from app.modules.analyses import policies
from app.platform.image_quality import assess_image_quality, crop_normalized_region


def _encode_array_png(arr: np.ndarray[tuple[int, ...], np.dtype[np.uint8]]) -> bytes:
    img = Image.fromarray(arr)
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()
        buf.close()


def test_quality_gate_flags_blurry_overexposed_and_accepts_sharp() -> None:
    # Uniform flat image -> zero Laplacian variance -> blurry
    flat = np.full((120, 120, 3), 128, dtype=np.uint8)
    q_blur = assess_image_quality(_encode_array_png(flat))
    assert q_blur.usable is False
    assert "blurry" in q_blur.issues

    # Bright white image -> overexposed & high glare
    white = np.full((120, 120, 3), 255, dtype=np.uint8)
    q_white = assess_image_quality(_encode_array_png(white))
    assert q_white.usable is False
    assert "overexposed" in q_white.issues
    assert "high_glare" in q_white.issues

    # High-contrast checkerboard -> sharp & well-exposed
    grid = np.zeros((120, 120, 3), dtype=np.uint8)
    for y in range(0, 120, 6):
        for x in range(0, 120, 6):
            if ((x // 6) + (y // 6)) % 2 == 0:
                grid[y : y + 6, x : x + 6] = 200
            else:
                grid[y : y + 6, x : x + 6] = 40
    q_sharp = assess_image_quality(_encode_array_png(grid))
    assert q_sharp.usable is True
    assert q_sharp.issues == []


def test_crop_normalized_region_applies_padding() -> None:
    img = np.full((200, 400, 3), 100, dtype=np.uint8)
    cropped_bytes = crop_normalized_region(
        _encode_array_png(img), (0.25, 0.25, 0.75, 0.75), padding=0.15
    )
    with Image.open(io.BytesIO(cropped_bytes)) as out:
        assert out.width > 200  # expanded by 15% padding each side
        assert out.height > 100


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (MemberRole.ENGINEER, True),
        (MemberRole.MANAGER, True),
        (MemberRole.ADMIN, False),
    ],
)
def test_analysis_permission_matrix(role: MemberRole, allowed: bool) -> None:
    assert policies.can_run_or_review_analysis(role) is allowed
    if not allowed:
        with pytest.raises(AppError) as exc:
            policies.require_run_or_review(role)
        assert exc.value.code == ErrorCode.ACCESS_DENIED


def test_review_evidence_and_daily_quota() -> None:
    policies.validate_review_evidence(verified_finding=None, verified_evidence=None)
    policies.validate_review_evidence(
        verified_finding="Bearing pitting", verified_evidence="Photo WO-001"
    )
    with pytest.raises(AppError) as exc_ev:
        policies.validate_review_evidence(verified_finding="Bearing pitting", verified_evidence=" ")
    assert exc_ev.value.code == ErrorCode.VALIDATION_ERROR

    policies.require_daily_quota(used_today=49, daily_limit=50)
    with pytest.raises(AppError) as exc_q:
        policies.require_daily_quota(used_today=50, daily_limit=50)
    assert exc_q.value.code == ErrorCode.QUOTA_EXCEEDED


def test_phase4_openapi_operation_ids_are_unique() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    schema = app.openapi()
    ids: list[str] = []
    for path_item in schema["paths"].values():
        for op in path_item.values():
            if isinstance(op, dict) and "operationId" in op:
                ids.append(op["operationId"])

    expected = {
        "analyses_run",
        "analyses_get",
        "analyses_stream",
        "analyses_review",
        "analyses_update_step",
        "analyses_messages_list",
        "analyses_messages_create",
    }
    assert expected <= set(ids)
    assert len(ids) == len(set(ids))
