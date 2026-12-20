# MaintAI v2.1 Backend API

Production-grade, multi-tenant FastAPI backend for **MaintAI** — an AI maintenance copilot for industrial plant teams, engineered to run on a **100% free-tier ($0/month)** cloud stack with **zero Docker** and **zero local disk writes**.

> **Core Safety Principle:** AI **only suggests**. It never confirms a root cause, authorizes maintenance, dispatches work orders, or substitutes for OEM manuals, permits to work, or site isolation/LOTO procedures.

---

## Tech Stack ($0/Month Free Tier)

- **API:** Python 3.12, FastAPI (async), Uvicorn, Pydantic v2, `structlog`
- **Database:** Neon Free PostgreSQL (`pg_trgm` + `pgvector` HNSW cosine, pooled runtime + direct migration URLs, `ENABLE/FORCE` Row Level Security)
- **Auth:** Clerk (local TTL-cached JWKS verification; Backend API only for first-login email check & Admin invites)
- **Storage:** Cloudinary (`type="authenticated"`, pre-resized images & `resource_type="raw"` PDFs/SOPs, 15-min signed URLs)
- **AI & RAG:** Google Gemini (`google-genai`: batched Vision, Reasoner, 768-d MRL Embeddings) + optional Groq fallback + `pypdf` pure-Python extraction + hybrid `pgvector`/FTS Reciprocal Rank Fusion (RRF)
- **Rate Limiting:** Upstash Redis (single atomic Lua sliding-window script; automatic in-memory fallback if `REDIS_URL` is unset)
- **Optional Telemetry:** Sentry & Langfuse (strict no-op when unset)
- **Hosting:** Render Free Native Python (`render.yaml`, 512 MB RAM ceiling)

---

## Source of Truth

- [docs/MaintAI-PRD-v2.0.pdf](docs/MaintAI-PRD-v2.0.pdf) — Core MVP functional rules, workflows, safety disclaimer, `T01–T16`.
- [docs/PRD-v2.1-ADDENDUM.md](docs/PRD-v2.1-ADDENDUM.md) — Adds Technical Knowledge Base (RAG), Analytics Module 8, Bell-Popover Notifications (no standalone page), and `T17–T19`.
- [docs/PLAN.md](docs/PLAN.md), [docs/DECISIONS.md](docs/DECISIONS.md), [docs/KNOWN_GAPS.md](docs/KNOWN_GAPS.md), [docs/PHASE_STATUS.md](docs/PHASE_STATUS.md).

---

## Cross-Platform Setup (`uv`, No Docker)

All commands below run identically on **Windows PowerShell**, **macOS**, and **Linux** inside `backend/`:

### 1. Install dependencies & configure `.env`
```bash
uv sync
```
Copy `.env.example` to `.env` and fill in your Neon, Clerk, Cloudinary, and Gemini credentials. Optional vars (`GROQ_API_KEY`, `REDIS_URL`, `SENTRY_DSN`, `LANGFUSE_*`) can be left blank.

### 2. One-time database role & migrations (Neon `dev` / `test` / `main`)
Create the restricted non-owner `app_runtime` role (`NOBYPASSRLS`, append-only `activity_logs`) using `psql` (password passed securely, never committed):

```bash
psql "$MIGRATION_DATABASE_URL" -v app_runtime_password="STRONG_PASSWORD" -f scripts/setup_db_role.sql
```

Run Alembic migrations against the direct non-pooled URL (`MIGRATION_DATABASE_URL`):
```bash
uv run alembic upgrade head
```

### 3. Seed demo workspace (`Atlas Process Industries`)
Idempotent seed with 6 assets, 6 demo accounts (supporting `DEMO_ADMIN_EMAIL`, `DEMO_MANAGER_EMAIL`, `DEMO_ENGINEER_EMAIL` overrides), 2 pre-chunked SOP manuals, relative-date faults + sample AI analysis, PM schedules across all 4 derived statuses, `WO-001`..`WO-006` (with `downtime_hours`), `activity_logs`, and bell-popover notifications:

```bash
uv run python scripts/seed_demo.py
```

### 4. Start local API server
```bash
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
- Interactive docs (non-prod): `http://localhost:8000/api/v1/docs`
- Liveness / Readiness: `http://localhost:8000/healthz`, `http://localhost:8000/readyz`

---

## Export `openapi.json` for TypeScript Client Generation

```bash
uv run python scripts/export_openapi.py
```
Custom destination (e.g., directly into a sibling React frontend repo):
```bash
uv run python scripts/export_openapi.py --output ../frontend/openapi.json
```
Then in your React + TypeScript frontend:
```bash
npx openapi-typescript openapi.json -o src/lib/api/schema.d.ts
```

---

## Verification & Testing Commands

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy app tests
uv run pytest -m "not integration" -v
uv run python evals/run_evals.py
```

### Running real PostgreSQL RLS integration tests (`T01–T19`)
Set `APP_ENV=test` and point `TEST_DATABASE_URL` to your Neon `test` branch **as the non-owner `app_runtime` role** (the suite enforces a safety lock refusing to run if `TEST_DATABASE_URL == DATABASE_URL`):

- **Windows PowerShell:**
  ```powershell
  $env:APP_ENV="test"
  $env:TEST_DATABASE_URL="postgresql+asyncpg://app_runtime:PASS@ep-test-pooler.../neondb?ssl=require"
  uv run pytest -m integration -v
  ```
- **macOS / Linux:**
  ```bash
  APP_ENV=test TEST_DATABASE_URL="postgresql+asyncpg://app_runtime:PASS@ep-test-pooler.../neondb?ssl=require" uv run pytest -m integration -v
  ```

GitHub Actions (`.github/workflows/ci.yml`) automatically spins up `pgvector/pgvector:pg16`, creates `app_runtime`, applies Alembic migrations, and runs Ruff, `mypy --strict`, unit tests, RLS integration tests (`T01–T19`), contract tests, AI/RAG evals, and OpenAPI export on every push/PR.

---

## Deployment on Render Free Native Python ($0/month)

1. Export production dependencies (committed in repo):
   ```bash
   uv export --frozen --no-dev --no-hashes -o requirements.txt
   ```
2. Connect the repo in Render using `render.yaml` (`plan: free`, `healthCheckPath: /healthz`, zero paid add-ons).
3. Configure secrets in Render Dashboard (`DATABASE_URL` pooled `app_runtime`, `CLERK_*`, `CLOUDINARY_URL`, `GEMINI_API_KEY`, `CORS_ORIGINS`, `FRONTEND_URL`, optional `GROQ_*` / `REDIS_URL` / `SENTRY_DSN`).
4. Run `uv run alembic upgrade head` against your direct `MIGRATION_DATABASE_URL` from your machine or GitHub Actions whenever new migrations are added.

---

## Quick Demo Tip: Exposing Localhost Without a Credit Card

For live hackathon demos before/without deploying to Render (no credit card required):

- **Cloudflare Quick Tunnel (recommended, zero signup):**
  ```bash
  cloudflared tunnel --url http://localhost:8000
  ```
  Produces an instant HTTPS URL (`https://<random>.trycloudflare.com`). Add that URL to `CORS_ORIGINS` (or your frontend env `VITE_API_URL`) and `CLERK_AUTHORIZED_PARTIES`.
- **Pinggy (SSH, zero install):**
  ```bash
  ssh -p 443 -R0:localhost:8000 a.pinggy.io
  ```
- **localtunnel (Node):**
  ```bash
  npx localtunnel --port 8000
  ```

*(Never share or commit `.env` or secret keys when running temporary demo tunnels.)*
