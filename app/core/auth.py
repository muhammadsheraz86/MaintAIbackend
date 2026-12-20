"""Clerk local JWKS token verification and minimal Backend API client."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

import httpx
import jwt
from jwt import PyJWK

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class VerifiedToken:
    """Claims extracted from a verified Bearer JWT."""

    clerk_user_id: str
    issuer: str
    authorized_party: str | None
    email_claim: str | None = None
    claims: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ClerkUserProfile:
    """Verified user details fetched from Clerk Backend API on first login."""

    clerk_user_id: str
    email: str
    email_verified: bool
    full_name: str


@dataclass(frozen=True, slots=True)
class ClerkInvitationResult:
    """Result from creating a Clerk invitation."""

    invitation_id: str
    status: str


class TokenVerifier(Protocol):
    """Protocol for verifying Bearer JWTs."""

    async def verify(self, token: str) -> VerifiedToken: ...


class ClerkIdentityClient(Protocol):
    """Protocol for minimal Clerk Backend API interactions."""

    async def get_user_profile(self, clerk_user_id: str) -> ClerkUserProfile: ...

    async def create_invitation(
        self,
        *,
        email: str,
        redirect_url: str,
        public_metadata: dict[str, Any],
    ) -> ClerkInvitationResult: ...


class ClerkJWKSVerifier:
    """Verifies Clerk RS256 Bearer JWTs locally using a TTL-cached JWKS keyset."""

    def __init__(
        self,
        *,
        jwks_url: str,
        issuer: str,
        authorized_parties: list[str],
        ttl_seconds: int = 3600,
        http_timeout: float = 10.0,
    ) -> None:
        self._jwks_url = jwks_url
        self._issuer = issuer.rstrip("/") if issuer else ""
        self._authorized_parties = set(authorized_parties)
        self._ttl_seconds = ttl_seconds
        self._http_timeout = http_timeout
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: float = 0.0
        self._lock = asyncio.Lock()

    async def _refresh_jwks(self, *, expected_kid: str | None = None) -> None:
        if not self._jwks_url:
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Authentication verifier is not configured",
            )
        async with self._lock:
            # Double-check after acquiring lock to avoid thundering-herd JWKS fetches.
            not_expired = (time.monotonic() - self._fetched_at) < self._ttl_seconds
            if not_expired and (expected_kid is None or expected_kid in self._keys):
                return
            try:
                async with httpx.AsyncClient(timeout=self._http_timeout) as client:
                    response = await client.get(self._jwks_url)
                    response.raise_for_status()
                    data = response.json()
            except Exception as exc:
                logger.warning("jwks_fetch_failed", error=type(exc).__name__)
                raise AppError(
                    code=ErrorCode.AUTH_REQUIRED,
                    message="Unable to verify authentication credentials",
                ) from exc

            new_keys: dict[str, PyJWK] = {}
            for raw_key in data.get("keys", []):
                kid = raw_key.get("kid")
                if isinstance(kid, str) and kid:
                    new_keys[kid] = PyJWK.from_dict(raw_key)
            if not new_keys:
                raise AppError(
                    code=ErrorCode.AUTH_REQUIRED,
                    message="Authentication keyset is empty",
                )
            self._keys = new_keys
            self._fetched_at = time.monotonic()

    async def _get_key_for_kid(self, kid: str) -> PyJWK:
        expired = (time.monotonic() - self._fetched_at) >= self._ttl_seconds
        if expired or kid not in self._keys:
            await self._refresh_jwks(expected_kid=kid)
        key = self._keys.get(kid)
        if key is None:
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Invalid authentication token signing key",
            )
        return key

    async def verify(self, token: str) -> VerifiedToken:
        if not token:
            raise AppError(code=ErrorCode.AUTH_REQUIRED, message="Authentication required")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Malformed authentication token",
            ) from exc

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Authentication token missing key identifier",
            )
        alg = header.get("alg")
        if alg != "RS256":
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Unsupported token signing algorithm",
            )

        jwk = await self._get_key_for_kid(kid)
        decode_kwargs: dict[str, Any] = {
            "algorithms": ["RS256"],
            "options": {
                "require": ["sub", "exp", "nbf", "iss"],
                "verify_aud": False,
            },
        }
        if self._issuer:
            decode_kwargs["issuer"] = self._issuer

        try:
            payload: dict[str, Any] = jwt.decode(token, jwk.key, **decode_kwargs)
        except jwt.ExpiredSignatureError as exc:
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Authentication token has expired",
            ) from exc
        except jwt.PyJWTError as exc:
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Invalid authentication token",
            ) from exc

        azp = payload.get("azp")
        if (
            self._authorized_parties
            and isinstance(azp, str)
            and azp not in self._authorized_parties
        ):
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Unauthorized token origin",
            )

        sub = str(payload["sub"])
        email_claim = payload.get("email") if isinstance(payload.get("email"), str) else None
        return VerifiedToken(
            clerk_user_id=sub,
            issuer=str(payload["iss"]),
            authorized_party=azp if isinstance(azp, str) else None,
            email_claim=email_claim,
            claims=payload,
        )


class ClerkBackendClient:
    """Minimal async HTTP client for Clerk Backend API (1st-login email + invites only)."""

    _BASE_URL = "https://api.clerk.com/v1"

    def __init__(self, *, secret_key: str, timeout: float = 10.0) -> None:
        self._secret_key = secret_key
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        if not self._secret_key:
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Clerk backend API is not configured",
            )
        return {
            "Authorization": f"Bearer {self._secret_key}",
            "Content-Type": "application/json",
        }

    async def get_user_profile(self, clerk_user_id: str) -> ClerkUserProfile:
        url = f"{self._BASE_URL}/users/{quote(clerk_user_id, safe='')}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(url, headers=self._headers())
                response.raise_for_status()
                data = response.json()
        except AppError:
            raise
        except Exception as exc:
            logger.warning("clerk_get_user_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.AUTH_REQUIRED,
                message="Unable to fetch user identity from auth provider",
            ) from exc

        primary_id = data.get("primary_email_address_id")
        email_entries = data.get("email_addresses") or []
        chosen: dict[str, Any] | None = None
        for entry in email_entries:
            if entry.get("id") == primary_id:
                chosen = entry
                break
        if chosen is None and email_entries:
            chosen = email_entries[0]

        email = str(chosen.get("email_address", "")).strip().lower() if chosen else ""
        verification = (chosen.get("verification") or {}) if chosen else {}
        verified = verification.get("status") == "verified"

        first = str(data.get("first_name") or "").strip()
        last = str(data.get("last_name") or "").strip()
        full_name = f"{first} {last}".strip() or (email.split("@")[0] if email else "User")
        return ClerkUserProfile(
            clerk_user_id=clerk_user_id,
            email=email,
            email_verified=verified,
            full_name=full_name,
        )

    async def create_invitation(
        self,
        *,
        email: str,
        redirect_url: str,
        public_metadata: dict[str, Any],
    ) -> ClerkInvitationResult:
        url = f"{self._BASE_URL}/invitations"
        payload = {
            "email_address": email.strip().lower(),
            "redirect_url": redirect_url,
            "public_metadata": public_metadata,
            "notify": True,
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(url, headers=self._headers(), json=payload)
                response.raise_for_status()
                data = response.json()
        except AppError:
            raise
        except httpx.HTTPStatusError as exc:
            logger.warning("clerk_invite_http_error", status_code=exc.response.status_code)
            raise AppError(
                code=ErrorCode.CONFLICT,
                message="Auth provider rejected the invitation request",
            ) from exc
        except Exception as exc:
            logger.warning("clerk_invite_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.CONFLICT,
                message="Failed to send invitation via auth provider",
            ) from exc

        return ClerkInvitationResult(
            invitation_id=str(data.get("id", "")),
            status=str(data.get("status", "pending")),
        )


def build_token_verifier(settings: Settings) -> TokenVerifier:
    """Create the default Clerk JWKS verifier."""
    return ClerkJWKSVerifier(
        jwks_url=settings.resolved_clerk_jwks_url,
        issuer=settings.clerk_issuer,
        authorized_parties=settings.authorized_party_list,
        ttl_seconds=settings.clerk_jwks_ttl_seconds,
        http_timeout=settings.clerk_http_timeout_seconds,
    )


def build_clerk_client(settings: Settings) -> ClerkIdentityClient:
    """Create the default Clerk Backend API client."""
    return ClerkBackendClient(
        secret_key=settings.clerk_secret_key,
        timeout=settings.clerk_http_timeout_seconds,
    )
