"""Pydantic schemas for simplified Preventive Maintenance (two editable fields only)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from app.models.domain import Department
from app.modules.maintenance.policies import PMDerivedStatus


class PMCreateRequest(BaseModel):
    """Two-field PM create form (NO recurrence, checklists, parts, or notes)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "equipment_id": "11111111-1111-1111-1111-111111111111",
                "due_date": "2026-12-25",
            }
        },
    )

    equipment_id: uuid.UUID
    due_date: date


class PMScheduleResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    equipment_id: uuid.UUID
    equipment_code: str
    equipment_name: str
    department: Department
    engineer_id: uuid.UUID
    engineer_name: str
    due_date: date
    status: PMDerivedStatus
    days_past_due: int
    completed_at: datetime | None
    completed_by: uuid.UUID | None
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime


class PMSummaryCounts(BaseModel):
    scheduled: int
    due_soon: int
    due_date: int
    completed: int


class PMListResponse(BaseModel):
    items: list[PMScheduleResponse]
    total: int
    limit: int
    offset: int
    summary_counts: PMSummaryCounts
