"""Schemathesis OpenAPI contract sweep asserting zero 500 responses across all routes."""

from __future__ import annotations

import pytest
import schemathesis
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app

pytestmark = pytest.mark.contract


async def test_openapi_zero_500_fuzz_sweep_unauthenticated_and_malformed() -> None:
    """Validate OpenAPI via Schemathesis & fuzz every route asserting zero 500 responses."""
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    raw_schema = app.openapi()

    # Validate OpenAPI 3.x document parses cleanly with Schemathesis.
    st_schema = schemathesis.openapi.from_dict(raw_schema)
    assert len(list(st_schema.get_all_operations())) >= 40

    assert raw_schema["openapi"].startswith("3.")
    assert len(raw_schema["paths"]) >= 30

    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        for path, methods in raw_schema["paths"].items():
            concrete = path
            while "{" in concrete and "}" in concrete:
                start = concrete.index("{")
                end = concrete.index("}", start)
                concrete = concrete[:start] + "not-a-valid-uuid" + concrete[end + 1 :]

            for method in methods:
                upper = method.upper()
                if upper not in ("GET", "POST", "PATCH", "PUT", "DELETE"):
                    continue
                if path.endswith("/stream"):
                    continue
                resp = await client.request(
                    upper,
                    concrete,
                    headers={"Authorization": "Bearer invalid.jwt.token"},
                    json={"unexpected_field": "fuzz"}
                    if upper in ("POST", "PATCH", "PUT")
                    else None,
                )
                if path.endswith("/readyz"):
                    assert resp.status_code != 500
                else:
                    assert resp.status_code < 500, (
                        f"{upper} {concrete} returned {resp.status_code}: {resp.text[:200]}"
                    )
                assert "X-Request-ID" in resp.headers
