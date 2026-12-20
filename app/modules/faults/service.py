"""Service logic for Fault Intake, readings validation, and attachment management."""

from __future__ import annotations

import uuid
from datetime import UTC

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.idempotency import check_idempotency, hash_request_payload, save_idempotency
from app.core.tenancy import TenantContext
from app.models.domain import FaultAttachment, FaultReport, FaultStatus
from app.modules.equipment.repository import require_active_equipment
from app.modules.faults import policies, repository
from app.modules.faults.schemas import (
    CANONICAL_READING_UNITS,
    FaultAttachmentResponse,
    FaultCreateRequest,
    FaultListResponse,
    FaultResponse,
    FaultUpdateRequest,
    OperatingParameters,
)
from app.modules.members.repository import append_activity_log
from app.modules.notifications.service import notify_critical_fault
from app.platform.image_ops import HardenedImage
from app.platform.storage import StorageService, infer_image_ext_from_public_id


def _att_to_response(att: FaultAttachment, storage: StorageService) -> FaultAttachmentResponse:
    url = storage.get_signed_url(
        att.public_id,
        resource_type="image",
        file_ext=infer_image_ext_from_public_id(att.public_id),
    )
    return FaultAttachmentResponse(
        id=att.id,
        fault_id=att.fault_id,
        sha256=att.sha256,
        byte_size=att.byte_size,
        mime_type=att.mime_type,
        width=att.width,
        height=att.height,
        quality_result=att.quality_result,
        url=url,
        uploader_id=att.uploader_id,
        created_at=att.created_at,
    )


def _fault_to_response(
    fault: FaultReport,
    equipment_code: str,
    equipment_name: str,
    attachments: list[FaultAttachment],
    storage: StorageService,
) -> FaultResponse:
    return FaultResponse(
        id=fault.id,
        organization_id=fault.organization_id,
        equipment_id=fault.equipment_id,
        equipment_code=equipment_code,
        equipment_name=equipment_name,
        reporter_id=fault.reporter_id,
        symptoms=fault.symptoms,
        parameters=fault.parameters,
        reading_units=dict(CANONICAL_READING_UNITS),
        observed_at=fault.observed_at,
        prior_notes=fault.prior_notes,
        danger_flag=fault.danger_flag,
        status=FaultStatus(fault.status),
        attachments=[_att_to_response(a, storage) for a in attachments],
        created_at=fault.created_at,
        updated_at=fault.updated_at,
    )


def _normalize_parameters(params: OperatingParameters | None) -> dict[str, float | None] | None:
    if params is None:
        return None
    dumped = params.model_dump()
    return {k: dumped.get(k) for k in CANONICAL_READING_UNITS}


