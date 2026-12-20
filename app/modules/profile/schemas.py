"""Pydantic schemas for the User Profile module."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.core import MemberRole, MemberStatus, ThemePreference


class ProfileMembershipItem(BaseModel):
    organization_id: uuid.UUID
    organization_name: str
    organization_industry: str
    organization_timezone: str
    is_demo: bool
    role: MemberRole
    status: MemberStatus


class ProfileResponse(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str
    designation: str | None
    theme: ThemePreference
    avatar_url: str | None
    active_organization_id: uuid.UUID
    active_organization_name: str
    active_organization_timezone: str
    active_role: MemberRole
    membership_status: MemberStatus
    memberships: list[ProfileMembershipItem]
    updated_at: datetime


class UpdateProfileRequest(BaseModel):
    """Editable personal fields ONLY. Extra fields (role, email, org) are rejected."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "full_name": "Saad Usman",
                "designation": "Senior Reliability Engineer",
                "theme": "dark",
            }
        },
    )

    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    designation: str | None = Field(default=None, max_length=120)
    theme: ThemePreference | None = None

    @field_validator("full_name")
    @classmethod
    def _clean_full_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Full name must be at least 2 non-whitespace characters")
        return cleaned

    @field_validator("designation")
    @classmethod
    def _clean_designation(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None
