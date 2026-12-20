"""Analytics SQL aggregation service (no hard-coded data, org TZ, NULL downtime excluded)."""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Date, cast, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock, org_today
from app.core.errors import AppError, ErrorCode
from app.core.tenancy import TenantContext
from app.models.domain import (
    AIAnalysis,
    AnalysisStatus,
    Department,
    Equipment,
    FaultReport,
    PreventiveMaintenanceSchedule,
    WorkOrder,
    WorkOrderStatus,
)
from app.modules.analytics.schemas import (
    AnalyticsActivityPoint,
    AnalyticsKPIs,
    AnalyticsOverviewResponse,
    CorrectiveVsPreventive,
    EquipmentDowntimePoint,
    MostReportedFaultPoint,
    RecurringEquipmentIssuePoint,
    WOStatusDistributionPoint,
)
from app.modules.work_orders.policies import OPEN_WO_STATUSES

MAX_ANALYTICS_SPAN_DAYS = 365


def _pct(part: int, whole: int) -> float:
    return round((part / whole) * 100.0, 1) if whole > 0 else 0.0


def _derive_fault_theme(ai_cause: str | None, symptoms: str | None) -> str:
    """Derive a concise deterministic label from AI primary cause or reported symptom."""
    if ai_cause and ai_cause.strip():
        return ai_cause.strip()[:60]
    if symptoms and symptoms.strip():
        first_clause = symptoms.strip().split(".")[0].split(",")[0].strip()
        words = first_clause.split()[:5]
        label = " ".join(words).strip()
        if label:
            return label[:60].capitalize()
    return "Unspecified fault"