async def list_faults(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
    equipment_id: uuid.UUID | None,
    status: FaultStatus | None,
    critical_only: bool,
    q: str | None,
    limit: int,
    offset: int,
) -> FaultListResponse:
    rows, total = await repository.list_faults(
        session,
        organization_id=tenant.organization_id,
        equipment_id=equipment_id,
        status=status.value if status else None,
        critical_only=critical_only,
        q=q,
        limit=limit,
        offset=offset,
    )
    fault_ids = [f.id for f, _, _ in rows]
    att_map = await repository.list_attachments_for_faults(
        session, organization_id=tenant.organization_id, fault_ids=fault_ids
    )
    return FaultListResponse(
        items=[
            _fault_to_response(f, code, name, att_map.get(f.id, []), storage)
            for f, code, name in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


async def get_fault(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
    fault_id: uuid.UUID,
) -> FaultResponse:
    found = await repository.get_fault_with_equipment(
        session, organization_id=tenant.organization_id, fault_id=fault_id
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Fault report not found")
    fault, eq_code, eq_name = found
    att_map = await repository.list_attachments_for_faults(
        session, organization_id=tenant.organization_id, fault_ids=[fault.id]
    )
    return _fault_to_response(fault, eq_code, eq_name, att_map.get(fault.id, []), storage)


async def create_fault(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    payload: FaultCreateRequest,
    storage: StorageService,
    settings: Settings,
    clock: Clock,
    idempotency_key: str | None,
) -> tuple[FaultResponse, bool]:
    policies.require_write_faults(tenant.role)
    route_key = "POST /api/v1/faults"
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
        return FaultResponse.model_validate(replay.response_body), True

    # Ensure equipment exists in org (404 cross-tenant) and is not archived (422).
    equipment = await require_active_equipment(
        session,
        organization_id=tenant.organization_id,
        equipment_id=payload.equipment_id,
    )

    has_reading = payload.parameters.has_any_reading() if payload.parameters else False
    if payload.submit and not policies.has_minimum_fault_evidence(
        symptoms=payload.symptoms,
        has_any_reading=has_reading,
        attachment_count=0,
    ):
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=(
                "Submitting a fault requires at least one symptom description, "
                "operating reading, or image attachment (save as draft first to upload photos)"
            ),
        )

    now = clock.now_utc()
    observed = payload.observed_at or now
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=UTC)

    fault = FaultReport(
        organization_id=tenant.organization_id,
        equipment_id=equipment.id,
        reporter_id=tenant.user.id,
        symptoms=payload.symptoms,
        parameters=_normalize_parameters(payload.parameters),
        observed_at=observed.astimezone(UTC),
        prior_notes=payload.prior_notes,
        danger_flag=payload.danger_flag,
        status=FaultStatus.SUBMITTED.value if payload.submit else FaultStatus.DRAFT.value,
        created_at=now,
        updated_at=now,
    )
    session.add(fault)
    await session.flush()

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="fault",
        entity_id=fault.id,
        action="fault_submitted" if payload.submit else "fault_draft_created",
        previous_state=None,
        new_state=fault.status,
        metadata={"equipment_code": equipment.equipment_code, "danger_flag": fault.danger_flag},
        occurred_at=now,
    )
    if payload.submit and fault.danger_flag:
        await notify_critical_fault(
            session,
            organization_id=tenant.organization_id,
            actor_user_id=tenant.user.id,
            fault_id=fault.id,
            equipment_id=equipment.id,
            equipment_code=equipment.equipment_code,
            clock=clock,
        )

    response = _fault_to_response(fault, equipment.equipment_code, equipment.name, [], storage)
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


async def update_fault(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    fault_id: uuid.UUID,
    payload: FaultUpdateRequest,
    storage: StorageService,
    clock: Clock,
) -> FaultResponse:
    policies.require_write_faults(tenant.role)
    found = await repository.get_fault_with_equipment(
        session,
        organization_id=tenant.organization_id,
        fault_id=fault_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Fault report not found")

    fault, eq_code, eq_name = found
    policies.require_draft_for_edit(FaultStatus(fault.status))

    if "symptoms" in payload.model_fields_set:
        fault.symptoms = payload.symptoms
    if "parameters" in payload.model_fields_set:
        fault.parameters = _normalize_parameters(payload.parameters)
    if payload.observed_at is not None:
        obs = payload.observed_at
        fault.observed_at = (obs.replace(tzinfo=UTC) if obs.tzinfo is None else obs).astimezone(UTC)
    if "prior_notes" in payload.model_fields_set:
        fault.prior_notes = payload.prior_notes
    if payload.danger_flag is not None:
        fault.danger_flag = payload.danger_flag

    att_count = await repository.count_attachments(
        session, organization_id=tenant.organization_id, fault_id=fault.id
    )
    has_reading = bool(fault.parameters and any(v is not None for v in fault.parameters.values()))
    prev_status = fault.status
    action = "fault_draft_updated"

    if payload.submit:
        if not policies.has_minimum_fault_evidence(
            symptoms=fault.symptoms,
            has_any_reading=has_reading,
            attachment_count=att_count,
        ):
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message=(
                    "Submitting a fault requires at least one symptom, "
                    "photo attachment, or operating reading"
                ),
            )
        fault.status = FaultStatus.SUBMITTED.value
        action = "fault_submitted"

    now = clock.now_utc()
    fault.updated_at = now
    await session.flush()

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="fault",
        entity_id=fault.id,
        action=action,
        previous_state=prev_status,
        new_state=fault.status,
        metadata={"equipment_code": eq_code, "danger_flag": fault.danger_flag},
        occurred_at=now,
    )
    if payload.submit and fault.danger_flag:
        await notify_critical_fault(
            session,
            organization_id=tenant.organization_id,
            actor_user_id=tenant.user.id,
            fault_id=fault.id,
            equipment_id=fault.equipment_id,
            equipment_code=eq_code,
            clock=clock,
        )
    await session.flush()
    await session.refresh(fault)
    att_map = await repository.list_attachments_for_faults(
        session, organization_id=tenant.organization_id, fault_ids=[fault.id]
    )
    response = _fault_to_response(fault, eq_code, eq_name, att_map.get(fault.id, []), storage)
    await session.commit()
    return response


