"""Pydantic schemas for organization members, invitations, and access audit logs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models.core import InviteStatus, MemberRole, MemberStatus


class MemberSummary(BaseModel):
    """Organization member row joined with basic user identity."""

    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    designation: str | None
    role: MemberRole
    status: MemberStatus
    invited_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class MemberListResponse(BaseModel):
    """Paginated list of organization members."""

    items: list[MemberSummary]
    total: int
    limit: int
    offset: int


class InviteMemberRequest(BaseModel):
    """Admin request to invite a user with an explicit approved role."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "full_name": "Sara Khan",
                "email": "sara.khan@atlasprocess.example",
                "role": "ENGINEER",
            }
        },
    )

    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    role: MemberRole

    @field_validator("full_name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Full name must be at least 2 non-whitespace characters")
        return cleaned

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class InviteMemberResponse(BaseModel):
    """Created organization invitation metadata (never exposes token hash)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    full_name: str
    email: str
    role: MemberRole
    status: InviteStatus
    clerk_invitation_id: str | None
    expires_at: datetime
    created_at: datetime


class ChangeMemberRoleRequest(BaseModel):
    """Admin request to change an existing member's role."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"role": "MANAGER"}},
    )

    role: MemberRole


class ActivityLogItem(BaseModel):
    """Safe, non-secret audit log record."""

    id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_name: str | None
    entity_type: str
    entity_id: uuid.UUID
    action: str
    previous_state: str | None
    new_state: str | None
    metadata: dict[str, Any]
    occurred_at: datetime


class ActivityLogListResponse(BaseModel):
    """Paginated list of access audit events."""

    items: list[ActivityLogItem]
    total: int
    limit: int
    offset: int
