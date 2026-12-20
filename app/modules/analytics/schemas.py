"""Pydantic schemas for Maintenance Analytics (4 KPIs + 6 chart datasets)."""

from __future__ import annotations

import uuid
from datetime import date

from pydantic import BaseModel

from app.models.domain import Department, WorkOrderStatus


class AnalyticsKPIs(BaseModel):
    total_maintenance_activities: int
    recorded_downtime_hours: float
    downtime_records_count: int
    completion_rate_pct: float
    open_work_orders: int


class AnalyticsActivityPoint(BaseModel):
    date: date
    count: int


class CorrectiveVsPreventive(BaseModel):
    corrective: int
    preventive: int
    other: int
    total: int
    corrective_pct: float
    preventive_pct: float
    other_pct: float


class EquipmentDowntimePoint(BaseModel):
    equipment_id: uuid.UUID
    equipment_code: str
    equipment_name: str
    downtime_hours: float


class MostReportedFaultPoint(BaseModel):
    label: str
    count: int


class RecurringEquipmentIssuePoint(BaseModel):
    equipment_id: uuid.UUID
    equipment_code: str
    equipment_name: str
    fault_count: int


class WOStatusDistributionPoint(BaseModel):
    status: WorkOrderStatus
    count: int
    percentage: float


class AnalyticsOverviewResponse(BaseModel):
    from_date: date
    to_date: date
    department: Department | None
    equipment_id: uuid.UUID | None
    organization_timezone: str
    kpis: AnalyticsKPIs
    activity_over_time: list[AnalyticsActivityPoint]
    corrective_vs_preventive: CorrectiveVsPreventive
    equipment_downtime: list[EquipmentDowntimePoint]
    most_reported_faults: list[MostReportedFaultPoint]
    recurring_issues_by_equipment: list[RecurringEquipmentIssuePoint]
    work_order_status_distribution: list[WOStatusDistributionPoint]
