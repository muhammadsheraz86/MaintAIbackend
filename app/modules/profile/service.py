"""Service logic for viewing and updating the authenticated user's own profile."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.errors import AppError, ErrorCode
from app.core.tenancy import TenantContext, resolve_user_memberships
from app.models.core import MemberStatus, ThemePreference, User
from app.modules.members.repository import append_activity_log
from app.modules.profile.schemas import (
    ProfileMembershipItem,
    ProfileResponse,
    UpdateProfileRequest,
)
from app.platform.image_ops import HardenedImage
from app.platform.storage import StorageService, infer_image_ext_from_public_id


def _build_profile_response(
    *,
    user: User,
    tenant: TenantContext,
    memberships: list[ProfileMembershipItem],
    storage: StorageService,
) -> ProfileResponse:
    avatar_url = (
        storage.get_signed_url(
            user.avatar_public_id,
            resource_type="image",
            file_ext=infer_image_ext_from_public_id(user.avatar_public_id),
        )
        if user.avatar_public_id
        else None
    )
    return ProfileResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        designation=user.designation,
        theme=ThemePreference(user.theme),
        avatar_url=avatar_url,
        active_organization_id=tenant.organization_id,
        active_organization_name=tenant.membership.organization_name,
        active_organization_timezone=tenant.timezone,
        active_role=tenant.role,
        membership_status=tenant.membership.status,
        memberships=memberships,
        updated_at=user.updated_at,
    )


async def _load_user_and_memberships(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
) -> tuple[User, list[ProfileMembershipItem]]:
    user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="User profile not found")
    raw_memberships = await resolve_user_memberships(session, user_id)
    items = [
        ProfileMembershipItem(
            organization_id=m.organization_id,
            organization_name=m.organization_name,
            organization_industry=m.organization_industry,
            organization_timezone=m.organization_timezone,
            is_demo=m.organization_is_demo,
            role=m.role,
            status=m.status,
        )
        for m in raw_memberships
        if m.status == MemberStatus.ACTIVE
    ]
    return user, items


async def get_profile(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
) -> ProfileResponse:
    user, memberships = await _load_user_and_memberships(session, user_id=tenant.user.id)
    return _build_profile_response(
        user=user, tenant=tenant, memberships=memberships, storage=storage
    )


async def update_profile(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    payload: UpdateProfileRequest,
    storage: StorageService,
    clock: Clock,
) -> ProfileResponse:
    user, memberships = await _load_user_and_memberships(session, user_id=tenant.user.id)
    changed_fields: list[str] = []

    if payload.full_name is not None and payload.full_name != user.full_name:
        user.full_name = payload.full_name
        changed_fields.append("full_name")
    if "designation" in payload.model_fields_set and payload.designation != user.designation:
        user.designation = payload.designation
        changed_fields.append("designation")
    if payload.theme is not None and payload.theme.value != user.theme:
        user.theme = payload.theme.value
        changed_fields.append("theme")

    if changed_fields:
        now = clock.now_utc()
        user.updated_at = now
        await session.flush()
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="profile",
            entity_id=user.id,
            action="profile_updated",
            previous_state=None,
            new_state=None,
            metadata={"fields": changed_fields},
            occurred_at=now,
        )
        await session.refresh(user)
        response = _build_profile_response(
            user=user, tenant=tenant, memberships=memberships, storage=storage
        )
        await session.commit()
        return response

    return _build_profile_response(
        user=user, tenant=tenant, memberships=memberships, storage=storage
    )


async def upload_avatar(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    image: HardenedImage,
    storage: StorageService,
    clock: Clock,
) -> ProfileResponse:
    user, memberships = await _load_user_and_memberships(session, user_id=tenant.user.id)
    old_public_id = user.avatar_public_id
    object_id = f"{user.id}_{uuid.uuid4().hex[:8]}"
    stored = await storage.upload_bytes(
        organization_id=tenant.organization_id,
        folder="avatars",
        object_id=object_id,
        data=image.data,
        file_ext=image.file_ext,
        resource_type="image",
    )
    now = clock.now_utc()
    try:
        user.avatar_public_id = f"{stored.public_id}.{image.file_ext}"
        user.updated_at = now
        await session.flush()
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="profile",
            entity_id=user.id,
            action="avatar_updated",
            previous_state=None,
            new_state=None,
            metadata={"byte_size": image.byte_size, "mime_type": image.mime_type},
            occurred_at=now,
        )
        await session.refresh(user)
        response = _build_profile_response(
            user=user, tenant=tenant, memberships=memberships, storage=storage
        )
        new_public_id = user.avatar_public_id
        await session.commit()
    except Exception:
        await session.rollback()
        await storage.delete_asset(stored.public_id, resource_type="image")
        raise

    if old_public_id and old_public_id != new_public_id:
        base_old = old_public_id.rsplit(".", 1)[0] if "." in old_public_id else old_public_id
        await storage.delete_asset(base_old, resource_type="image")

    return response
