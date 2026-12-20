"""Pydantic schemas for Fault Intake, canonical readings (never 0 for missing), and attachments."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.domain import FaultStatus

CANONICAL_READING_UNITS: dict[str, str] = {
    "temperature_c": "°C",
    "pressure_bar": "bar",
    "vibration_mm_s": "mm/s RMS",
    "current_a": "A",
    "rpm": "RPM",
    "operating_hours": "h",
}


class OperatingParameters(BaseModel):
    """Canonical plant operating readings. Missing values MUST remain null (never 0)."""

    model_config = ConfigDict(extra="forbid")

    temperature_c: float | None = Field(default=None, ge=-50, le=1200)
    pressure_bar: float | None = Field(default=None, ge=0, le=1000)
    vibration_mm_s: float | None = Field(default=None, ge=0, le=500)
    current_a: float | None = Field(default=None, ge=0, le=50000)
    rpm: float | None = Field(default=None, ge=0, le=100000)
    operating_hours: float | None = Field(default=None, ge=0, le=1000000)

    def has_any_reading(self) -> bool:
        return any(getattr(self, field_name) is not None for field_name in CANONICAL_READING_UNITS)


class FaultCreateRequest(BaseModel):
    """Create a draft or directly submitted fault report linked strictly by equipment UUID."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "equipment_id": "11111111-1111-1111-1111-111111111111",
                "symptoms": "Excessive vibration and bearing noise on drive end",
                "parameters": {
                    "temperature_c": 78.5,
                    "pressure_bar": 5.2,
                    "vibration_mm_s": 7.6,
                    "current_a": 36.8,
                    "rpm": None,
                    "operating_hours": None,
                },
                "danger_flag": False,
                "submit": False,
            }
        },
    )

    equipment_id: uuid.UUID
    symptoms: str | None = Field(default=None, max_length=5000)
    parameters: OperatingParameters | None = None
    observed_at: datetime | None = None
    prior_notes: str | None = Field(default=None, max_length=3000)
    danger_flag: bool = False
    submit: bool = False

    @field_validator("symptoms", "prior_notes")
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class FaultUpdateRequest(BaseModel):
    """Edit a draft fault report and optionally transition it to submitted."""

    model_config = ConfigDict(extra="forbid")

    symptoms: str | None = Field(default=None, max_length=5000)
    parameters: OperatingParameters | None = None
    observed_at: datetime | None = None
    prior_notes: str | None = Field(default=None, max_length=3000)
    danger_flag: bool | None = None
    submit: bool = False

    @field_validator("symptoms", "prior_notes")
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class FaultAttachmentResponse(BaseModel):
    id: uuid.UUID
    fault_id: uuid.UUID
    sha256: str
    byte_size: int
    mime_type: str
    width: int
    height: int
    quality_result: dict[str, Any] | None
    url: str | None
    uploader_id: uuid.UUID
    created_at: datetime


class FaultResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    equipment_id: uuid.UUID
    equipment_code: str
    equipment_name: str
    reporter_id: uuid.UUID
    symptoms: str | None
    parameters: dict[str, float | None] | None
    reading_units: dict[str, str]
    observed_at: datetime
    prior_notes: str | None
    danger_flag: bool
    status: FaultStatus
    attachments: list[FaultAttachmentResponse]
    created_at: datetime
    updated_at: datetime


class FaultListResponse(BaseModel):
    items: list[FaultResponse]
    total: int
    limit: int
    offset: int
