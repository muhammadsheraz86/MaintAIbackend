"""Phase 7 automated route-by-route RBAC/auth, anti-scope-creep, and zero-Docker security audit."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi.routing import APIRoute

from app.core.config import Settings
from app.core.tenancy import get_current_user, get_tenant_context
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_PUBLIC_PATHS = {
    "/healthz",
    "/readyz",
    "/api/v1/healthz",
    "/api/v1/readyz",
}
_PRE_TENANT_PATHS = {"/api/v1/workspace/provision"}
_FORBIDDEN_DEPS = (
    "supabase",
    "pinecone",
    "qdrant",
    "langchain",
    "torch",
    "sentence-transformers",
    "sentence_transformers",
    "spacy",
    "unstructured",
    "testcontainers",
)


def _collect_dep_calls(dependant: Any, out: set[Any]) -> None:
    if dependant is None:
        return
    if dependant.call is not None:
        out.add(dependant.call)
    for child in getattr(dependant, "dependencies", ()):
        _collect_dep_calls(child, out)


def test_every_non_public_route_enforces_auth_and_tenancy() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    seen_op_ids: set[str] = set()

    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        path = route.path
        if path in _PUBLIC_PATHS:
            continue

        # Every API route must have a unique explicit operation_id
        assert route.operation_id, f"Missing operation_id on {route.methods} {path}"
        assert route.operation_id not in seen_op_ids, f"Duplicate operation_id {route.operation_id}"
        seen_op_ids.add(route.operation_id)

        # SSE /stream and all routes must never accept auth tokens in query params
        query_names = {p.name.lower() for p in route.dependant.query_params}
        assert "token" not in query_names and "access_token" not in query_names, (
            f"Query-string auth token prohibited on {path}"
        )

        # Anti-scope-creep routes must never exist
        assert not path.startswith("/api/v1/reports")
        assert not path.startswith("/api/v1/history")

        deps: set[Any] = set()
        _collect_dep_calls(route.dependant, deps)
        if path in _PRE_TENANT_PATHS:
            assert get_current_user in deps, f"{path} must depend on get_current_user"
        else:
            assert get_tenant_context in deps, (
                f"{path} ({route.methods}) must depend on get_tenant_context for RLS isolation"
            )


def test_zero_docker_files_and_zero_forbidden_packages() -> None:
    for bad_name in ("Dockerfile", "docker-compose.yml", "docker-compose.yaml"):
        matches = list(REPO_ROOT.rglob(bad_name))
        assert matches == [], f"Forbidden Docker file found: {matches}"

    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
    for pkg in _FORBIDDEN_DEPS:
        assert not re.search(rf'"{re.escape(pkg)}', pyproject), (
            f"Forbidden dependency '{pkg}' found in pyproject.toml"
        )


def test_no_silent_todos_or_forbidden_imports_in_app() -> None:
    todo_re = re.compile(r"#\s*TODO\b", re.IGNORECASE)
    app_dir = REPO_ROOT / "app"
    for py_file in app_dir.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        assert not todo_re.search(content), f"Found unresolved TODO in {py_file}"
        lowered = content.lower()
        for pkg in ("import supabase", "from supabase", "import langchain", "import torch"):
            assert pkg not in lowered, f"Forbidden import '{pkg}' in {py_file}"