async def get_analytics_overview(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    clock: Clock,
    from_date: date | None,
    to_date: date | None,
    department: Department | None,
    equipment_id: uuid.UUID | None,
) -> AnalyticsOverviewResponse:
    today = org_today(clock, tenant.timezone)
    end_date = to_date or today
    start_date = from_date or (end_date - timedelta(days=29))

    if start_date > end_date:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="from_date cannot be after to_date",
        )
    span_days = (end_date - start_date).days + 1
    if span_days > MAX_ANALYTICS_SPAN_DAYS:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Date range cannot exceed {MAX_ANALYTICS_SPAN_DAYS} days",
        )

    tz = tenant.timezone
    org_id = tenant.organization_id

    eq_filters: list[Any] = [Equipment.organization_id == org_id]
    if department is not None:
        eq_filters.append(Equipment.department == department.value)
    if equipment_id is not None:
        eq_filters.append(Equipment.id == equipment_id)

    # Local date expressions (strictly evaluated in organization IANA timezone).
    fault_day = cast(func.timezone(tz, FaultReport.observed_at), Date)
    wo_day = cast(func.timezone(tz, WorkOrder.created_at), Date)
    pm_done_day = cast(func.timezone(tz, PreventiveMaintenanceSchedule.completed_at), Date)

    # 1. Submitted/reviewed faults in range
    fault_filters = [
        FaultReport.organization_id == org_id,
        FaultReport.status.in_(("submitted", "reviewed")),
        fault_day >= start_date,
        fault_day <= end_date,
        *eq_filters,
    ]
    fault_daily_rows = (
        await session.execute(
            select(fault_day.label("d"), func.count(FaultReport.id))
            .join(
                Equipment,
                (Equipment.id == FaultReport.equipment_id)
                & (Equipment.organization_id == FaultReport.organization_id),
            )
            .where(*fault_filters)
            .group_by(fault_day)
        )
    ).all()
    fault_by_day: Counter[date] = Counter({r[0]: int(r[1]) for r in fault_daily_rows})
    faults_total = sum(fault_by_day.values())

    # Standalone faults (not linked to any Work Order) -> "other" bucket
    has_wo = exists(
        select(1).where(
            WorkOrder.organization_id == org_id,
            WorkOrder.source_fault_id == FaultReport.id,
        )
    )
    standalone_faults = int(
        (
            await session.execute(
                select(func.count(FaultReport.id))
                .join(
                    Equipment,
                    (Equipment.id == FaultReport.equipment_id)
                    & (Equipment.organization_id == FaultReport.organization_id),
                )
                .where(*fault_filters, ~has_wo)
            )
        ).scalar_one()
    )

    # 2. PM schedules in range (by due_date for completion rate & bucket, completed_at for trend)
    pm_range_filters = [
        PreventiveMaintenanceSchedule.organization_id == org_id,
        PreventiveMaintenanceSchedule.due_date >= start_date,
        PreventiveMaintenanceSchedule.due_date <= end_date,
        *eq_filters,
    ]
    pm_total = int(
        (
            await session.execute(
                select(func.count(PreventiveMaintenanceSchedule.id))
                .join(
                    Equipment,
                    (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
                    & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
                )
                .where(*pm_range_filters)
            )
        ).scalar_one()
    )
    pm_completed_in_due = int(
        (
            await session.execute(
                select(func.count(PreventiveMaintenanceSchedule.id))
                .join(
                    Equipment,
                    (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
                    & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
                )
                .where(*pm_range_filters, PreventiveMaintenanceSchedule.completed_at.is_not(None))
            )
        ).scalar_one()
    )
    pm_daily_rows = (
        await session.execute(
            select(pm_done_day.label("d"), func.count(PreventiveMaintenanceSchedule.id))
            .join(
                Equipment,
                (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
                & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
            )
            .where(
                PreventiveMaintenanceSchedule.organization_id == org_id,
                PreventiveMaintenanceSchedule.completed_at.is_not(None),
                pm_done_day >= start_date,
                pm_done_day <= end_date,
                *eq_filters,
            )
            .group_by(pm_done_day)
        )
    ).all()
    pm_by_day: Counter[date] = Counter({r[0]: int(r[1]) for r in pm_daily_rows})
    pm_completed_events = sum(pm_by_day.values())

    # 3. Work Orders in range
    wo_filters = [
        WorkOrder.organization_id == org_id,
        wo_day >= start_date,
        wo_day <= end_date,
        *eq_filters,
    ]
    wo_status_rows = (
        await session.execute(
            select(WorkOrder.status, func.count(WorkOrder.id))
            .join(
                Equipment,
                (Equipment.id == WorkOrder.equipment_id)
                & (Equipment.organization_id == WorkOrder.organization_id),
            )
            .where(*wo_filters)
            .group_by(WorkOrder.status)
        )
    ).all()
    wo_counts: dict[str, int] = {str(r[0]): int(r[1]) for r in wo_status_rows}
    wo_total_all = sum(wo_counts.values())
    wo_cancelled = wo_counts.get(WorkOrderStatus.CANCELLED.value, 0)
    wo_non_cancelled = wo_total_all - wo_cancelled
    wo_completed = wo_counts.get(WorkOrderStatus.COMPLETED.value, 0)
    open_wo = sum(wo_counts.get(s, 0) for s in OPEN_WO_STATUSES)

    wo_daily_rows = (
        await session.execute(
            select(wo_day.label("d"), func.count(WorkOrder.id))
            .join(
                Equipment,
                (Equipment.id == WorkOrder.equipment_id)
                & (Equipment.organization_id == WorkOrder.organization_id),
            )
            .where(*wo_filters, WorkOrder.status != WorkOrderStatus.CANCELLED.value)
            .group_by(wo_day)
        )
    ).all()
    wo_by_day: Counter[date] = Counter({r[0]: int(r[1]) for r in wo_daily_rows})

    # Recorded downtime (strictly non-null; NULL never treated as 0!)
    dt_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(WorkOrder.downtime_hours), 0),
                func.count(WorkOrder.downtime_hours),
            )
            .join(
                Equipment,
                (Equipment.id == WorkOrder.equipment_id)
                & (Equipment.organization_id == WorkOrder.organization_id),
            )
            .where(*wo_filters, WorkOrder.downtime_hours.is_not(None))
        )
    ).one()
    recorded_downtime = float(dt_row[0] or 0)
    downtime_count = int(dt_row[1] or 0)

    # Chart 1: Activity over time (filled across entire window)
    activity_over_time = [
        AnalyticsActivityPoint(
            date=start_date + timedelta(days=offset),
            count=(
                fault_by_day.get(start_date + timedelta(days=offset), 0)
                + pm_by_day.get(start_date + timedelta(days=offset), 0)
                + wo_by_day.get(start_date + timedelta(days=offset), 0)
            ),
        )
        for offset in range(span_days)
    ]

    # Chart 2: Corrective vs Preventive vs Other
    cvp_total = wo_non_cancelled + pm_total + standalone_faults
    cvp = CorrectiveVsPreventive(
        corrective=wo_non_cancelled,
        preventive=pm_total,
        other=standalone_faults,
        total=cvp_total,
        corrective_pct=_pct(wo_non_cancelled, cvp_total),
        preventive_pct=_pct(pm_total, cvp_total),
        other_pct=_pct(standalone_faults, cvp_total),
    )

    # Chart 3: Equipment Downtime (non-null only)
    eq_dt_rows = (
        await session.execute(
            select(
                Equipment.id,
                Equipment.equipment_code,
                Equipment.name,
                func.sum(WorkOrder.downtime_hours).label("total_dt"),
            )
            .join(
                Equipment,
                (Equipment.id == WorkOrder.equipment_id)
                & (Equipment.organization_id == WorkOrder.organization_id),
            )
            .where(*wo_filters, WorkOrder.downtime_hours.is_not(None))
            .group_by(Equipment.id, Equipment.equipment_code, Equipment.name)
            .order_by(func.sum(WorkOrder.downtime_hours).desc())
            .limit(10)
        )
    ).all()
    equipment_downtime = [
        EquipmentDowntimePoint(
            equipment_id=r[0],
            equipment_code=str(r[1]),
            equipment_name=str(r[2]),
            downtime_hours=round(float(r[3]), 2),
        )
        for r in eq_dt_rows
    ]

    # Chart 4: Most Reported Faults (derived from AI primary cause or symptom theme)
    fault_theme_rows = (
        await session.execute(
            select(FaultReport.id, FaultReport.symptoms)
            .join(
                Equipment,
                (Equipment.id == FaultReport.equipment_id)
                & (Equipment.organization_id == FaultReport.organization_id),
            )
            .where(*fault_filters)
        )
    ).all()
    fault_ids = [r[0] for r in fault_theme_rows]
    cause_by_fault: dict[uuid.UUID, str] = {}
    if fault_ids:
        analysis_rows = (
            await session.execute(
                select(AIAnalysis.fault_id, AIAnalysis.structured_result)
                .where(
                    AIAnalysis.organization_id == org_id,
                    AIAnalysis.fault_id.in_(fault_ids),
                    AIAnalysis.status == AnalysisStatus.READY.value,
                )
                .order_by(AIAnalysis.attempt_no.desc())
            )
        ).all()
        for fid, sres in analysis_rows:
            if fid not in cause_by_fault and isinstance(sres, dict):
                causes = sres.get("possible_causes")
                if isinstance(causes, list) and causes and isinstance(causes[0], dict):
                    name = causes[0].get("name")
                    if isinstance(name, str) and name.strip():
                        cause_by_fault[fid] = name.strip()

    theme_counter: Counter[str] = Counter()
    for fid, symptoms in fault_theme_rows:
        theme = _derive_fault_theme(cause_by_fault.get(fid), symptoms)
        theme_counter[theme] += 1
    most_reported_faults = [
        MostReportedFaultPoint(label=label, count=count)
        for label, count in theme_counter.most_common(10)
    ]

    # Chart 5: Recurring Issues by Equipment
    rec_rows = (
        await session.execute(
            select(
                Equipment.id,
                Equipment.equipment_code,
                Equipment.name,
                func.count(FaultReport.id).label("fault_cnt"),
            )
            .join(
                Equipment,
                (Equipment.id == FaultReport.equipment_id)
                & (Equipment.organization_id == FaultReport.organization_id),
            )
            .where(*fault_filters)
            .group_by(Equipment.id, Equipment.equipment_code, Equipment.name)
            .order_by(func.count(FaultReport.id).desc())
            .limit(10)
        )
    ).all()
    recurring_issues = [
        RecurringEquipmentIssuePoint(
            equipment_id=r[0],
            equipment_code=str(r[1]),
            equipment_name=str(r[2]),
            fault_count=int(r[3]),
        )
        for r in rec_rows
    ]

    # Chart 6: Work Order Status Distribution across ALL 6 canonical statuses
    wo_dist = [
        WOStatusDistributionPoint(
            status=st,
            count=wo_counts.get(st.value, 0),
            percentage=_pct(wo_counts.get(st.value, 0), wo_total_all),
        )
        for st in WorkOrderStatus
    ]

    denom = pm_total + wo_non_cancelled
    completion_pct = _pct(pm_completed_in_due + wo_completed, denom)

    return AnalyticsOverviewResponse(
        from_date=start_date,
        to_date=end_date,
        department=department,
        equipment_id=equipment_id,
        organization_timezone=tz,
        kpis=AnalyticsKPIs(
            total_maintenance_activities=faults_total + pm_completed_events + wo_non_cancelled,
            recorded_downtime_hours=round(recorded_downtime, 2),
            downtime_records_count=downtime_count,
            completion_rate_pct=completion_pct,
            open_work_orders=open_wo,
        ),
        activity_over_time=activity_over_time,
        corrective_vs_preventive=cvp,
        equipment_downtime=equipment_downtime,
        most_reported_faults=most_reported_faults,
        recurring_issues_by_equipment=recurring_issues,
        work_order_status_distribution=wo_dist,
    )
