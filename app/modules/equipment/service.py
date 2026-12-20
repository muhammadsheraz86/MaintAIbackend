"""Service logic for Equipment Register CRUD, archive guards, and photo uploads."""

from __future__ import annotations

import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.idempotency import (
    check_idempotency,
    hash_request_payload,
    save_idempotency,
)
from app.core.tenancy import TenantContext
from app.models.domain import Department, Equipment, EquipmentCategory, OperatingStatus
from app.modules.equipment import policies, repository
from app.modules.equipment.schemas import (
    EquipmentCreateRequest,
    EquipmentListResponse,
    EquipmentResponse,
    EquipmentUpdateRequest,
)
from app.modules.members.repository import append_activity_log
from app.platform.image_ops import HardenedImage
from app.platform.storage import StorageService, infer_image_ext_from_public_id


def _to_response(asset: Equipment, storage: StorageService) -> EquipmentResponse:
    photo_url = (
        storage.get_signed_url(
            asset.photo_public_id,
            resource_type="image",
            file_ext=infer_image_ext_from_public_id(asset.photo_public_id),
        )
        if asset.photo_public_id
        else None
    )
    return EquipmentResponse(
        id=asset.id,
        organization_id=asset.organization_id,
        equipment_code=asset.equipment_code,
        name=asset.name,
        category=EquipmentCategory(asset.category),
        department=Department(asset.department),
        operating_status=OperatingStatus(asset.operating_status),
        installation_date=asset.installation_date,
        photo_url=photo_url,
        archived_at=asset.archived_at,
        created_by=asset.created_by,
        created_at=asset.created_at,
        updated_at=asset.updated_at,
    )


async def list_equipment(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
    include_archived: bool,
    archived_only: bool,
    category: EquipmentCategory | None,
    department: Department | None,
    operating_status: OperatingStatus | None,
    q: str | None,
    limit: int,
    offset: int,
) -> EquipmentListResponse:
    rows, total = await repository.list_equipment(
        session,
        organization_id=tenant.organization_id,
        include_archived=include_archived,
        archived_only=archived_only,
        category=category,
        department=department,
        operating_status=operating_status,
        q=q,
        limit=limit,
        offset=offset,
    )
    summary = await repository.get_equipment_summary_counts(
        session, organization_id=tenant.organization_id
    )
    return EquipmentListResponse(
        items=[_to_response(r, storage) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
        summary_counts=summary,
    )


async def get_equipment(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
    equipment_id: uuid.UUID,
) -> EquipmentResponse:
    asset = await repository.get_equipment_by_id(
        session, organization_id=tenant.organization_id, equipment_id=equipment_id
    )
    if asset is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Equipment not found")
    return _to_response(asset, storage)


async def create_equipment(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    payload: EquipmentCreateRequest,
    storage: StorageService,
    settings: Settings,
    clock: Clock,
    idempotency_key: str | None,
) -> tuple[EquipmentResponse, bool]:
    policies.require_write_equipment(tenant.role)
    route_key = "POST /api/v1/equipment"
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
        return EquipmentResponse.model_validate(replay.response_body), True

    dup = await repository.find_by_code_ci(
        session,
        organization_id=tenant.organization_id,
        equipment_code=payload.equipment_code,
    )
    if dup is not None:
        raise AppError(
            code=ErrorCode.DUPLICATE_ID,
            message=f"Equipment code '{payload.equipment_code}' already exists in this workspace",
        )

    now = clock.now_utc()
    asset = Equipment(
        organization_id=tenant.organization_id,
        equipment_code=payload.equipment_code,
        name=payload.name,
        category=payload.category.value,
        department=payload.department.value,
        operating_status=payload.operating_status.value,
        installation_date=payload.installation_date,
        created_by=tenant.user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(asset)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(
            code=ErrorCode.DUPLICATE_ID,
            message=f"Equipment code '{payload.equipment_code}' already exists in this workspace",
        ) from exc

    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="equipment",
        entity_id=asset.id,
        action="equipment_created",
        previous_state=None,
        new_state=asset.operating_status,
        metadata={"equipment_code": asset.equipment_code, "department": asset.department},
        occurred_at=now,
    )
    response = _to_response(asset, storage)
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


async def update_equipment(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    equipment_id: uuid.UUID,
    payload: EquipmentUpdateRequest,
    storage: StorageService,
    clock: Clock,
) -> EquipmentResponse:
    policies.require_write_equipment(tenant.role)
    asset = await repository.get_equipment_by_id(
        session,
        organization_id=tenant.organization_id,
        equipment_id=equipment_id,
        for_update=True,
    )
    if asset is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Equipment not found")

    if payload.equipment_code is not None and payload.equipment_code != asset.equipment_code:
        dup = await repository.find_by_code_ci(
            session,
            organization_id=tenant.organization_id,
            equipment_code=payload.equipment_code,
            exclude_id=asset.id,
        )
        if dup is not None:
            raise AppError(
                code=ErrorCode.DUPLICATE_ID,
                message=f"Equipment code '{payload.equipment_code}' already exists",
            )

    prev_status = asset.operating_status
    changed: list[str] = []

    if payload.equipment_code is not None and payload.equipment_code != asset.equipment_code:
        asset.equipment_code = payload.equipment_code
        changed.append("equipment_code")
    if payload.name is not None and payload.name != asset.name:
        asset.name = payload.name
        changed.append("name")
    if payload.category is not None and payload.category.value != asset.category:
        asset.category = payload.category.value
        changed.append("category")
    if payload.department is not None and payload.department.value != asset.department:
        asset.department = payload.department.value
        changed.append("department")
    if (
        payload.operating_status is not None
        and payload.operating_status.value != asset.operating_status
    ):
        asset.operating_status = payload.operating_status.value
        changed.append("operating_status")
    if (
        "installation_date" in payload.model_fields_set
        and payload.installation_date != asset.installation_date
    ):
        asset.installation_date = payload.installation_date
        changed.append("installation_date")

    if changed:
        now = clock.now_utc()
        asset.updated_at = now
        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            raise AppError(
                code=ErrorCode.DUPLICATE_ID,
                message="Equipment code already exists in this workspace",
            ) from exc

        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="equipment",
            entity_id=asset.id,
            action="equipment_updated",
            previous_state=prev_status,
            new_state=asset.operating_status,
            metadata={"equipment_code": asset.equipment_code, "fields": changed},
            occurred_at=now,
        )
        await session.refresh(asset)
        response = _to_response(asset, storage)
        await session.commit()
        return response

    return _to_response(asset, storage)


