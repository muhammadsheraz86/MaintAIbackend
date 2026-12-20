"""Dashboard service computing KPIs, trend, alerts, and recent activity via shared predicates."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock, org_today
from app.core.tenancy import TenantContext
from app.models.core import ActivityLog, MemberRole, User
from app.models.domain import (
    Equipment,
    FaultReport,
    PreventiveMaintenanceSchedule,
    WorkOrder,
    WorkOrderStatus,
)
from app.modules.dashboard.schemas import (
    DashboardAlertItem,
    DashboardAlertsResponse,
    DashboardKPIs,
    DashboardQuickActions,
    DashboardResponse,
    FaultTrendPoint,
    HealthBreakdown,
    RecentActivityItem,
)
from app.modules.equipment.repository import get_equipment_summary_counts
from app.modules.faults.repository import build_critical_fault_predicate
from app.modules.maintenance.repository import get_pm_summary_counts
from app.modules.work_orders.repository import get_wo_summary_counts


async def get_dashboard_alerts(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    clock: Clock,
    limit: int = 20,
) -> DashboardAlertsResponse:
    today = org_today(clock, tenant.timezone)
    tomorrow = today + timedelta(days=1)
    alerts: list[DashboardAlertItem] = []

    # 1. Critical unreviewed faults (shared predicate)
    crit_rows = (
        await session.execute(
            select(
                FaultReport.id,
                FaultReport.equipment_id,
                Equipment.equipment_code,
                FaultReport.symptoms,
                FaultReport.danger_flag,
            )
            .join(
                Equipment,
                (Equipment.id == FaultReport.equipment_id)
                & (Equipment.organization_id == FaultReport.organization_id),
            )
            .where(build_critical_fault_predicate(tenant.organization_id))
            .order_by(FaultReport.observed_at.desc())
            .limit(10)
        )
    ).all()
    for fid, eq_id, eq_code, symptoms, danger_flag in crit_rows:
        alerts.append(
            DashboardAlertItem(
                alert_type="critical_fault",
                severity="critical",
                title=f"{eq_code} — Critical Fault",
                subtitle=(
                    "Immediate danger flagged."
                    if danger_flag
                    else (str(symptoms or "Critical risk identified by AI.")[:90])
                ),
                entity_type="fault",
                entity_id=fid,
                equipment_id=eq_id,
                equipment_code=str(eq_code),
            )
        )

    # 2. PM due past due / today / tomorrow
    pm_rows = (
        await session.execute(
            select(
                PreventiveMaintenanceSchedule.id,
                PreventiveMaintenanceSchedule.equipment_id,
                Equipment.equipment_code,
                PreventiveMaintenanceSchedule.due_date,
            )
            .join(
                Equipment,
                (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
                & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
            )
            .where(
                PreventiveMaintenanceSchedule.organization_id == tenant.organization_id,
                PreventiveMaintenanceSchedule.completed_at.is_(None),
                PreventiveMaintenanceSchedule.due_date <= tomorrow,
            )
            .order_by(PreventiveMaintenanceSchedule.due_date.asc())
            .limit(15)
        )
    ).all()
    for sched_id, eq_id, eq_code, due_date in pm_rows:
        if due_date < today:
            days = (today - due_date).days
            alerts.append(
                DashboardAlertItem(
                    alert_type="pm_past_due",
                    severity="critical",
                    title=f"{eq_code} — Inspection Past Due",
                    subtitle=f"Past due by {days} day(s).",
                    entity_type="maintenance",
                    entity_id=sched_id,
                    equipment_id=eq_id,
                    equipment_code=str(eq_code),
                )
            )
        elif due_date == today:
            alerts.append(
                DashboardAlertItem(
                    alert_type="pm_due_today",
                    severity="warning",
                    title=f"{eq_code} — Inspection Due Today",
                    subtitle="Scheduled preventive maintenance due today.",
                    entity_type="maintenance",
                    entity_id=sched_id,
                    equipment_id=eq_id,
                    equipment_code=str(eq_code),
                )
            )
        else:
            alerts.append(
                DashboardAlertItem(
                    alert_type="pm_due_soon",
                    severity="info",
                    title=f"{eq_code} — Inspection Due Soon",
                    subtitle="Scheduled preventive maintenance due tomorrow.",
                    entity_type="maintenance",
                    entity_id=sched_id,
                    equipment_id=eq_id,
                    equipment_code=str(eq_code),
                )
            )

    # 3. Pending Work Order Approvals (Manager sees all pending approvals prominently)
    wo_rows = (
        await session.execute(
            select(
                WorkOrder.id,
                WorkOrder.work_order_no,
                WorkOrder.equipment_id,
                Equipment.equipment_code,
            )
            .join(
                Equipment,
                (Equipment.id == WorkOrder.equipment_id)
                & (Equipment.organization_id == WorkOrder.organization_id),
            )
            .where(
                WorkOrder.organization_id == tenant.organization_id,
                WorkOrder.status == WorkOrderStatus.PENDING_APPROVAL.value,
            )
            .order_by(WorkOrder.created_at.asc())
            .limit(10)
        )
    ).all()
    for wo_id, wo_no, eq_id, eq_code in wo_rows:
        alerts.append(
            DashboardAlertItem(
                alert_type="wo_pending_approval",
                severity="warning",
                title=f"{wo_no} — Approval Required",
                subtitle=f"Work order for {eq_code} awaiting manager approval.",
                entity_type="work_order",
                entity_id=wo_id,
                equipment_id=eq_id,
                equipment_code=str(eq_code),
            )
        )

    trimmed = alerts[:limit]
    return DashboardAlertsResponse(items=trimmed, total=len(alerts))


async def get_dashboard(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    clock: Clock,
    trend_days: int = 7,
) -> DashboardResponse:
    today = org_today(clock, tenant.timezone)
    start_date = today - timedelta(days=trend_days - 1)

    eq_summary = await get_equipment_summary_counts(session, organization_id=tenant.organization_id)
    pm_summary = await get_pm_summary_counts(
        session, organization_id=tenant.organization_id, org_today_date=today
    )
    wo_summary = await get_wo_summary_counts(session, organization_id=tenant.organization_id)

    critical_faults = int(
        (
            await session.execute(
                select(func.count(FaultReport.id)).where(
                    build_critical_fault_predicate(tenant.organization_id)
                )
            )
        ).scalar_one()
    )

    open_wo = (
        wo_summary.pending_approval
        + wo_summary.assigned
        + wo_summary.in_progress
        + wo_summary.waiting_for_parts
    )

    # Fault trend: unique submitted/reviewed reports by local date (excludes drafts/retries)
    local_day = cast(func.timezone(tenant.timezone, FaultReport.observed_at), Date)
    trend_rows = (
        await session.execute(
            select(local_day.label("d"), func.count(FaultReport.id).label("cnt"))
            .where(
                FaultReport.organization_id == tenant.organization_id,
                FaultReport.status.in_(("submitted", "reviewed")),
                local_day >= start_date,
                local_day <= today,
            )
            .group_by(local_day)
            .order_by(local_day.asc())
        )
    ).all()
    counts_by_day: dict[date, int] = {r[0]: int(r[1]) for r in trend_rows}
    fault_trend = [
        FaultTrendPoint(
            date=start_date + timedelta(days=offset),
            count=counts_by_day.get(start_date + timedelta(days=offset), 0),
        )
        for offset in range(trend_days)
    ]

    alerts_res = await get_dashboard_alerts(session, tenant=tenant, clock=clock, limit=10)

    # Recent activity feed (latest 10 persisted audit entries)
    act_rows = (
        await session.execute(
            select(ActivityLog, User.full_name)
            .outerjoin(User, User.id == ActivityLog.actor_id)
            .where(ActivityLog.organization_id == tenant.organization_id)
            .order_by(ActivityLog.occurred_at.desc())
            .limit(10)
        )
    ).all()
    recent_activity = [
        RecentActivityItem(
            id=log.id,
            entity_type=log.entity_type,
            entity_id=log.entity_id,
            action=log.action,
            previous_state=log.previous_state,
            new_state=log.new_state,
            actor_name=actor_name,
            equipment_code=str(log.metadata_json["equipment_code"])
            if isinstance(log.metadata_json, dict) and log.metadata_json.get("equipment_code")
            else None,
            issue_summary=str(log.metadata_json.get("work_order_no") or log.action)
            if isinstance(log.metadata_json, dict)
            else log.action,
            occurred_at=log.occurred_at,
        )
        for log, actor_name in act_rows
    ]

    first_name = (
        tenant.user.full_name.strip().split()[0] if tenant.user.full_name.strip() else "User"
    )
    role = tenant.role

    return DashboardResponse(
        greeting_name=first_name,
        organization_name=tenant.membership.organization_name,
        organization_timezone=tenant.timezone,
        is_demo=tenant.membership.organization_is_demo,
        kpis=DashboardKPIs(
            total_equipment=eq_summary.total,
            operational_equipment=eq_summary.operational,
            under_maintenance_equipment=eq_summary.under_maintenance,
            critical_faults=critical_faults,
            open_work_orders=open_wo,
            upcoming_pm=pm_summary.due_soon,
        ),
        health_breakdown=HealthBreakdown(
            operational=eq_summary.operational,
            inspection_required=eq_summary.inspection_required,
            under_maintenance=eq_summary.under_maintenance,
            critical=eq_summary.critical,
        ),
        fault_trend=fault_trend,
        alerts=alerts_res.items,
        recent_activity=recent_activity,
        quick_actions=DashboardQuickActions(
            can_create_fault=role in (MemberRole.ENGINEER, MemberRole.MANAGER),
            can_register_equipment=role
            in (MemberRole.ENGINEER, MemberRole.MANAGER, MemberRole.ADMIN),
            can_create_work_order=role == MemberRole.ENGINEER,
            can_create_schedule=role == MemberRole.ENGINEER,
        ),
    )
