"""Smoke tests for Phase 1 FastAPI app shell, healthz, error envelope, and OpenAPI."""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app


async def test_healthz_and_request_id_header() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_root = await client.get("/healthz")
        assert r_root.status_code == 200
        assert r_root.json() == {"status": "ok", "service": "maintai-backend"}
        assert "X-Request-ID" in r_root.headers

        r_api = await client.get("/api/v1/healthz", headers={"X-Request-ID": "req-abc"})
        assert r_api.status_code == 200
        assert r_api.headers["X-Request-ID"] == "req-abc"


async def test_missing_auth_returns_canonical_error_envelope() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        resp = await client.get("/api/v1/members")
        assert resp.status_code == 401
        body = resp.json()
        assert body["code"] == "AUTH_REQUIRED"
        assert "message" in body
        assert body["request_id"] == resp.headers["X-Request-ID"]


async def test_openapi_schema_has_explicit_operation_ids() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    schema = app.openapi()
    operation_ids: list[str] = []
    for path_item in schema["paths"].values():
        for op in path_item.values():
            if isinstance(op, dict) and "operationId" in op:
                operation_ids.append(op["operationId"])
    assert "workspace_provision" in operation_ids
    assert "members_list" in operation_ids
    assert "members_invite" in operation_ids
    assert "members_change_role" in operation_ids
    assert "members_revoke" in operation_ids
    assert "members_activity_list" in operation_ids
    assert "healthz" in operation_ids
    assert "readyz" in operation_ids
    assert len(operation_ids) == len(set(operation_ids))
