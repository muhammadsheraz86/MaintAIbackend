"""Pydantic schemas for workspace provisioning."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.clock import validate_iana_timezone
from app.models.core import MemberRole


class WorkspaceProvisionRequest(BaseModel):
    """Request body to provision a new organization workspace + first ADMIN."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Atlas Process Industries",
                "industry": "Petrochemical Manufacturing",
                "timezone": "Asia/Karachi",
            }
        },
    )

    name: str = Field(min_length=2, max_length=120)
    industry: str = Field(min_length=2, max_length=100)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)

    @field_validator("name", "industry")
    @classmethod
    def _strip_nonblank(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Must be at least 2 non-whitespace characters")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        return validate_iana_timezone(value)


class WorkspaceProvisionResponse(BaseModel):
    """Provisioned workspace details (or replayed response)."""

    organization_id: uuid.UUID
    member_id: uuid.UUID
    name: str
    industry: str
    timezone: str
    role: MemberRole
    is_demo: bool
    created_at: datetime
    replayed: bool = False