async def archive_equipment(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    equipment_id: uuid.UUID,
    storage: StorageService,
    clock: Clock,
) -> EquipmentResponse:
    policies.require_archive_equipment(tenant.role)
    asset = await repository.get_equipment_by_id(
        session,
        organization_id=tenant.organization_id,
        equipment_id=equipment_id,
        for_update=True,
    )
    if asset is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Equipment not found")
    if asset.archived_at is not None:
        raise AppError(code=ErrorCode.CONFLICT, message="Equipment is already archived")

    pm_ids, wo_ids = await repository.get_archive_blocking_ids(
        session,
        organization_id=tenant.organization_id,
        equipment_id=asset.id,
    )
    policies.check_archive_dependencies(
        incomplete_pm_ids=pm_ids,
        non_terminal_wo_ids=wo_ids,
    )

    now = clock.now_utc()
    asset.archived_at = now
    asset.updated_at = now
    await session.flush()
    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="equipment",
        entity_id=asset.id,
        action="equipment_archived",
        previous_state="active",
        new_state="archived",
        metadata={"equipment_code": asset.equipment_code},
        occurred_at=now,
    )
    await session.refresh(asset)
    response = _to_response(asset, storage)
    await session.commit()
    return response


async def upload_equipment_photo(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    equipment_id: uuid.UUID,
    image: HardenedImage,
    storage: StorageService,
    clock: Clock,
) -> EquipmentResponse:
    policies.require_write_equipment(tenant.role)
    asset = await repository.get_equipment_by_id(
        session,
        organization_id=tenant.organization_id,
        equipment_id=equipment_id,
        for_update=True,
    )
    if asset is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Equipment not found")

    old_public_id = asset.photo_public_id
    object_id = f"{asset.id}_{uuid.uuid4().hex[:8]}"
    stored = await storage.upload_bytes(
        organization_id=tenant.organization_id,
        folder="equipment",
        object_id=object_id,
        data=image.data,
        file_ext=image.file_ext,
        resource_type="image",
    )
    now = clock.now_utc()
    try:
        asset.photo_public_id = f"{stored.public_id}.{image.file_ext}"
        asset.updated_at = now
        await session.flush()
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="equipment",
            entity_id=asset.id,
            action="equipment_photo_updated",
            previous_state=None,
            new_state=None,
            metadata={"equipment_code": asset.equipment_code, "byte_size": image.byte_size},
            occurred_at=now,
        )
        await session.refresh(asset)
        response = _to_response(asset, storage)
        new_public_id = asset.photo_public_id
        await session.commit()
    except Exception:
        await session.rollback()
        await storage.delete_asset(stored.public_id, resource_type="image")
        raise

    if old_public_id and old_public_id != new_public_id:
        base_old = old_public_id.rsplit(".", 1)[0] if "." in old_public_id else old_public_id
        await storage.delete_asset(base_old, resource_type="image")

    return response
