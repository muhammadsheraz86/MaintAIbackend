"""Service logic for company settings and logo management."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.errors import AppError, ErrorCode
from app.core.tenancy import TenantContext
from app.models.core import Organization
from app.models.domain import Department
from app.modules.company.schemas import CompanyResponse, UpdateCompanyRequest
from app.modules.members.policies import require_admin
from app.modules.members.repository import append_activity_log
from app.platform.image_ops import HardenedImage
from app.platform.storage import StorageService, infer_image_ext_from_public_id

_FIXED_DEPARTMENTS = list(Department)


def _to_response(org: Organization, storage: StorageService) -> CompanyResponse:
    logo_url = (
        storage.get_signed_url(
            org.logo_public_id,
            resource_type="image",
            file_ext=infer_image_ext_from_public_id(org.logo_public_id),
        )
        if org.logo_public_id
        else None
    )
    return CompanyResponse(
        id=org.id,
        name=org.name,
        industry=org.industry,
        timezone=org.timezone,
        is_demo=org.is_demo,
        logo_url=logo_url,
        departments=_FIXED_DEPARTMENTS,
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


async def _load_org(
    session: AsyncSession, *, organization_id: uuid.UUID, for_update: bool = False
) -> Organization:
    stmt = select(Organization).where(Organization.id == organization_id)
    if for_update:
        stmt = stmt.with_for_update()
    org = (await session.execute(stmt)).scalar_one_or_none()
    if org is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Organization not found")
    return org


async def get_company(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
) -> CompanyResponse:
    org = await _load_org(session, organization_id=tenant.organization_id)
    return _to_response(org, storage)


async def update_company(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    payload: UpdateCompanyRequest,
    storage: StorageService,
    clock: Clock,
) -> CompanyResponse:
    require_admin(tenant.role)
    org = await _load_org(session, organization_id=tenant.organization_id, for_update=True)
    changed: list[str] = []

    if payload.name is not None and payload.name != org.name:
        org.name = payload.name
        changed.append("name")
    if payload.industry is not None and payload.industry != org.industry:
        org.industry = payload.industry
        changed.append("industry")
    if payload.timezone is not None and payload.timezone != org.timezone:
        org.timezone = payload.timezone
        changed.append("timezone")

    if changed:
        now = clock.now_utc()
        org.updated_at = now
        await session.flush()
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="organization",
            entity_id=org.id,
            action="company_updated",
            previous_state=None,
            new_state=None,
            metadata={"fields": changed, "timezone": org.timezone},
            occurred_at=now,
        )
        await session.refresh(org)
        response = _to_response(org, storage)
        await session.commit()
        return response

    return _to_response(org, storage)


async def upload_logo(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    image: HardenedImage,
    storage: StorageService,
    clock: Clock,
) -> CompanyResponse:
    require_admin(tenant.role)
    org = await _load_org(session, organization_id=tenant.organization_id, for_update=True)
    old_public_id = org.logo_public_id
    object_id = f"logo_{uuid.uuid4().hex[:8]}"
    stored = await storage.upload_bytes(
        organization_id=tenant.organization_id,
        folder="logos",
        object_id=object_id,
        data=image.data,
        file_ext=image.file_ext,
        resource_type="image",
    )
    now = clock.now_utc()
    try:
        org.logo_public_id = f"{stored.public_id}.{image.file_ext}"
        org.updated_at = now
        await session.flush()
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="organization",
            entity_id=org.id,
            action="company_logo_updated",
            previous_state=None,
            new_state=None,
            metadata={"byte_size": image.byte_size, "mime_type": image.mime_type},
            occurred_at=now,
        )
        await session.refresh(org)
        response = _to_response(org, storage)
        new_public_id = org.logo_public_id
        await session.commit()
    except Exception:
        await session.rollback()
        await storage.delete_asset(stored.public_id, resource_type="image")
        raise

    if old_public_id and old_public_id != new_public_id:
        base_old = old_public_id.rsplit(".", 1)[0] if "." in old_public_id else old_public_id
        await storage.delete_asset(base_old, resource_type="image")

    return response
