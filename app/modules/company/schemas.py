"""Pydantic schemas for Company Settings."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.clock import validate_iana_timezone
from app.models.domain import Department


class CompanyResponse(BaseModel):
    id: uuid.UUID
    name: str
    industry: str
    timezone: str
    is_demo: bool
    logo_url: str | None
    departments: list[Department]
    created_at: datetime
    updated_at: datetime


class UpdateCompanyRequest(BaseModel):
    """Editable company fields (ADMIN only)."""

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

    name: str | None = Field(default=None, min_length=2, max_length=120)
    industry: str | None = Field(default=None, min_length=2, max_length=100)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("name", "industry")
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Must be at least 2 non-whitespace characters")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_iana_timezone(value)
