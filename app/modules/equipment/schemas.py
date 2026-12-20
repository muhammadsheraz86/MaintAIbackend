"""Pydantic schemas for the simplified Equipment Register (PRD v2.0)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.domain import Department, EquipmentCategory, OperatingStatus


class EquipmentCreateRequest(BaseModel):
    """Register equipment (NO manufacturer, model, serial, location, or spec fields)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "equipment_code": "P-101",
                "name": "Process Water Pump",
                "category": "Centrifugal Pump",
                "department": "Utilities",
                "operating_status": "Operational",
                "installation_date": "2022-03-12",
            }
        },
    )

    equipment_code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=2, max_length=120)
    category: EquipmentCategory
    department: Department
    operating_status: OperatingStatus = OperatingStatus.OPERATIONAL
    installation_date: date | None = None

    @field_validator("equipment_code", "name")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class EquipmentUpdateRequest(BaseModel):
    """Update equipment fields (archive is a separate action, not a status)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Process Water Pump A",
                "operating_status": "Inspection Required",
            }
        },
    )

    equipment_code: str | None = Field(default=None, min_length=1, max_length=40)
    name: str | None = Field(default=None, min_length=2, max_length=120)
    category: EquipmentCategory | None = None
    department: Department | None = None
    operating_status: OperatingStatus | None = None
    installation_date: date | None = None

    @field_validator("equipment_code", "name")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class EquipmentResponse(BaseModel):
    """Equipment record with short-lived signed photo URL."""

    id: uuid.UUID
    organization_id: uuid.UUID
    equipment_code: str
    name: str
    category: EquipmentCategory
    department: Department
    operating_status: OperatingStatus
    installation_date: date | None
    photo_url: str | None
    archived_at: datetime | None
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime


class EquipmentSummaryCounts(BaseModel):
    """5 KPI counts excluding archived equipment (reused by Dashboard)."""

    total: int
    operational: int
    under_maintenance: int
    inspection_required: int
    critical: int


class EquipmentListResponse(BaseModel):
    items: list[EquipmentResponse]
    total: int
    limit: int
    offset: int
    summary_counts: EquipmentSummaryCounts
