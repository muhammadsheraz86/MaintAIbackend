"""Pydantic schemas for simplified Work Orders (PRD v2.0 + v2.1 nullable downtime_hours)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.domain import Department, WorkOrderPriority, WorkOrderStatus
from app.modules.work_orders.policies import WOAction


class WOCreateRequest(BaseModel):
    """Three-field WO form (+ optional source_fault_id from AI result)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "equipment_id": "11111111-1111-1111-1111-111111111111",
                "priority": "High",
                "issue": "Pump producing excessive vibration and bearing noise",
                "source_fault_id": None,
            }
        },
    )

    equipment_id: uuid.UUID
    priority: WorkOrderPriority
    issue: str = Field(min_length=2, max_length=2000)
    source_fault_id: uuid.UUID | None = None

    @field_validator("issue")
    @classmethod
    def _clean_issue(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Issue description cannot be blank")
        return cleaned


class WOApproveAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engineer_id: uuid.UUID
    version: int = Field(ge=1)


class WOTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: WOAction
    version: int = Field(ge=1)
    # v2.1 Analytics amendment: optional nullable downtime_hours on 'complete' ONLY.
    downtime_hours: Decimal | None = Field(default=None, ge=0, max_digits=8, decimal_places=2)


class WOUpdateRequest(BaseModel):
    """Edit issue/priority ONLY while IN_PROGRESS (equipment is immutable after approval)."""

    model_config = ConfigDict(extra="forbid")

    issue: str | None = Field(default=None, min_length=2, max_length=2000)
    priority: WorkOrderPriority | None = None
    version: int = Field(ge=1)

    @field_validator("issue")
    @classmethod
    def _clean_optional_issue(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Issue description cannot be blank")
        return cleaned


class WOCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


class WOHistoryEvent(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_name: str | None
    action: str
    previous_state: str | None
    new_state: str | None
    metadata: dict[str, Any]
    occurred_at: datetime


class WorkOrderResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    sequence_no: int
    work_order_no: str
    equipment_id: uuid.UUID
    equipment_code: str
    equipment_name: str
    department: Department
    source_fault_id: uuid.UUID | None
    issue: str
    priority: WorkOrderPriority
    status: WorkOrderStatus
    created_by: uuid.UUID
    created_by_name: str
    assignee_id: uuid.UUID | None
    assignee_name: str | None
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    downtime_hours: Decimal | None
    cancelled_by: uuid.UUID | None
    cancelled_at: datetime | None
    version: int
    history: list[WOHistoryEvent] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class WOSummaryCounts(BaseModel):
    """6 KPI counts matching Work Order statuses (reused by Dashboard)."""

    pending_approval: int
    assigned: int
    in_progress: int
    waiting_for_parts: int
    completed: int
    cancelled: int


class WorkOrderListResponse(BaseModel):
    items: list[WorkOrderResponse]
    total: int
    limit: int
    offset: int
    summary_counts: WOSummaryCounts
