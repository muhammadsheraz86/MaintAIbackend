"""Pydantic schemas for Dashboard aggregate overview and dynamic alerts."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel


class DashboardKPIs(BaseModel):
    total_equipment: int
    operational_equipment: int
    under_maintenance_equipment: int
    critical_faults: int
    open_work_orders: int
    upcoming_pm: int


class HealthBreakdown(BaseModel):
    operational: int
    inspection_required: int
    under_maintenance: int
    critical: int


class FaultTrendPoint(BaseModel):
    date: date
    count: int


class DashboardAlertItem(BaseModel):
    alert_type: Literal[
        "critical_fault",
        "pm_past_due",
        "pm_due_today",
        "pm_due_soon",
        "wo_pending_approval",
    ]
    severity: Literal["info", "warning", "critical"]
    title: str
    subtitle: str
    entity_type: Literal["fault", "maintenance", "work_order"]
    entity_id: uuid.UUID
    equipment_id: uuid.UUID | None
    equipment_code: str | None


class RecentActivityItem(BaseModel):
    id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    action: str
    previous_state: str | None
    new_state: str | None
    actor_name: str | None
    equipment_code: str | None
    issue_summary: str | None
    occurred_at: datetime


class DashboardQuickActions(BaseModel):
    can_create_fault: bool
    can_register_equipment: bool
    can_create_work_order: bool
    can_create_schedule: bool


class DashboardAlertsResponse(BaseModel):
    items: list[DashboardAlertItem]
    total: int


class DashboardResponse(BaseModel):
    greeting_name: str
    organization_name: str
    organization_timezone: str
    is_demo: bool
    kpis: DashboardKPIs
    health_breakdown: HealthBreakdown
    fault_trend: list[FaultTrendPoint]
    alerts: list[DashboardAlertItem]
    recent_activity: list[RecentActivityItem]
    quick_actions: DashboardQuickActions
