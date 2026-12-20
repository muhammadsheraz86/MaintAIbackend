"""Service logic for atomic pre-tenant workspace provisioning."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.idempotency import hash_request_payload
from app.models.core import MemberRole
from app.modules.workspace.schemas import WorkspaceProvisionRequest, WorkspaceProvisionResponse


async def provision_workspace(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    payload: WorkspaceProvisionRequest,
    idempotency_key: str | None,
) -> WorkspaceProvisionResponse:
    """Provision organization + first ADMIN atomically via SECURITY DEFINER function."""
    request_hash = hash_request_payload(payload.model_dump())
    try:
        result = await session.execute(
            text(
                """
                SELECT fn_provision_workspace(
                    :p_user_id,
                    :p_name,
                    :p_industry,
                    :p_timezone,
                    :p_idempotency_key,
                    :p_request_hash
                )
                """
            ),
            {
                "p_user_id": user_id,
                "p_name": payload.name,
                "p_industry": payload.industry,
                "p_timezone": payload.timezone,
                "p_idempotency_key": idempotency_key,
                "p_request_hash": request_hash,
            },
        )
        raw: Any = result.scalar_one()
        await session.commit()
    except DBAPIError as exc:
        await session.rollback()
        message = str(exc.orig) if exc.orig is not None else str(exc)
        if "IDEMPOTENCY_CONFLICT" in message:
            raise AppError(
                code=ErrorCode.CONFLICT,
                message="Idempotency-Key was already used with a different request payload",
            ) from exc
        raise

    data: dict[str, Any] = json.loads(raw) if isinstance(raw, str) else dict(raw)
    created_at_raw = data["created_at"]
    created_at = (
        datetime.fromisoformat(created_at_raw)
        if isinstance(created_at_raw, str)
        else created_at_raw
    )
    return WorkspaceProvisionResponse(
        organization_id=uuid.UUID(str(data["organization_id"])),
        member_id=uuid.UUID(str(data["member_id"])),
        name=str(data["name"]),
        industry=str(data["industry"]),
        timezone=str(data["timezone"]),
        role=MemberRole(str(data["role"])),
        is_demo=bool(data["is_demo"]),
        created_at=created_at,
        replayed=bool(data.get("replayed", False)),
    )
