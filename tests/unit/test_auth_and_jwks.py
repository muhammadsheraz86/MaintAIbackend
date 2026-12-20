"""Unit tests for Clerk local JWKS verifier (RS256 signature, exp, iss, azp, unknown kid)."""

from __future__ import annotations

import json
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.core.auth import ClerkJWKSVerifier
from app.core.errors import AppError, ErrorCode


def _generate_rsa_pair(kid: str) -> tuple[Any, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = kid
    public_jwk["alg"] = "RS256"
    public_jwk["use"] = "sig"
    return private_key, public_jwk


def _make_token(
    private_key: Any,
    kid: str,
    *,
    sub: str = "user_123",
    iss: str = "https://demo.clerk.accounts.dev",
    azp: str = "http://localhost:5173",
    exp_offset: int = 300,
    nbf_offset: int = -10,
) -> str:
    now = int(time.time())
    payload = {
        "sub": sub,
        "iss": iss,
        "azp": azp,
        "exp": now + exp_offset,
        "nbf": now + nbf_offset,
    }
    return str(jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": kid}))


async def test_jwks_verifier_caches_keys_and_refreshes_on_unknown_kid() -> None:
    priv1, jwk1 = _generate_rsa_pair("kid-1")
    priv2, jwk2 = _generate_rsa_pair("kid-2")
    fetch_count = 0
    jwks_state: dict[str, Any] = {"keys": [jwk1]}

    verifier = ClerkJWKSVerifier(
        jwks_url="https://demo.clerk.accounts.dev/.well-known/jwks.json",
        issuer="https://demo.clerk.accounts.dev",
        authorized_parties=["http://localhost:5173"],
        ttl_seconds=3600,
    )

    async def fake_refresh(*, expected_kid: str | None = None) -> None:
        nonlocal fetch_count
        _ = expected_kid
        fetch_count += 1
        from jwt import PyJWK

        verifier._keys = {k["kid"]: PyJWK.from_dict(k) for k in jwks_state["keys"]}
        verifier._fetched_at = time.monotonic()

    verifier._refresh_jwks = fake_refresh  # type: ignore[method-assign]

    token1 = _make_token(priv1, "kid-1")
    verified1 = await verifier.verify(token1)
    assert verified1.clerk_user_id == "user_123"
    assert fetch_count == 1

    # Cached hit -> zero extra fetches
    verified1_again = await verifier.verify(token1)
    assert verified1_again.clerk_user_id == "user_123"
    assert fetch_count == 1

    # Key rotation: unknown kid triggers refresh
    jwks_state["keys"] = [jwk1, jwk2]
    token2 = _make_token(priv2, "kid-2", sub="user_456")
    verified2 = await verifier.verify(token2)
    assert verified2.clerk_user_id == "user_456"
    assert fetch_count == 2


async def test_jwks_verifier_rejects_expired_wrong_issuer_and_wrong_azp() -> None:
    priv, jwk = _generate_rsa_pair("kid-1")
    verifier = ClerkJWKSVerifier(
        jwks_url="https://demo.clerk.accounts.dev/.well-known/jwks.json",
        issuer="https://demo.clerk.accounts.dev",
        authorized_parties=["http://localhost:5173"],
    )
    from jwt import PyJWK

    verifier._keys = {"kid-1": PyJWK.from_dict(jwk)}
    verifier._fetched_at = time.monotonic()

    # Expired
    with pytest.raises(AppError) as exc_exp:
        await verifier.verify(_make_token(priv, "kid-1", exp_offset=-60))
    assert exc_exp.value.code == ErrorCode.AUTH_REQUIRED

    # Wrong issuer
    with pytest.raises(AppError) as exc_iss:
        await verifier.verify(_make_token(priv, "kid-1", iss="https://evil.example.com"))
    assert exc_iss.value.code == ErrorCode.AUTH_REQUIRED

    # Wrong authorized party
    with pytest.raises(AppError) as exc_azp:
        await verifier.verify(_make_token(priv, "kid-1", azp="https://evil-app.example.com"))
    assert exc_azp.value.code == ErrorCode.AUTH_REQUIRED
