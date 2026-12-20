"""FastAPI auth & multi-tenant RLS context dependencies."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass

from fastapi import Depends, Header, Request
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import ClerkIdentityClient, TokenVerifier, VerifiedToken
from app.core.clock import Clock
from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import bind_log_context
from app.core.rate_limit import RateLimiter
from app.models.core import MemberRole, MemberStatus, User
from app.platform.storage import StorageService


@dataclass(frozen=True, slots=True)
class MembershipInfo:
    """Active/revoked membership metadata returned by fn_resolve_user_memberships."""

    member_id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str
    organization_industry: str
    organization_timezone: str
    organization_is_demo: bool
    organization_logo_public_id: str | None
    role: MemberRole
    status: MemberStatus


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Authenticated local user resolved from Clerk JWT + lazy provisioning."""

    id: uuid.UUID
    clerk_user_id: str
    email: str
    full_name: str
    designation: str | None
    avatar_public_id: str | None
    theme: str


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Server-verified active tenant context with RLS already bound on session."""

    user: AuthenticatedUser
    membership: MembershipInfo
    organization_id: uuid.UUID
    role: MemberRole
    timezone: str


def get_app_settings(request: Request) -> Settings:
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    return settings


def get_token_verifier(request: Request) -> TokenVerifier:
    verifier: TokenVerifier = request.app.state.token_verifier
    return verifier


def get_clerk_client(request: Request) -> ClerkIdentityClient:
    client: ClerkIdentityClient = request.app.state.clerk_client
    return client


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


def get_clock(request: Request) -> Clock:
    clock: Clock = request.app.state.clock
    return clock


def get_storage_service(request: Request) -> StorageService:
    storage: StorageService = request.app.state.storage_service
    return storage


async def get_db_session(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """Yield an async SQLAlchemy session tied to the request lifecycle."""
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise AppError(code=ErrorCode.AUTH_REQUIRED, message="Missing Authorization header")
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AppError(code=ErrorCode.AUTH_REQUIRED, message="Invalid Authorization header format")
    return parts[1].strip()


async def resolve_user_memberships(
    session: AsyncSession, user_id: uuid.UUID
) -> list[MembershipInfo]:
    """Call SECURITY DEFINER fn_resolve_user_memberships to resolve orgs pre-tenant."""
    result = await session.execute(
        text("SELECT * FROM fn_resolve_user_memberships(:p_user_id)"),
        {"p_user_id": user_id},
    )
    rows = result.mappings().all()
    memberships: list[MembershipInfo] = []
    for row in rows:
        memberships.append(
            MembershipInfo(
                member_id=row["member_id"],
                organization_id=row["organization_id"],
                organization_name=row["organization_name"],
                organization_industry=row["organization_industry"],
                organization_timezone=row["organization_timezone"],
                organization_is_demo=bool(row["organization_is_demo"]),
                organization_logo_public_id=row["organization_logo_public_id"],
                role=MemberRole(row["role"]),
                status=MemberStatus(row["status"]),
            )
        )
    return memberships


async def get_verified_token(
    authorization: str | None = Header(default=None, alias="Authorization"),
    verifier: TokenVerifier = Depends(get_token_verifier),
) -> VerifiedToken:
    """Validate Bearer header and verify JWT locally before acquiring a DB session."""
    raw_token = _extract_bearer_token(authorization)
    return await verifier.verify(raw_token)


async def get_current_user(
    verified: VerifiedToken = Depends(get_verified_token),
    session: AsyncSession = Depends(get_db_session),
    clerk_client: ClerkIdentityClient = Depends(get_clerk_client),
) -> AuthenticatedUser:
    """Lazily provision local user and claim pending invites after JWT verification."""

    stmt = select(User).where(User.clerk_user_id == verified.clerk_user_id)
    user = (await session.execute(stmt)).scalar_one_or_none()

    if user is None:
        # First-time login: call Clerk Backend API to fetch verified primary email.
        clerk_profile = await clerk_client.get_user_profile(verified.clerk_user_id)
        if not clerk_profile.email or not clerk_profile.email_verified:
            raise AppError(
                code=ErrorCode.ACCESS_DENIED,
                message="A verified email address is required to access MaintAI",
            )
        user = User(
            clerk_user_id=clerk_profile.clerk_user_id,
            email=clerk_profile.email.strip().lower(),
            full_name=clerk_profile.full_name.strip() or "User",
        )
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            # Handle concurrent first-login requests for the same Clerk user cleanly.
            await session.rollback()
            existing_user = (await session.execute(stmt)).scalar_one_or_none()
            if existing_user is None:
                raise
            user = existing_user

        # Atomically claim any matching unexpired pending invites for this verified email.
        await session.execute(
            text("SELECT fn_claim_pending_invites(:p_user_id, :p_verified_email)"),
            {"p_user_id": user.id, "p_verified_email": user.email},
        )
        await session.commit()
        await session.refresh(user)
    else:
        # Also claim newly sent invites matching existing user's verified email? Only safe if email
        # was verified at provisioning time (stored locally normalized). Run lightweight check.
        await session.execute(
            text("SELECT fn_claim_pending_invites(:p_user_id, :p_verified_email)"),
            {"p_user_id": user.id, "p_verified_email": user.email},
        )
        await session.commit()

    bind_log_context(user_id=str(user.id))
    return AuthenticatedUser(
        id=user.id,
        clerk_user_id=user.clerk_user_id,
        email=user.email,
        full_name=user.full_name,
        designation=user.designation,
        avatar_public_id=user.avatar_public_id,
        theme=user.theme,
    )


async def bind_tenant_rls(session: AsyncSession, organization_id: uuid.UUID) -> None:
    """Bind PostgreSQL transaction-local app.org_id for FORCE ROW LEVEL SECURITY."""
    await session.execute(
        text("SELECT set_config('app.org_id', :org_id, true)"),
        {"org_id": str(organization_id)},
    )


async def get_tenant_context(
    x_organization_id: str | None = Header(default=None, alias="X-Organization-Id"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> TenantContext:
    """Resolve active workspace membership on every request and bind Postgres RLS app.org_id."""
    memberships = await resolve_user_memberships(session, current_user.id)
    active = [m for m in memberships if m.status == MemberStatus.ACTIVE]

    chosen: MembershipInfo | None = None
    if x_organization_id is not None and x_organization_id.strip():
        try:
            requested_org_id = uuid.UUID(x_organization_id.strip())
        except ValueError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="X-Organization-Id header must be a valid UUID",
                status_code=400,
            ) from exc

        for m in active:
            if m.organization_id == requested_org_id:
                chosen = m
                break
        if chosen is None:
            raise AppError(
                code=ErrorCode.ACCESS_DENIED,
                message="You do not have active access to this organization",
            )
    else:
        if len(active) == 1:
            chosen = active[0]
        elif len(active) == 0:
            raise AppError(
                code=ErrorCode.ACCESS_DENIED,
                message="No active organization membership found",
            )
        else:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message=(
                    "X-Organization-Id header is required when belonging to multiple organizations"
                ),
                status_code=400,
            )

    await bind_tenant_rls(session, chosen.organization_id)
    bind_log_context(org_id=str(chosen.organization_id))
    return TenantContext(
        user=current_user,
        membership=chosen,
        organization_id=chosen.organization_id,
        role=chosen.role,
        timezone=chosen.organization_timezone,
    )
