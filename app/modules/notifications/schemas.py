"""Pydantic schemas for top-bar bell-popover notifications."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.models.domain import (
    NotificationCategory,
    NotificationEntityType,
    NotificationSeverity,
)

NotificationFilterCategory = Literal[
    "all", "unread", "critical", "maintenance", "work_orders", "approvals"
]


class NotificationItem(BaseModel):
    id: uuid.UUID
    category: NotificationCategory
    severity: NotificationSeverity
    title: str
    body: str
    entity_type: NotificationEntityType
    entity_id: uuid.UUID
    equipment_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime


class NotificationPopoverResponse(BaseModel):
    """Payload powering the top-bar bell dropdown (NO standalone page)."""

    unread_count: int
    critical_count: int
    pending_approvals_count: int
    items: list[NotificationItem]


class UnreadCountResponse(BaseModel):
    unread_count: int
    critical_count: int
    pending_approvals_count: int


class MarkAllReadResponse(BaseModel):
    updated_count: int
