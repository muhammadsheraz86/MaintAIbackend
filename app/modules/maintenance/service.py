"""Service logic for Preventive Maintenance scheduling and owner completion."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock, org_today
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.idempotency import check_idempotency, hash_request_payload, save_idempotency
from app.core.tenancy import TenantContext
from app.models.domain import Department, PreventiveMaintenanceSchedule
from app.modules.equipment.repository import require_active_equipment
from app.modules.maintenance import policies, repository
from app.modules.maintenance.policies import PMDerivedStatus, derive_pm_status
from app.modules.maintenance.schemas import PMCreateRequest, PMListResponse, PMScheduleResponse
from app.modules.members.repository import append_activity_log


async def list_schedules(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    clock: Clock,
    from_date: date | None,
    to_date: date | None,
    equipment_id: uuid.UUID | None,
    department: Department | None,
    status: PMDerivedStatus | None,
    q: str | None,
    limit: int,
    offset: int,
) -> PMListResponse:
    today = org_today(clock, tenant.timezone)
    rows, total = await repository.list_pm_schedules(
        session,
        organization_id=tenant.organization_id,
        org_today_date=today,
        from_date=from_date,
        to_date=to_date,
        equipment_id=equipment_id,
        department=department,
        status=status,
        q=q,
        limit=limit,
        offset=offset,
    )
    summary = await repository.get_pm_summary_counts(
        session,
        organization_id=tenant.organization_id,
        org_today_date=today,
    )
    items = [
        PMScheduleResponse(
            id=sched.id,
            organization_id=sched.organization_id,
            equipment_id=sched.equipment_id,
            equipment_code=eq_code,
            equipment_name=eq_name,
            department=Department(dept),
            engineer_id=sched.engineer_id,
            engineer_name=eng_name,
            due_date=sched.due_date,
            status=PMDerivedStatus(derived_status),
            days_past_due=days_past_due,
            completed_at=sched.completed_at,
            completed_by=sched.completed_by,
            created_by=sched.created_by,
            created_at=sched.created_at,
            updated_at=sched.updated_at,
        )
        for sched, eq_code, eq_name, dept, eng_name, derived_status, days_past_due in rows
    ]
    return PMListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        summary_counts=summary,
    )


async def create_schedule(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    payload: PMCreateRequest,
    settings: Settings,
    clock: Clock,
    idempotency_key: str | None,
) -> tuple[PMScheduleResponse, bool]:
    policies.require_create_pm(tenant.role)
    route_key = "POST /api/v1/maintenance"
    req_hash = hash_request_payload(payload.model_dump(mode="json"))

    replay = await check_idempotency(
        session,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
        route=route_key,
        key=idempotency_key,
        request_hash=req_hash,
        clock=clock,
    )
    if replay is not None:
        return PMScheduleResponse.model_validate(replay.response_body), True

    today = org_today(clock, tenant.timezone)
    policies.validate_due_date_not_past(due_date=payload.due_date, org_today_date=today)

    equipment = await require_active_equipment(
        session,
        organization_id=tenant.organization_id,
        equipment_id=payload.equipment_id,
    )

    now = clock.now_utc()
    schedule = PreventiveMaintenanceSchedule(
        organization_id=tenant.organization_id,
        equipment_id=equipment.id,
        engineer_id=tenant.user.id,  # ALWAYS derived from caller
        due_date=payload.due_date,
        completed_at=None,
        completed_by=None,
        created_by=tenant.user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(schedule)
    await session.flush()

    derived_status, days_past_due = derive_pm_status(
        due_date=schedule.due_date,
        completed_at=None,
        org_today_date=today,
    )

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="maintenance",
        entity_id=schedule.id,
        action="pm_scheduled",
        previous_state=None,
        new_state=derived_status.value,
        metadata={
            "equipment_code": equipment.equipment_code,
            "due_date": schedule.due_date.isoformat(),
        },
        occurred_at=now,
    )

    response = PMScheduleResponse(
        id=schedule.id,
        organization_id=schedule.organization_id,
        equipment_id=schedule.equipment_id,
        equipment_code=equipment.equipment_code,
        equipment_name=equipment.name,
        department=Department(equipment.department),
        engineer_id=schedule.engineer_id,
        engineer_name=tenant.user.full_name,
        due_date=schedule.due_date,
        status=derived_status,
        days_past_due=days_past_due,
        completed_at=None,
        completed_by=None,
        created_by=schedule.created_by,
        created_at=schedule.created_at,
        updated_at=schedule.updated_at,
    )
    await save_idempotency(
        session,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
        route=route_key,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=response.model_dump(mode="json"),
        clock=clock,
        ttl_hours=settings.idempotency_ttl_hours,
    )
    await session.commit()
    return response, False


async def complete_schedule(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    schedule_id: uuid.UUID,
    clock: Clock,
) -> PMScheduleResponse:
    found = await repository.get_pm_by_id(
        session,
        organization_id=tenant.organization_id,
        schedule_id=schedule_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Inspection schedule not found")

    sched, eq_code, eq_name, dept, eng_name = found
    policies.require_pm_completion_owner(
        actor_role=tenant.role,
        actor_user_id=tenant.user.id,
        owner_engineer_id=sched.engineer_id,
        completed_at=sched.completed_at,
    )

    today = org_today(clock, tenant.timezone)
    prev_status, _ = derive_pm_status(
        due_date=sched.due_date, completed_at=None, org_today_date=today
    )
    now = clock.now_utc()
    sched.completed_at = now
    sched.completed_by = tenant.user.id
    sched.updated_at = now
    await session.flush()

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="maintenance",
        entity_id=sched.id,
        action="pm_completed",
        previous_state=prev_status.value,
        new_state=PMDerivedStatus.COMPLETED.value,
        metadata={"equipment_code": eq_code, "due_date": sched.due_date.isoformat()},
        occurred_at=now,
    )
    await session.refresh(sched)
    response = PMScheduleResponse(
        id=sched.id,
        organization_id=sched.organization_id,
        equipment_id=sched.equipment_id,
        equipment_code=eq_code,
        equipment_name=eq_name,
        department=Department(dept),
        engineer_id=sched.engineer_id,
        engineer_name=eng_name,
        due_date=sched.due_date,
        status=PMDerivedStatus.COMPLETED,
        days_past_due=0,
        completed_at=sched.completed_at,
        completed_by=sched.completed_by,
        created_by=sched.created_by,
        created_at=sched.created_at,
        updated_at=sched.updated_at,
    )
    await session.commit()
    return response