async def upload_attachment(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    fault_id: uuid.UUID,
    image: HardenedImage,
    storage: StorageService,
    clock: Clock,
) -> FaultAttachmentResponse:
    policies.require_write_faults(tenant.role)
    found = await repository.get_fault_with_equipment(
        session,
        organization_id=tenant.organization_id,
        fault_id=fault_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Fault report not found")

    fault, _, _ = found
    policies.require_draft_for_edit(FaultStatus(fault.status))

    existing_sha = await repository.get_attachment_by_sha(
        session,
        organization_id=tenant.organization_id,
        fault_id=fault.id,
        sha256=image.sha256,
    )
    if existing_sha is not None:
        return _att_to_response(existing_sha, storage)

    current_count = await repository.count_attachments(
        session, organization_id=tenant.organization_id, fault_id=fault.id
    )
    policies.require_attachment_slot(current_count)

    object_id = f"{fault.id}_{uuid.uuid4().hex[:10]}"
    stored = await storage.upload_bytes(
        organization_id=tenant.organization_id,
        folder="faults",
        object_id=object_id,
        data=image.data,
        file_ext=image.file_ext,
        resource_type="image",
    )

    now = clock.now_utc()
    att = FaultAttachment(
        organization_id=tenant.organization_id,
        fault_id=fault.id,
        public_id=f"{stored.public_id}.{image.file_ext}",
        sha256=image.sha256,
        byte_size=image.byte_size,
        mime_type=image.mime_type,
        width=image.width,
        height=image.height,
        quality_result=None,
        uploader_id=tenant.user.id,
        created_at=now,
    )
    session.add(att)
    try:
        await session.flush()
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="fault",
            entity_id=fault.id,
            action="fault_attachment_added",
            previous_state=None,
            new_state=None,
            metadata={"attachment_id": str(att.id), "byte_size": image.byte_size},
            occurred_at=now,
        )
        response = _att_to_response(att, storage)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        await storage.delete_asset(stored.public_id, resource_type="image")
        raise AppError(
            code=ErrorCode.DUPLICATE_ID,
            message="This image is already attached to the fault report",
        ) from exc
    except Exception:
        await session.rollback()
        await storage.delete_asset(stored.public_id, resource_type="image")
        raise

    return response


async def delete_attachment(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    fault_id: uuid.UUID,
    attachment_id: uuid.UUID,
    storage: StorageService,
    clock: Clock,
) -> None:
    """Delete an attachment while fault is draft ONLY (ADR-006)."""
    policies.require_write_faults(tenant.role)
    found = await repository.get_fault_with_equipment(
        session,
        organization_id=tenant.organization_id,
        fault_id=fault_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Fault report not found")

    fault, _, _ = found
    policies.require_draft_for_edit(FaultStatus(fault.status))

    att = await repository.get_attachment_by_id(
        session,
        organization_id=tenant.organization_id,
        fault_id=fault.id,
        attachment_id=attachment_id,
    )
    if att is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Attachment not found")

    public_id = att.public_id
    await session.delete(att)
    await session.flush()
    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="fault",
        entity_id=fault.id,
        action="fault_attachment_removed",
        previous_state=None,
        new_state=None,
        metadata={"attachment_id": str(attachment_id)},
        occurred_at=clock.now_utc(),
    )
    await session.commit()

    base_id = public_id.rsplit(".", 1)[0] if "." in public_id else public_id
    await storage.delete_asset(base_id, resource_type="image")
