"""Service logic for Work Orders: atomic numbering, approval, state machine, & notifications."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.idempotency import check_idempotency, hash_request_payload, save_idempotency
from app.core.tenancy import TenantContext
from app.models.domain import Department, WorkOrder, WorkOrderPriority, WorkOrderStatus
from app.modules.equipment.repository import require_active_equipment
from app.modules.members.repository import append_activity_log
from app.modules.notifications.service import (
    notify_wo_assigned,
    notify_wo_pending_approval,
    notify_wo_terminal,
)
from app.modules.work_orders import policies, repository
from app.modules.work_orders.schemas import (
    WOApproveAssignRequest,
    WOCancelRequest,
    WOCreateRequest,
    WOHistoryEvent,
    WorkOrderListResponse,
    WorkOrderResponse,
    WOTransitionRequest,
    WOUpdateRequest,
)


def _to_response(
    wo: WorkOrder,
    *,
    eq_code: str,
    eq_name: str,
    dept: str,
    creator_name: str,
    assignee_name: str | None,
    history: list[WOHistoryEvent],
) -> WorkOrderResponse:
    return WorkOrderResponse(
        id=wo.id,
        organization_id=wo.organization_id,
        sequence_no=wo.sequence_no,
        work_order_no=wo.work_order_no,
        equipment_id=wo.equipment_id,
        equipment_code=eq_code,
        equipment_name=eq_name,
        department=Department(dept),
        source_fault_id=wo.source_fault_id,
        issue=wo.issue,
        priority=WorkOrderPriority(wo.priority),
        status=WorkOrderStatus(wo.status),
        created_by=wo.created_by,
        created_by_name=creator_name,
        assignee_id=wo.assignee_id,
        assignee_name=assignee_name,
        approved_by=wo.approved_by,
        approved_at=wo.approved_at,
        started_at=wo.started_at,
        completed_at=wo.completed_at,
        downtime_hours=wo.downtime_hours,
        cancelled_by=wo.cancelled_by,
        cancelled_at=wo.cancelled_at,
        version=wo.version,
        history=history,
        created_at=wo.created_at,
        updated_at=wo.updated_at,
    )


async def list_work_orders(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    equipment_id: uuid.UUID | None,
    priority: WorkOrderPriority | None,
    status: WorkOrderStatus | None,
    open_only: bool,
    assignee_id: uuid.UUID | None,
    q: str | None,
    limit: int,
    offset: int,
) -> WorkOrderListResponse:
    rows, total = await repository.list_work_orders(
        session,
        organization_id=tenant.organization_id,
        equipment_id=equipment_id,
        priority=priority,
        status=status,
        open_only=open_only,
        assignee_id=assignee_id,
        q=q,
        limit=limit,
        offset=offset,
    )
    summary = await repository.get_wo_summary_counts(
        session, organization_id=tenant.organization_id
    )
    return WorkOrderListResponse(
        items=[
            _to_response(
                wo,
                eq_code=eq_code,
                eq_name=eq_name,
                dept=dept,
                creator_name=creator_name,
                assignee_name=assignee_name,
                history=[],
            )
            for wo, eq_code, eq_name, dept, creator_name, assignee_name in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
        summary_counts=summary,
    )


async def get_work_order(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    work_order_id: uuid.UUID,
) -> WorkOrderResponse:
    found = await repository.get_work_order_detail(
        session, organization_id=tenant.organization_id, work_order_id=work_order_id
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Work order not found")
    wo, eq_code, eq_name, dept, creator_name, assignee_name = found
    history = await repository.get_wo_history(
        session, organization_id=tenant.organization_id, work_order_id=wo.id
    )
    return _to_response(
        wo,
        eq_code=eq_code,
        eq_name=eq_name,
        dept=dept,
        creator_name=creator_name,
        assignee_name=assignee_name,
        history=history,
    )


async def create_work_order(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    payload: WOCreateRequest,
    settings: Settings,
    clock: Clock,
    idempotency_key: str | None,
) -> tuple[WorkOrderResponse, bool]:
    policies.require_create_wo(tenant.role)
    route_key = "POST /api/v1/work-orders"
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
        return WorkOrderResponse.model_validate(replay.response_body), True

    equipment = await require_active_equipment(
        session,
        organization_id=tenant.organization_id,
        equipment_id=payload.equipment_id,
    )

    if payload.source_fault_id is not None:
        fault = await repository.get_source_fault_in_org(
            session,
            organization_id=tenant.organization_id,
            fault_id=payload.source_fault_id,
        )
        if fault is None:
            raise AppError(code=ErrorCode.NOT_FOUND, message="Source fault report not found")
        if fault.equipment_id != equipment.id:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="Source fault report does not belong to the selected equipment",
            )

    seq = await repository.allocate_next_sequence(session, organization_id=tenant.organization_id)
    wo_no = policies.format_work_order_no(seq)
    now = clock.now_utc()

    wo = WorkOrder(
        organization_id=tenant.organization_id,
        sequence_no=seq,
        work_order_no=wo_no,
        equipment_id=equipment.id,
        source_fault_id=payload.source_fault_id,
        issue=payload.issue,
        priority=payload.priority.value,
        status=WorkOrderStatus.PENDING_APPROVAL.value,
        created_by=tenant.user.id,
        assignee_id=None,
        version=1,
        created_at=now,
        updated_at=now,
    )
    session.add(wo)
    await session.flush()

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="work_order",
        entity_id=wo.id,
        action="wo_created",
        previous_state=None,
        new_state=WorkOrderStatus.PENDING_APPROVAL.value,
        metadata={
            "work_order_no": wo.work_order_no,
            "equipment_code": equipment.equipment_code,
            "priority": wo.priority,
        },
        occurred_at=now,
    )
    await notify_wo_pending_approval(
        session,
        organization_id=tenant.organization_id,
        work_order_id=wo.id,
        work_order_no=wo.work_order_no,
        equipment_id=equipment.id,
        equipment_code=equipment.equipment_code,
        clock=clock,
    )

    history = await repository.get_wo_history(
        session, organization_id=tenant.organization_id, work_order_id=wo.id
    )
    response = _to_response(
        wo,
        eq_code=equipment.equipment_code,
        eq_name=equipment.name,
        dept=equipment.department,
        creator_name=tenant.user.full_name,
        assignee_name=None,
        history=history,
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


async def approve_and_assign(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    work_order_id: uuid.UUID,
    payload: WOApproveAssignRequest,
    clock: Clock,
) -> WorkOrderResponse:
    policies.require_manager_only(tenant.role, "approve and assign work orders")
    found = await repository.get_work_order_detail(
        session,
        organization_id=tenant.organization_id,
        work_order_id=work_order_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Work order not found")

    wo, eq_code, eq_name, dept, creator_name, _ = found
    policies.require_version_match(expected_version=payload.version, actual_version=wo.version)
    policies.check_approve_assign(
        actor_role=tenant.role,
        current_status=WorkOrderStatus(wo.status),
    )

    engineer = await repository.get_active_engineer(
        session,
        organization_id=tenant.organization_id,
        engineer_id=payload.engineer_id,
    )
    if engineer is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Assignee must be an active Maintenance Engineer in this workspace",
        )

    now = clock.now_utc()
    wo.status = WorkOrderStatus.ASSIGNED.value
    wo.assignee_id = engineer.id
    wo.approved_by = tenant.user.id
    wo.approved_at = now
    wo.version += 1
    wo.updated_at = now
    await session.flush()

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="work_order",
        entity_id=wo.id,
        action="wo_approved_assigned",
        previous_state=WorkOrderStatus.PENDING_APPROVAL.value,
        new_state=WorkOrderStatus.ASSIGNED.value,
        metadata={
            "work_order_no": wo.work_order_no,
            "equipment_code": eq_code,
            "assignee_id": str(engineer.id),
        },
        occurred_at=now,
    )
    await notify_wo_assigned(
        session,
        organization_id=tenant.organization_id,
        work_order_id=wo.id,
        work_order_no=wo.work_order_no,
        equipment_id=wo.equipment_id,
        equipment_code=eq_code,
        assignee_user_id=engineer.id,
        clock=clock,
    )
    await session.flush()
    await session.refresh(wo)
    history = await repository.get_wo_history(
        session, organization_id=tenant.organization_id, work_order_id=wo.id
    )
    response = _to_response(
        wo,
        eq_code=eq_code,
        eq_name=eq_name,
        dept=dept,
        creator_name=creator_name,
        assignee_name=engineer.full_name,
        history=history,
    )
    await session.commit()
    return response


async def transition_work_order(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    work_order_id: uuid.UUID,
    payload: WOTransitionRequest,
    clock: Clock,
) -> WorkOrderResponse:
    found = await repository.get_work_order_detail(
        session,
        organization_id=tenant.organization_id,
        work_order_id=work_order_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Work order not found")

    wo, eq_code, eq_name, dept, creator_name, assignee_name = found
    policies.require_version_match(expected_version=payload.version, actual_version=wo.version)

    prev_status = WorkOrderStatus(wo.status)
    next_status = policies.resolve_engineer_transition(
        actor_role=tenant.role,
        actor_user_id=tenant.user.id,
        assignee_id=wo.assignee_id,
        current_status=prev_status,
        action=payload.action,
    )

    if payload.downtime_hours is not None and payload.action != policies.WOAction.COMPLETE:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="downtime_hours may only be provided when completing a work order",
        )

    now = clock.now_utc()
    wo.status = next_status.value
    if next_status == WorkOrderStatus.IN_PROGRESS and wo.started_at is None:
        wo.started_at = now
    if next_status == WorkOrderStatus.COMPLETED:
        wo.completed_at = now
        wo.downtime_hours = payload.downtime_hours  # nullable; NEVER coerced to 0
    wo.version += 1
    wo.updated_at = now
    await session.flush()

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="work_order",
        entity_id=wo.id,
        action=f"wo_{payload.action.value}",
        previous_state=prev_status.value,
        new_state=next_status.value,
        metadata={
            "work_order_no": wo.work_order_no,
            "equipment_code": eq_code,
            "downtime_hours": str(wo.downtime_hours) if wo.downtime_hours is not None else None,
        },
        occurred_at=now,
    )
    if next_status == WorkOrderStatus.COMPLETED:
        await notify_wo_terminal(
            session,
            organization_id=tenant.organization_id,
            actor_user_id=tenant.user.id,
            work_order_id=wo.id,
            work_order_no=wo.work_order_no,
            equipment_id=wo.equipment_id,
            equipment_code=eq_code,
            creator_user_id=wo.created_by,
            assignee_user_id=wo.assignee_id,
            new_status=next_status,
            clock=clock,
        )
    await session.flush()
    await session.refresh(wo)
    history = await repository.get_wo_history(
        session, organization_id=tenant.organization_id, work_order_id=wo.id
    )
    response = _to_response(
        wo,
        eq_code=eq_code,
        eq_name=eq_name,
        dept=dept,
        creator_name=creator_name,
        assignee_name=assignee_name,
        history=history,
    )
    await session.commit()
    return response


async def update_work_order(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    work_order_id: uuid.UUID,
    payload: WOUpdateRequest,
    clock: Clock,
) -> WorkOrderResponse:
    found = await repository.get_work_order_detail(
        session,
        organization_id=tenant.organization_id,
        work_order_id=work_order_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Work order not found")

    wo, eq_code, eq_name, dept, creator_name, assignee_name = found
    policies.require_version_match(expected_version=payload.version, actual_version=wo.version)
    policies.check_edit_wo(
        actor_role=tenant.role,
        actor_user_id=tenant.user.id,
        assignee_id=wo.assignee_id,
        current_status=WorkOrderStatus(wo.status),
    )

    changed: list[str] = []
    if payload.issue is not None and payload.issue != wo.issue:
        wo.issue = payload.issue
        changed.append("issue")
    if payload.priority is not None and payload.priority.value != wo.priority:
        wo.priority = payload.priority.value
        changed.append("priority")

    if changed:
        now = clock.now_utc()
        wo.version += 1
        wo.updated_at = now
        await session.flush()
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="work_order",
            entity_id=wo.id,
            action="wo_edited",
            previous_state=wo.status,
            new_state=wo.status,
            metadata={"work_order_no": wo.work_order_no, "fields": changed},
            occurred_at=now,
        )
        await session.refresh(wo)
        history = await repository.get_wo_history(
            session, organization_id=tenant.organization_id, work_order_id=wo.id
        )
        response = _to_response(
            wo,
            eq_code=eq_code,
            eq_name=eq_name,
            dept=dept,
            creator_name=creator_name,
            assignee_name=assignee_name,
            history=history,
        )
        await session.commit()
        return response

    history = await repository.get_wo_history(
        session, organization_id=tenant.organization_id, work_order_id=wo.id
    )
    return _to_response(
        wo,
        eq_code=eq_code,
        eq_name=eq_name,
        dept=dept,
        creator_name=creator_name,
        assignee_name=assignee_name,
        history=history,
    )


async def cancel_work_order(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    work_order_id: uuid.UUID,
    payload: WOCancelRequest,
    clock: Clock,
) -> WorkOrderResponse:
    policies.require_manager_only(tenant.role, "cancel work orders")
    found = await repository.get_work_order_detail(
        session,
        organization_id=tenant.organization_id,
        work_order_id=work_order_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Work order not found")

    wo, eq_code, eq_name, dept, creator_name, assignee_name = found
    policies.require_version_match(expected_version=payload.version, actual_version=wo.version)

    prev_status = WorkOrderStatus(wo.status)
    policies.check_cancel_wo(actor_role=tenant.role, current_status=prev_status)

    now = clock.now_utc()
    wo.status = WorkOrderStatus.CANCELLED.value
    wo.cancelled_by = tenant.user.id
    wo.cancelled_at = now
    wo.version += 1
    wo.updated_at = now
    await session.flush()

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="work_order",
        entity_id=wo.id,
        action="wo_cancelled",
        previous_state=prev_status.value,
        new_state=WorkOrderStatus.CANCELLED.value,
        metadata={"work_order_no": wo.work_order_no, "equipment_code": eq_code},
        occurred_at=now,
    )
    await notify_wo_terminal(
        session,
        organization_id=tenant.organization_id,
        actor_user_id=tenant.user.id,
        work_order_id=wo.id,
        work_order_no=wo.work_order_no,
        equipment_id=wo.equipment_id,
        equipment_code=eq_code,
        creator_user_id=wo.created_by,
        assignee_user_id=wo.assignee_id,
        new_status=WorkOrderStatus.CANCELLED,
        clock=clock,
    )
    await session.flush()
    await session.refresh(wo)
    history = await repository.get_wo_history(
        session, organization_id=tenant.organization_id, work_order_id=wo.id
    )
    response = _to_response(
        wo,
        eq_code=eq_code,
        eq_name=eq_name,
        dept=dept,
        creator_name=creator_name,
        assignee_name=assignee_name,
        history=history,
    )
    await session.commit()
    return response
