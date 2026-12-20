# MaintAI Backend — Architecture & Implementation Plan (v2.1)

**Status:** Phase 0 — Awaiting Approval  
**Scope Authority:** `docs/MaintAI-PRD-v2.0.pdf` + `docs/PRD-v2.1-ADDENDUM.md` + Engineering Brief (v2.1 Addendum & Brief supersede v2.0 exclusions and Section 20 infrastructure proposal).  
**Target Stack:** FastAPI + Neon PostgreSQL (`pg_trgm` + `pgvector`) + Clerk + Cloudinary + Upstash Redis + Google Gemini (Vision, Reasoning, Embeddings) + Groq (optional fallback) + Render Free Native Python.  
**Monthly Infrastructure Target:** **$0 / month (100% Free Tier)** | **No Docker** | **Zero Local Disk Writes**

---

## 1. Executive Summary & Strict Scope Boundary

MaintAI v2.1 is a multi-tenant industrial maintenance copilot API supporting **8 core modules** + auth/workspace provisioning + top-bar bell-popover notifications:

| # | Module | Key Capabilities |
|---|--------|------------------|
| 1 | **Dashboard** | 6 KPI cards, equipment health donut, fault trend, derived alerts, recent activity, role-gated quick actions (shared SQLAlchemy predicates). |
| 2 | **AI Fault Diagnosis + Technical Knowledge Base (RAG)** | Fault draft/submit, multi-image hardening, manual/SOP upload & hybrid RAG retrieval (`pgvector` + FTS + RRF), 8-stage safety-guarded AI pipeline, SSE progress + polling, engineer review, step check-off, follow-up chat. |
| 3 | **Equipment Register** | Single source of truth (UUID-linked across all modules), 5 KPI counts, search/filters, archive toggle & dependency guards. |
| 4 | **Preventive Maintenance (PM)** | Two-field creation (`equipment_id`, `due_date`), owner auto-assignment, SQL timezone-derived status (`Scheduled`, `Due Soon`, `Due Date` + `days_past_due`, `Completed`), calendar/list view, owner-only completion. |
| 5 | **Work Orders** | Three-field creation (+ optional `source_fault_id`), atomic sequential `WO-001`.. numbering (never reused), Manager approve & assign, strict table-driven state machine, optimistic locking (`version`), optional `downtime_hours` on completion. |
| 6 | **Analytics (v2.1 Module 8)** | Filterable (`from_date`, `to_date`, `department`, `equipment_id`) SQL-aggregated 4 KPIs + 6 chart series in organization timezone. |
| 7 | **User Profile** | Personal details, avatar upload, theme (`light|dark|system`), read-only org/role/timezone/verified email. |
| 8 | **Company Settings / Admin** | Company profile, logo, IANA timezone, member invites/roles/revocation with safeguards, append-only access audit log. |
| + | **Bell-Popover Notifications (v2.1)** | Header bell icon popover ONLY (no standalone page): unread badge, summary counters, category filters, `mark-read`, `mark-all-read`, deep links. |
| + | **Supporting Flows** | Workspace provisioning, global `pg_trgm` search, `/healthz` & `/readyz`. |

### Anti-Scope-Creep Exclusions (Strictly NOT Built)
- NO standalone PDF Report Centre or Maintenance History page.
- NO standalone Notifications page/sidebar route (bell-popover endpoints only).
- NO `Technician` or `Viewer` roles (ONLY `ENGINEER`, `MANAGER`, `ADMIN`).
- NO Equipment manufacturer, model, serial number, location, or specification fields.
- NO PM recurrence/frequency, checklists, parts-replaced, or technician notes fields.
- NO Work Order due date, planned start, tools/materials, `Open` status, `Critical` priority, or `Request Changes` flow (only nullable `downtime_hours` on completion for Analytics).
- NO Supabase, Pinecone, Qdrant, LangChain, PyTorch, `sentence-transformers`, `spacy`, `unstructured`.
- NO Docker (`Dockerfile`, `docker-compose.yml`, `testcontainers`) anywhere in the repo.

### Core Safety Principle
AI **only suggests**. It never confirms a root cause, authorizes maintenance, dispatches work orders, or substitutes for OEM instructions, permits to work, or LOTO/energy-isolation procedures.

---

## 2. System Architecture Diagram

```mermaid
flowchart TB
    Client["Web Client (React + TypeScript)<br/>Authorization: Bearer JWT<br/>X-Organization-Id | Idempotency-Key"]

    subgraph Render["Render Free Native Python (512 MB RAM, stateless, read-only FS)"]
        API["FastAPI (Uvicorn async)<br/>/api/v1/* + /healthz + /readyz"]
        MW["Middleware & Core<br/>RequestID | CORS | structlog<br/>Clerk JWKS Verifier | Rate Limiter | Idempotency"]
        Pool["Bounded Executors<br/>ThreadPoolExecutor(max_workers=2)<br/>asyncio.Semaphore(2)"]
        Jobs["InProcessJobRunner<br/>DB-persisted stages + startup recovery"]
        SSE["SSE Stream<br/>15s :heartbeat + polling fallback"]
        Pipe["8-Stage AI + RAG Pipeline<br/>Harden -> Quality -> Observer -> Zoom<br/>-> Readings -> Hybrid RAG -> Reasoner -> Guard"]
    end

    subgraph Data["Neon Free PostgreSQL (0.5 GB, 3 branches: main/dev/test)"]
        PG["Pooled Runtime URL (app_runtime: NOBYPASSRLS)<br/>Direct URL (migration owner: Alembic)<br/>RLS FORCE + Composite FKs + pg_trgm + pgvector(768)"]
    end

    subgraph External["Free-Tier External Services"]
        Clerk["Clerk<br/>Local JWKS Cache (0 net calls/req)<br/>Backend API (1st login + invites only)"]
        Redis["Upstash Redis (Optional)<br/>Single Lua script (1 cmd/check)<br/>In-memory fallback if unset"]
        Cloud["Cloudinary<br/>Private type=authenticated<br/>Images (pre-resized) + Raw PDFs/docs"]
        Gemini["Google Gemini API (google-genai)<br/>Vision (batched) + Reasoner + Embeddings (768d)"]
        Groq["Groq API (Optional Fallback)<br/>Triggered only on Gemini 429/5xx/timeout"]
        Obs["Sentry / Langfuse (Optional)<br/>No-op if env vars unset"]
    end

    Client -->|HTTPS REST / SSE| API
    API --> MW
    MW -->|JWKS refresh on unknown kid| Clerk
    MW -->|1 Lua cmd on mutations/AI/uploads| Redis
    API --> Pool
    Pool --> Jobs
    Jobs --> Pipe
    Pipe --> SSE
    SSE --> Client
    API -->|set_config app.org_id| PG
    Pipe -->|RRF vector+FTS search| PG
    Pool -->|Pre-resized images & raw docs| Cloud
    Pipe -->|Vision, Reasoner, Embeddings| Gemini
    Pipe -.->|Fallback on 429/5xx/timeout| Groq
    API -.-> Obs
```

---

## 3. Free-Tier ($0/Month) Resource & Quota Budget

| Service | Free Tier Ceiling | Architectural Guardrail | Estimated Steady-State Usage |
|---------|-------------------|-------------------------|------------------------------|
| **Render Free Native Python** | 512 MB RAM, 15m idle spindown, ephemeral FS | Zero local disk writes; zero PyTorch/LangChain; `pypdf` pure-Python; stream-read <=10 MB cap; `PIL.Image.MAX_IMAGE_PIXELS`; explicit buffer `.close()`; `ThreadPoolExecutor(2)`; `asyncio.Semaphore(2)`; 15s SSE heartbeat; no `preDeployCommand`. | ~120–260 MB idle/peak under 2 concurrent jobs. |
| **Neon Free PostgreSQL** | 0.5 GB storage, 5m autosuspend, pooled vs direct | Pooled `DATABASE_URL` with `statement_cache_size=0`, `timeout=15`, `pool_pre_ping=True`, `pool_recycle=300`, `pool_size=5`, `max_overflow=5`; direct `MIGRATION_DATABASE_URL` for Alembic; `vector(768)` HNSW; max 20 docs/org x 250 chunks/doc (~15 MB max/org worst-case); zero raw file bytes in DB. | <50 MB for demo + several test orgs. |
| **Clerk Free** | 10,000 MAU | Local JWKS verification (TTL-cached in memory, refreshed on unknown `kid`). Backend API called ONLY on (1) lazy first-time user provisioning and (2) Admin invites. | 0 Backend API calls per normal request. |
| **Google Gemini Free** | Dynamic per-project RPM/RPD (check AI Studio) | `AI_VISION_MODE=batched` (all up to 5 images in 1 call, ~70% quota savings); Zoom Pass only when ambiguous/`<5%` area, capped at `MAX_ZOOM_CROPS=2` in 1 call; batched embeddings (20 chunks/call) with 429 backoff; `AI_DAILY_LIMIT_PER_ORG=50`. | 2–3 generation calls per fault analysis (+ optional 1 repair). |
| **Groq Free (Optional)** | Free-tier RPM/RPD | Optional fallback ONLY on Gemini `429`/`5xx`/timeout when `GROQ_API_KEY` set. Note: `llama-4-scout-17b-16e-instruct` was retired on July 17, 2026 — keep `GROQ_VISION_MODEL` and `GROQ_REASONER_MODEL` env-configurable (verify active models via `GET /openai/v1/models`). | 0 calls during normal Gemini operation. |
| **Cloudinary Free** | 25 credits/month | Pre-resize (long edge <=1568 px), EXIF transpose + metadata strip, and compress in Python before upload (0 transform credits). Raw PDFs use `resource_type="raw"`, `type="authenticated"`. Signed URLs 15 min TTL. | Minimal storage & bandwidth credits only. |
| **Upstash Redis Free** | Fixed daily/monthly command budget | Single Lua sliding-window script (`1 Redis cmd/check`, not 4). Applied ONLY to auth/provision, uploads, RAG ingestion, AI analyze/chat, and write mutations — NEVER on `/healthz`, `/readyz`, unread-count badge, or standard `GET` reads. In-memory fallback if `REDIS_URL` unset. | 1 command per protected mutation/AI call. |
| **Sentry & Langfuse** | Free tiers (optional) | Strict graceful no-op when `SENTRY_DSN` / `LANGFUSE_*` unset. | Optional. |

### Verified SDK Notes (To Pin Exact Versions in Phase 1 `pyproject.toml`)
1. **`google-genai`**: Uses `client = genai.Client()`, `types.GenerateContentConfig(response_mime_type="application/json", response_schema=...)`, `client.models.embed_content(model=..., contents=..., config=types.EmbedContentConfig(output_dimensionality=768))` (supports MRL truncation to 768 on `gemini-embedding-001`). Bounding boxes return `[ymin, xmin, ymax, xmax]` on a `0–1000` scale -> convert to `[0, 1]`. Active model IDs are strictly env-configurable (`GEMINI_OBSERVER_MODEL`, `GEMINI_REASONER_MODEL`, `GEMINI_EMBEDDING_MODEL`) because preview/2.5/3.x IDs rotate over time.
2. **`groq`**: Uses `response_format={"type": "json_schema", "json_schema": {"name": ..., "schema": ..., "strict": True}}`. **Important:** Llama 4 Scout (`meta-llama/llama-4-scout-17b-16e-instruct`) was deprecated/retired July 17, 2026; therefore `GroqProvider` treats vision fallback as optional (only when `GROQ_VISION_MODEL` is explicitly configured and active) and defaults text-reasoning fallback to `GROQ_REASONER_MODEL` (e.g., `openai/gpt-oss-120b` or verified active production model).
3. **`clerk-backend-api`**: Provides `Clerk(bearer_auth=...)`, `clerk.users.get(...)`, invitation APIs, and JWKS helpers. We will wrap JWKS local verification behind our `TokenVerifier` protocol with an in-memory TTL cache + unknown-`kid` refresh (no Clerk network call per normal request), and call Clerk Backend API only for lazy first-time email verification and Admin invitations.
4. **`pgvector`**: `pgvector.sqlalchemy.VECTOR(768)` + `Index(..., postgresql_using="hnsw", postgresql_ops={"embedding": "vector_cosine_ops"}, postgresql_with={"m": 16, "ef_construction": 64})`. Queries MUST use `.cosine_distance()` (`<=>`) and `SET LOCAL hnsw.ef_search = 100` to use the HNSW index accurately.
5. **`cloudinary`**: `cloudinary.utils.cloudinary_url(public_id, resource_type="raw"|"image", type="authenticated", sign_url=True)` (plus expiring signed URL support via `private_download_url` / timestamped auth token) executed inside `ThreadPoolExecutor(max_workers=2)`.
6. **`redis.asyncio`**: Use `client.register_script(SLIDING_WINDOW_LUA)` for TCP/TLS Upstash URL (`rediss://...`), which auto-caches `EVALSHA` (1 Redis command per check). If REST URL is used in the future, document that `upstash-redis` uses `.eval()`.
7. **Host Environment Note:** Local machine currently has `uv 0.11.6` and default `Python 3.11.9`. In Phase 1, `uv python install 3.12` + `.python-version` (`3.12`) will lock Python 3.12 across dev, CI, and Render.

---

## 4. Module Layout & Dependency Rules

```text
backend/
  .python-version              # 3.12
  .env.example                 # all required & optional env vars
  pyproject.toml               # uv project + pinned deps + ruff + mypy + pytest config
  uv.lock
  requirements.txt             # exported via `uv export --frozen --no-dev --no-hashes`
  render.yaml                  # Render Free Native Python web service
  alembic.ini
  migrations/
    env.py                     # uses MIGRATION_DATABASE_URL (direct non-pooled)
    versions/
  .github/workflows/ci.yml     # pgvector/pgvector:pg16 service + ruff + mypy + pytest + evals + schemathesis
  app/
    main.py                    # lifespan (startup recovery, pools, YAML validation), middleware, routers
    core/
      config.py                # pydantic-settings with safe defaults for optional services
      auth.py                  # Clerk JWKS verifier + TokenVerifier Protocol + ClerkClient Protocol
      tenancy.py               # DB engine/session, membership resolution, set_config('app.org_id')
      errors.py                # canonical ErrorCode enum, AppError, exception handlers + X-Request-ID
      logging.py               # structlog JSON + contextvars + secret/PII redaction
      rate_limit.py            # Redis Lua sliding-window limiter + in-memory dev fallback
      idempotency.py           # Idempotency-Key store, SHA-256 hash check, replay/409 conflict
      clock.py                 # injectable Clock Protocol (UTC + org IANA timezone helpers)
    platform/
      storage.py               # StorageService Protocol + CloudinaryStorage + FakeStorage
      llm.py                   # LLMProvider Protocol + GeminiProvider + GroqProvider + FakeLLMProvider
      embeddings.py            # EmbeddingProvider Protocol + GeminiEmbeddingProvider + FakeEmbeddingProvider
      jobs.py                  # JobRunner Protocol + InProcessJobRunner (DB-backed) + FakeJobRunner
      image_ops.py             # in-memory validate, EXIF fix/strip, resize, OpenCV quality gate, crop
      doc_ops.py               # in-memory PDF/TXT/MD extract (pypdf), page-aware semantic chunker
    pipeline/
      engine.py                # Stages 1–8 orchestrator, stage persistence, SSE event pub/sub
      readings.py              # pure-Python median/MAD z-score & co-rising pattern engine (zero LLM)
      guard.py                 # deterministic safety, grounding, numeric-spec & DOC citation validator
      prompts/                 # versioned prompt files + PROMPT_VERSION registry
      knowledge/               # 6 YAML failure-mode files (draft_pending_engineer_review), Pydantic-validated
    modules/
      workspace/               # router, service, repository, schemas, policies (provision org + first ADMIN)
      members/                 # list, invite, change-role, revoke, access-activity
      profile/                 # current user profile, avatar, theme, memberships
      company/                 # org profile, logo, timezone
      equipment/               # CRUD, archive, photo, shared filter predicates & summary counts
      knowledge/               # RAG manuals: upload, ingest/embed, hybrid RRF search, list, archive
      faults/                  # save draft, submit, list, get, attachments
      analyses/                # run, retry, status, SSE stream, review, step-check, follow-up messages
      maintenance/             # PM list/calendar, create, complete, SQL status derivation
      work_orders/             # list, create, get, approve-assign, state machine, edit, cancel, downtime_hours
      notifications/           # bell popover: list, unread-count, mark-read, mark-all-read, trigger service
      dashboard/               # aggregate endpoint + alerts (reusing module SQL predicates)
      analytics/               # filtered SQL aggregates: 4 KPIs + 6 chart datasets
      search/                  # global pg_trgm search across equipment, faults, work orders, manuals
      health/                  # /healthz (liveness), /readyz (DB + extensions + config readiness)
  tests/
    unit/                      # policies, WO state machine, PM timezone logic, readings, chunker, RRF, guard, WO seq
    integration/               # real RLS as app_runtime (cross-tenant, T01–T19, concurrency, idempotency)
    contract/                  # Schemathesis OpenAPI fuzzing (zero 500s)
  evals/
    fixtures/                  # normal, blurry/glare, missing readings, hazard, internal-fault trap, RAG citation, PDF/note/OCR injection, outage
    run_evals.py               # deterministic CI mode (fakes) + optional --live mode
  scripts/
    setup_db_role.sql          # one-time app_runtime role creation (password from env/psql var)
    seed_demo.py               # idempotent Atlas Process Industries seed (v2.1)
  docs/
    MaintAI-PRD-v2.0.pdf
    PRD-v2.1-ADDENDUM.md
    PLAN.md
    DECISIONS.md
    KNOWN_GAPS.md
    PHASE_STATUS.md
```

**Module Rules:**
- `router.py` — thin HTTP layer (validate input, enforce auth/tenancy/rate-limit/idempotency, call service, return typed Pydantic schema with explicit `operation_id`).
- `policies.py` — pure functions `(actor_role, actor_id, membership_status, resource_state, ownership) -> bool | raise AppError`. 100% unit-tested.
- `service.py` — domain rules, transaction boundaries, `activity_logs` writes, `notifications` writes, job enqueueing.
- `repository.py` — SQLAlchemy 2.0 async queries, explicit `organization_id` filter on EVERY query (including `pgvector` similarity queries).
- `schemas.py` — Pydantic v2 request/response DTOs with strict constraints and OpenAPI examples.
- `models.py` — SQLAlchemy 2.0 mapped classes mirroring Alembic migrations.
- Zero circular imports; `mypy --strict` across `app` and `tests`.

---

## 5. Security, Identity & Multi-Tenant RLS Strategy

### Defense-in-Depth Isolation (4 Layers)
1. **PostgreSQL Row Level Security (`ENABLE` + `FORCE`)** on every tenant-owned table (17 of 18 tables; only global `users` is exempt):
   ```sql
   ALTER TABLE <table> ENABLE ROW LEVEL SECURITY;
   ALTER TABLE <table> FORCE ROW LEVEL SECURITY;
   CREATE POLICY tenant_isolation ON <table>
     USING (organization_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
     WITH CHECK (organization_id = NULLIF(current_setting('app.org_id', true), '')::uuid);
   ```
   *When `app.org_id` is unset or empty, `NULLIF(..., '')::uuid` evaluates to `NULL`, returning zero rows and blocking all writes.*
2. **Composite Foreign Keys `(referenced_id, organization_id)`** across every tenant relationship (requiring `UNIQUE (id, organization_id)` on referenced parent tables), making cross-tenant references structurally impossible at the DB level.
3. **Explicit Repository Filtering** by `organization_id` on every query (including `knowledge_chunks` vector/FTS queries and `notifications`).
4. **Zero Existence Leakage:** Any cross-tenant lookup or mutation returns `404 NOT_FOUND`, never `403`.

### Two-Role Database Model
| Role | Privileges | Usage |
|------|------------|-------|
| **Migration owner** (`neondb_owner` / `migration`) | Owns schema, creates `pg_trgm` & `vector` extensions, runs DDL & Alembic migrations, owns `SECURITY DEFINER` bootstrap functions. | Alembic migrations only (`MIGRATION_DATABASE_URL`). |
| **`app_runtime`** (`NOBYPASSRLS`, `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`) | `SELECT, INSERT, UPDATE, DELETE` on operational tables; `SELECT, INSERT` ONLY on `activity_logs` (`REVOKE UPDATE, DELETE`); `EXECUTE` on the 3 bootstrap functions only. | FastAPI runtime (`DATABASE_URL`) and integration tests (`TEST_DATABASE_URL`). |

### Auth/RLS Bootstrap Functions (`SECURITY DEFINER`, `SET search_path = public, pg_temp`)
1. `fn_resolve_user_memberships(p_user_id uuid)` — returns active/revoked memberships joined with org metadata (`id`, `name`, `industry`, `timezone`, `is_demo`, `logo_public_id`, `role`, `status`) so login & `X-Organization-Id` selection work before `app.org_id` is set.
2. `fn_claim_pending_invites(p_user_id uuid, p_verified_email text)` — atomically finds matching unexpired `pending` rows in `organization_invites` where `LOWER(email) = LOWER(p_verified_email)`, upserts active `organization_members`, marks invite `accepted`, and records an `activity_logs` entry.
3. `fn_provision_workspace(p_user_id uuid, p_name text, p_industry text, p_timezone text, p_idempotency_key text, p_request_hash text)` — atomically creates `organizations`, first `ADMIN` row in `organization_members`, initial `work_order_counters(next_number = 1)`, an `activity_logs` entry, and handles pre-tenant idempotency via `workspace_provision_keys` (replaying saved response on matching hash or raising `P0409`/`IDEMPOTENCY_CONFLICT` on mismatch).

### Request-Scoped Auth & Tenancy Flow
1. Extract `Authorization: Bearer <token>`; verify locally via cached Clerk JWKS (`exp`, `nbf`, `iss`, `azp`). Missing/invalid -> `401 AUTH_REQUIRED`.
2. Resolve local `users` row by `clerk_user_id`. On first sight (lazy provisioning), fetch verified primary email from Clerk Backend API (reject unverified email -> `403 ACCESS_DENIED`), upsert `users`, call `fn_claim_pending_invites`.
3. Call `fn_resolve_user_memberships(user_id)`.
4. Select active org from `X-Organization-Id` header:
   - Provided and valid UUID: must match an `active` membership; otherwise `403 ACCESS_DENIED` (revoked members are blocked on the very next request even with an unexpired Clerk JWT).
   - Omitted: if exactly 1 `active` org, select it; if 0 active orgs, `403 ACCESS_DENIED`; if >1 active orgs, `400 VALIDATION_ERROR`.
5. Open request DB transaction and execute `SELECT set_config('app.org_id', :org_id, true)` from the **server-verified** membership (never from client payloads).

### Permission Matrix (Enforced in `policies.py`)
| Action | ENGINEER | MANAGER | ADMIN |
|--------|----------|---------|-------|
| View dashboard, analytics, equipment, faults, PM, WOs, search, manuals | Yes | Yes | Yes |
| View & manage own bell-popover notifications (`read` / `read-all`) | Own only | Own only | Own only |
| Upload / archive technical manuals (RAG Knowledge Base) | No | Yes | Yes |
| Create/save/submit fault, run/retry AI, review AI, check steps, AI chat | Yes | Yes | Read-only* |
| Register or edit equipment & photo | Yes | Yes | Yes |
| Archive equipment (blocked if active PM/WO depends on it) | No | Yes | Yes |
| Create PM inspection (always assigned to self) | Yes | No | No |
| Complete PM inspection | Own only | No | No |
| Create Work Order | Yes | No | No |
| Approve & Assign Work Order (to active `ENGINEER`) | No | Yes only | No |
| Start / Waiting-for-Parts / Resume / Complete WO (with optional `downtime_hours`) | Assigned only | No | No |
| Edit WO (`issue`/`priority` only, while `IN_PROGRESS`) | Assigned only | No | No |
| Cancel non-terminal Work Order | No | Yes only | No |
| Edit own profile, avatar, theme | Yes | Yes | Yes |
| Edit company settings & manage members/invites/roles | No | No | Yes only |

*\*See Section 12 Assumption #1 regarding PRD v2.0 p.4 ("Read/review") vs Brief ("Read-only").*

### Member Safeguards
- Block revoking or demoting the **last active `ADMIN`** (`409 CONFLICT`).
- Block revoking or changing role of a member who owns incomplete PM inspections or non-terminal assigned Work Orders; return blocking record IDs in error payload (`409 CONFLICT`).
- Idempotency: all `POST` creates, RAG uploads, and AI run/retry calls support `Idempotency-Key` scoped to `(organization_id, user_id, route, key)` with SHA-256 canonical request hash (same key + same hash -> replay saved status/body; same key + different hash -> `409 CONFLICT`).
- Optimistic Locking: all WO mutations require `version` (mismatch -> `409 CONFLICT`).
- Audit Trail: every state-changing operation writes an append-only `activity_logs` row inside the **same DB transaction**; `UPDATE`/`DELETE` revoked from `app_runtime`.
- Secret & PII Redaction: `structlog` processor & Sentry `before_send` scrub `Authorization`, tokens, API keys, passwords, emails (where non-essential), and base64 image/doc blobs.

---

## 6. Complete SQL Schema, Composite FKs, RLS & `pgvector` Indexes

Extensions enabled in migration 0001 (by migration owner):
- `pgcrypto` (optional if UUID v4 generated in Python via `uuid.uuid4()`; enabled if needed for `gen_random_uuid()`)
- `pg_trgm`
- `vector` (`pgvector`)

All timestamps are `TIMESTAMPTZ` stored in UTC. Every tenant-owned table has `organization_id UUID NOT NULL` + `UNIQUE (id, organization_id)` (where referenced as parent) + `ENABLE/FORCE ROW LEVEL SECURITY` + `tenant_isolation` policy.

| # | Table | Key Columns & Constraints | RLS |
|---|-------|---------------------------|-----|
| 1 | `organizations` | `id UUID PK`, `name TEXT NOT NULL`, `industry TEXT NOT NULL`, `timezone TEXT NOT NULL DEFAULT 'UTC'`, `logo_public_id TEXT NULL`, `is_demo BOOLEAN NOT NULL DEFAULT false`, `created_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ` | Yes (`id = app.org_id` policy for runtime SELECT/UPDATE of own org; insert via `fn_provision_workspace`) |
| 2 | `users` | `id UUID PK`, `clerk_user_id TEXT UNIQUE NOT NULL`, `email TEXT NOT NULL` (lower normalized, `CHECK (email = lower(email))`), `full_name TEXT NOT NULL`, `designation TEXT NULL`, `avatar_public_id TEXT NULL`, `theme TEXT NOT NULL DEFAULT 'light' CHECK (theme IN ('light','dark','system'))`, `created_at`, `updated_at` | No (global identity table) |
| 3 | `organization_members` | `id UUID PK`, `organization_id UUID NOT NULL FK->organizations`, `user_id UUID NOT NULL FK->users`, `role TEXT NOT NULL CHECK (role IN ('ENGINEER','MANAGER','ADMIN'))`, `status TEXT NOT NULL CHECK (status IN ('active','revoked'))`, `invited_by UUID NULL FK->users`, `invited_at TIMESTAMPTZ NULL`, `revoked_by UUID NULL FK->users`, `revoked_at TIMESTAMPTZ NULL`, `created_at`, `updated_at`; `UNIQUE (organization_id, user_id)` | Yes |
| 4 | `organization_invites` | `id UUID PK`, `organization_id UUID NOT NULL FK->organizations`, `email TEXT NOT NULL`, `full_name TEXT NOT NULL`, `role TEXT NOT NULL CHECK (role IN ('ENGINEER','MANAGER','ADMIN'))`, `token_hash TEXT UNIQUE NOT NULL`, `clerk_invitation_id TEXT NULL`, `status TEXT NOT NULL CHECK (status IN ('pending','accepted','revoked','expired'))`, `invited_by UUID NOT NULL FK->users`, `expires_at TIMESTAMPTZ NOT NULL`, `accepted_at TIMESTAMPTZ NULL`, `created_at` | Yes |
| 5 | `equipment` | `id UUID PK`, `organization_id UUID NOT NULL`, `equipment_code TEXT NOT NULL`, `name TEXT NOT NULL`, `category TEXT NOT NULL CHECK (category IN ('Centrifugal Pump','Electric Motor','Compressor','Heat Exchanger','Gearbox','Boiler'))`, `department TEXT NOT NULL CHECK (department IN ('Utilities','Production','Process','Steam Plant'))`, `operating_status TEXT NOT NULL DEFAULT 'Operational' CHECK (operating_status IN ('Operational','Under Maintenance','Inspection Required','Critical'))`, `installation_date DATE NULL`, `photo_public_id TEXT NULL`, `archived_at TIMESTAMPTZ NULL`, `created_by UUID NOT NULL FK->users`, `created_at`, `updated_at`; `UNIQUE (id, organization_id)`; unique index `(organization_id, lower(equipment_code))` | Yes |
| 6 | `knowledge_documents` | `id UUID PK`, `organization_id UUID NOT NULL`, `title TEXT NOT NULL`, `equipment_id UUID NULL` (composite FK -> `equipment(id, organization_id)`), `equipment_category TEXT NULL` (CHECK valid 6 categories or NULL), `public_id TEXT NOT NULL`, `filename TEXT NOT NULL`, `mime_type TEXT NOT NULL CHECK (mime_type IN ('application/pdf','text/plain','text/markdown'))`, `sha256 TEXT NOT NULL`, `byte_size INT NOT NULL CHECK (byte_size > 0 AND byte_size <= 10485760)`, `page_count INT NOT NULL DEFAULT 1`, `chunk_count INT NOT NULL DEFAULT 0 CHECK (chunk_count >= 0 AND chunk_count <= 250)`, `status TEXT NOT NULL CHECK (status IN ('processing','ready','failed'))`, `error_message TEXT NULL`, `archived_at TIMESTAMPTZ NULL`, `uploaded_by UUID NOT NULL FK->users`, `created_at`, `updated_at`; `UNIQUE (id, organization_id)`; partial unique `(organization_id, sha256) WHERE archived_at IS NULL` | Yes |
| 7 | `knowledge_chunks` | `id UUID PK`, `organization_id UUID NOT NULL`, `document_id UUID NOT NULL` (composite FK -> `knowledge_documents(id, organization_id) ON DELETE CASCADE`), `chunk_index INT NOT NULL`, `page_number INT NULL`, `section_heading TEXT NULL`, `content TEXT NOT NULL`, `token_estimate INT NOT NULL`, `embedding vector(768) NOT NULL`, `search_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(section_heading,'') || ' ' || content)) STORED`, `created_at`; `UNIQUE (organization_id, document_id, chunk_index)` | Yes |
| 8 | `fault_reports` | `id UUID PK`, `organization_id UUID NOT NULL`, `equipment_id UUID NOT NULL` (composite FK -> `equipment`), `reporter_id UUID NOT NULL FK->users`, `symptoms TEXT NULL`, `parameters JSONB NULL`, `observed_at TIMESTAMPTZ NOT NULL`, `prior_notes TEXT NULL`, `danger_flag BOOLEAN NOT NULL DEFAULT false`, `status TEXT NOT NULL CHECK (status IN ('draft','submitted','reviewed'))`, `created_at`, `updated_at`; `UNIQUE (id, organization_id)` | Yes |
| 9 | `fault_attachments` | `id UUID PK`, `organization_id UUID NOT NULL`, `fault_id UUID NOT NULL` (composite FK -> `fault_reports`), `public_id TEXT NOT NULL`, `sha256 TEXT NOT NULL`, `byte_size INT NOT NULL`, `mime_type TEXT NOT NULL CHECK (mime_type IN ('image/jpeg','image/png','image/webp'))`, `width INT NOT NULL`, `height INT NOT NULL`, `quality_result JSONB NULL`, `uploader_id UUID NOT NULL FK->users`, `created_at`; `UNIQUE (organization_id, fault_id, sha256)` | Yes |
| 10 | `ai_analyses` | `id UUID PK`, `organization_id UUID NOT NULL`, `fault_id UUID NOT NULL` (composite FK -> `fault_reports`), `attempt_no INT NOT NULL`, `status TEXT NOT NULL CHECK (status IN ('queued','processing','ready','failed'))`, `stage TEXT NOT NULL CHECK (stage IN ('queued','quality','observing','zoom','readings','retrieving','reasoning','validating','ready','failed'))`, `mode TEXT NOT NULL DEFAULT 'standard' CHECK (mode IN ('standard','thorough'))`, `provider TEXT NULL`, `observer_model TEXT NULL`, `reasoner_model TEXT NULL`, `embedding_model TEXT NULL`, `prompt_version TEXT NULL`, `input_snapshot JSONB NOT NULL`, `retrieved_chunk_ids JSONB NOT NULL DEFAULT '[]'`, `structured_result JSONB NULL`, `stage_timings_ms JSONB NOT NULL DEFAULT '{}'`, `error_code TEXT NULL`, `error_message TEXT NULL`, `review_note TEXT NULL`, `verified_finding TEXT NULL`, `verified_evidence TEXT NULL`, `reviewed_by UUID NULL FK->users`, `reviewed_at TIMESTAMPTZ NULL`, `created_by UUID NOT NULL FK->users`, `started_at TIMESTAMPTZ NULL`, `completed_at TIMESTAMPTZ NULL`, `created_at`, `updated_at`; `UNIQUE (id, organization_id)`; `UNIQUE (organization_id, fault_id, attempt_no)` | Yes |
| 11 | `troubleshooting_steps` | `id UUID PK`, `organization_id UUID NOT NULL`, `analysis_id UUID NOT NULL` (composite FK -> `ai_analyses`), `step_index INT NOT NULL`, `checked BOOLEAN NOT NULL DEFAULT false`, `note TEXT NULL`, `completed_by UUID NULL FK->users`, `completed_at TIMESTAMPTZ NULL`, `updated_at`; `UNIQUE (organization_id, analysis_id, step_index)` | Yes |
| 12 | `analysis_messages` | `id UUID PK`, `organization_id UUID NOT NULL`, `analysis_id UUID NOT NULL` (composite FK -> `ai_analyses`), `role TEXT NOT NULL CHECK (role IN ('user','assistant'))`, `content TEXT NOT NULL`, `provider TEXT NULL`, `model TEXT NULL`, `created_by UUID NULL FK->users`, `created_at` | Yes |
| 13 | `preventive_maintenance_schedules` | `id UUID PK`, `organization_id UUID NOT NULL`, `equipment_id UUID NOT NULL` (composite FK -> `equipment`), `engineer_id UUID NOT NULL FK->users`, `due_date DATE NOT NULL`, `completed_at TIMESTAMPTZ NULL`, `completed_by UUID NULL FK->users`, `created_by UUID NOT NULL FK->users`, `created_at`, `updated_at` | Yes |
| 14 | `work_orders` | `id UUID PK`, `organization_id UUID NOT NULL`, `sequence_no INT NOT NULL`, `work_order_no TEXT NOT NULL`, `equipment_id UUID NOT NULL` (composite FK -> `equipment`), `source_fault_id UUID NULL` (composite FK -> `fault_reports`), `issue TEXT NOT NULL CHECK (btrim(issue) <> '')`, `priority TEXT NOT NULL CHECK (priority IN ('High','Medium','Low'))`, `status TEXT NOT NULL CHECK (status IN ('PENDING_APPROVAL','ASSIGNED','IN_PROGRESS','WAITING_FOR_PARTS','COMPLETED','CANCELLED'))`, `created_by UUID NOT NULL FK->users`, `assignee_id UUID NULL FK->users`, `approved_by UUID NULL FK->users`, `approved_at TIMESTAMPTZ NULL`, `started_at TIMESTAMPTZ NULL`, `completed_at TIMESTAMPTZ NULL`, `downtime_hours NUMERIC(8,2) NULL CHECK (downtime_hours >= 0)`, `cancelled_by UUID NULL FK->users`, `cancelled_at TIMESTAMPTZ NULL`, `version INT NOT NULL DEFAULT 1`, `created_at`, `updated_at`; `UNIQUE (organization_id, sequence_no)`; `UNIQUE (organization_id, work_order_no)` | Yes |
| 15 | `work_order_counters` | `organization_id UUID PK FK->organizations`, `next_number INT NOT NULL DEFAULT 1` | Yes |
| 16 | `notifications` | `id UUID PK`, `organization_id UUID NOT NULL`, `recipient_user_id UUID NOT NULL FK->users`, `category TEXT NOT NULL CHECK (category IN ('critical','maintenance','work_orders','approvals'))`, `severity TEXT NOT NULL CHECK (severity IN ('info','warning','critical'))`, `title TEXT NOT NULL`, `body TEXT NOT NULL`, `entity_type TEXT NOT NULL CHECK (entity_type IN ('fault','work_order','maintenance'))`, `entity_id UUID NOT NULL`, `equipment_id UUID NULL` (composite FK -> `equipment`), `dedupe_key TEXT NULL`, `read_at TIMESTAMPTZ NULL`, `created_at`; partial unique index `(organization_id, recipient_user_id, dedupe_key) WHERE dedupe_key IS NOT NULL` | Yes |
| 17 | `activity_logs` | `id UUID PK`, `organization_id UUID NOT NULL`, `actor_id UUID NULL FK->users`, `entity_type TEXT NOT NULL`, `entity_id UUID NOT NULL`, `action TEXT NOT NULL`, `previous_state TEXT NULL`, `new_state TEXT NULL`, `metadata JSONB NOT NULL DEFAULT '{}'`, `occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()` (**`REVOKE UPDATE, DELETE` from `app_runtime`**) | Yes |
| 18 | `idempotency_keys` | `id UUID PK`, `organization_id UUID NOT NULL`, `user_id UUID NOT NULL FK->users`, `key TEXT NOT NULL`, `route TEXT NOT NULL`, `request_hash TEXT NOT NULL`, `status_code INT NOT NULL`, `response_body JSONB NOT NULL`, `expires_at TIMESTAMPTZ NOT NULL`, `created_at`; `UNIQUE (organization_id, user_id, route, key)` | Yes |

### Indexing Strategy
- **B-tree tenant indexes:**
  - `organization_members (organization_id, status, role)`
  - `organization_invites (organization_id, status, lower(email))`
  - `equipment (organization_id, archived_at, operating_status, department, category)`
  - `knowledge_documents (organization_id, archived_at, status, equipment_id, equipment_category)`
  - `fault_reports (organization_id, status, equipment_id, observed_at DESC)`
  - `ai_analyses (organization_id, fault_id, attempt_no DESC)`, `(organization_id, status, created_at)`
  - `analysis_messages (organization_id, analysis_id, created_at)`
  - `preventive_maintenance_schedules (organization_id, due_date, completed_at, engineer_id)`
  - `work_orders (organization_id, status, priority, assignee_id, equipment_id, created_at DESC)`
  - `notifications (organization_id, recipient_user_id, read_at, created_at DESC)`
  - `activity_logs (organization_id, occurred_at DESC)`, `(organization_id, entity_type, entity_id)`
  - `idempotency_keys (expires_at)`
- **`pg_trgm` GIN indexes** (global search):
  - `equipment`: `equipment_code gin_trgm_ops`, `name gin_trgm_ops`
  - `work_orders`: `work_order_no gin_trgm_ops`, `issue gin_trgm_ops`
  - `fault_reports`: `symptoms gin_trgm_ops`
  - `knowledge_documents`: `title gin_trgm_ops`
- **`pgvector` + FTS indexes** (`knowledge_chunks`):
  - `HNSW` index on `embedding vector_cosine_ops` with `m = 16, ef_construction = 64` (query with `SET LOCAL hnsw.ef_search = 100`, `SET LOCAL hnsw.iterative_scan = relaxed_order` on pgvector >= 0.8 to prevent small-tenant RLS post-filtering starvation, and `<=>` cosine distance).
  - `GIN` index on `search_tsv`.

> **Note on `organizations` RLS:** Because `organizations.id` *is* the tenant ID, its RLS policy is `USING (id = NULLIF(current_setting('app.org_id', true), '')::uuid) WITH CHECK (id = NULLIF(current_setting('app.org_id', true), '')::uuid)`. Workspace creation happens exclusively through `fn_provision_workspace`.

---

## 7. Full API Route Table (`/api/v1`)

All responses include `X-Request-ID`. All 4xx/5xx responses use:
```json
{
  "code": "VALIDATION_ERROR",
  "message": "Human-readable safe message",
  "request_id": "uuid",
  "field_errors": [{"field": "due_date", "message": "Cannot be in the past"}]
}
```
Canonical codes: `AUTH_REQUIRED`, `ACCESS_DENIED`, `VALIDATION_ERROR`, `NOT_FOUND`, `CONFLICT`, `INVALID_TRANSITION`, `DUPLICATE_ID`, `AI_UNAVAILABLE`, `UPLOAD_FAILED`, `RATE_LIMITED`, `QUOTA_EXCEEDED`.

| Method | Path | `operation_id` | Auth / Role | Controls |
|--------|------|----------------|-------------|----------|
| `POST` | `/api/v1/workspace/provision` | `workspace_provision` | Clerk JWT (no org required) | `Idempotency-Key`, Rate Limit |
| `GET` | `/api/v1/profile` | `profile_get` | Active member | — |
| `PATCH` | `/api/v1/profile` | `profile_update` | Active member (own only) | Rate Limit |
| `POST` | `/api/v1/profile/avatar` | `profile_upload_avatar` | Active member (own only) | <=10 MB img, Rate Limit |
| `GET` | `/api/v1/company` | `company_get` | Active member | — |
| `PATCH` | `/api/v1/company` | `company_update` | `ADMIN` only | Rate Limit |
| `POST` | `/api/v1/company/logo` | `company_upload_logo` | `ADMIN` only | <=10 MB img, Rate Limit |
| `GET` | `/api/v1/members` | `members_list` | Active member (`role`, `status`, `q`) | Paginated |
| `POST` | `/api/v1/members/invite` | `members_invite` | `ADMIN` only | `Idempotency-Key`, Rate Limit |
| `PATCH` | `/api/v1/members/{member_id}/role` | `members_change_role` | `ADMIN` only | Safeguards, Rate Limit |
| `POST` | `/api/v1/members/{member_id}/revoke` | `members_revoke` | `ADMIN` only | Safeguards, Rate Limit |
| `GET` | `/api/v1/members/activity` | `members_activity_list` | `ADMIN` only | Paginated |
| `GET` | `/api/v1/equipment` | `equipment_list` | Active member | Paginated + `summary_counts` |
| `POST` | `/api/v1/equipment` | `equipment_create` | `ENGINEER`/`MANAGER`/`ADMIN` | `Idempotency-Key`, Rate Limit |
| `GET` | `/api/v1/equipment/{id}` | `equipment_get` | Active member | 404 cross-tenant |
| `PATCH` | `/api/v1/equipment/{id}` | `equipment_update` | `ENGINEER`/`MANAGER`/`ADMIN` | Rate Limit |
| `POST` | `/api/v1/equipment/{id}/archive` | `equipment_archive` | `MANAGER`/`ADMIN` | Active PM/WO block, Rate Limit |
| `POST` | `/api/v1/equipment/{id}/photo` | `equipment_upload_photo` | `ENGINEER`/`MANAGER`/`ADMIN` | <=10 MB img, Rate Limit |
| `GET` | `/api/v1/knowledge/documents` | `knowledge_documents_list` | Active member | Paginated |
| `POST` | `/api/v1/knowledge/documents` | `knowledge_documents_upload` | `MANAGER`/`ADMIN` | `Idempotency-Key`, <=10 MB PDF/TXT/MD, max 20/org, Rate Limit |
| `GET` | `/api/v1/knowledge/documents/{id}` | `knowledge_documents_get` | Active member | 404 cross-tenant |
| `POST` | `/api/v1/knowledge/documents/{id}/archive` | `knowledge_documents_archive` | `MANAGER`/`ADMIN` | Rate Limit |
| `GET` | `/api/v1/knowledge/search` | `knowledge_search` | Active member | Hybrid RAG preview |
| `GET` | `/api/v1/faults` | `faults_list` | Active member | Paginated |
| `POST` | `/api/v1/faults` | `faults_create` | `ENGINEER`/`MANAGER` | `Idempotency-Key`, Rate Limit |
| `GET` | `/api/v1/faults/{id}` | `faults_get` | Active member | 404 cross-tenant |
| `PATCH` | `/api/v1/faults/{id}` | `faults_update` | `ENGINEER`/`MANAGER` | Rate Limit |
| `POST` | `/api/v1/faults/{id}/attachments` | `faults_upload_attachment` | `ENGINEER`/`MANAGER` | Max 5/fault, <=10 MB, SHA-256 dedupe, Rate Limit |
| `DELETE` | `/api/v1/faults/{id}/attachments/{attachment_id}` | `faults_delete_attachment` | `ENGINEER`/`MANAGER` | Draft only (or permitted state), Rate Limit |
| `POST` | `/api/v1/faults/{fault_id}/analyses` | `analyses_run` | `ENGINEER`/`MANAGER` | `202 Accepted`, `Idempotency-Key`, daily org quota, Rate Limit |
| `GET` | `/api/v1/analyses/{id}` | `analyses_get` | Active member | Polling fallback |
| `GET` | `/api/v1/analyses/{id}/stream` | `analyses_stream` | Active member | SSE (`Authorization` header only), 15s `: heartbeat` |
| `POST` | `/api/v1/analyses/{id}/review` | `analyses_review` | `ENGINEER`/`MANAGER` | Requires `verified_evidence` with `verified_finding`, Rate Limit |
| `PATCH` | `/api/v1/analyses/{id}/steps/{step_index}` | `analyses_update_step` | `ENGINEER`/`MANAGER` | Rate Limit |
| `GET` | `/api/v1/analyses/{id}/messages` | `analyses_messages_list` | Active member | Paginated |
| `POST` | `/api/v1/analyses/{id}/messages` | `analyses_messages_create` | `ENGINEER`/`MANAGER` | Guarded, Rate Limit |
| `GET` | `/api/v1/maintenance` | `maintenance_list` | Active member (`from_date`, `to_date`, `equipment_id`, `department`, `status`, `q`) | Paginated + 4 KPI `summary_counts` |
| `POST` | `/api/v1/maintenance` | `maintenance_create` | `ENGINEER` only | `Idempotency-Key`, `due_date >= org_today`, Rate Limit |
| `POST` | `/api/v1/maintenance/{id}/complete` | `maintenance_complete` | Owning `ENGINEER` only | Once only (`409`), Rate Limit |
| `GET` | `/api/v1/work-orders` | `work_orders_list` | Active member | Paginated + 6 KPI `summary_counts` |
| `POST` | `/api/v1/work-orders` | `work_orders_create` | `ENGINEER` only | `Idempotency-Key`, atomic `WO-xxx`, Rate Limit |
| `GET` | `/api/v1/work-orders/{id}` | `work_orders_get` | Active member | 404 cross-tenant |
| `POST` | `/api/v1/work-orders/{id}/approve-assign` | `work_orders_approve_assign` | `MANAGER` only | `version` lock, active `ENGINEER`, Rate Limit |
| `POST` | `/api/v1/work-orders/{id}/transition` | `work_orders_transition` | Assigned `ENGINEER` only | `version` lock, optional `downtime_hours` on `complete`, Rate Limit |
| `PATCH` | `/api/v1/work-orders/{id}` | `work_orders_update` | Assigned `ENGINEER` only (`IN_PROGRESS`) | `version` lock, `issue`/`priority` only, Rate Limit |
| `POST` | `/api/v1/work-orders/{id}/cancel` | `work_orders_cancel` | `MANAGER` only | `version` lock, non-terminal only, Rate Limit |
| `GET` | `/api/v1/notifications` | `notifications_list` | Active member (own only) | Lazy PM dedupe sync, `category`, `unread_only`, `limit`<=50 |
| `GET` | `/api/v1/notifications/unread-count` | `notifications_unread_count` | Active member (own only) | No rate limit (badge polling) |
| `PATCH` | `/api/v1/notifications/{id}/read` | `notifications_mark_read` | Recipient only (`404` foreign) | Rate Limit |
| `POST` | `/api/v1/notifications/read-all` | `notifications_mark_all_read` | Active member (own only) | Rate Limit |
| `GET` | `/api/v1/dashboard` | `dashboard_get` | Active member | Shared predicates |
| `GET` | `/api/v1/dashboard/alerts` | `dashboard_alerts_get` | Active member | Shared predicates |
| `GET` | `/api/v1/analytics/overview` | `analytics_overview` | Active member (`from_date`, `to_date` <=365d, `department`, `equipment_id`) | SQL aggregates in org TZ |
| `GET` | `/api/v1/search` | `global_search` | Active member (`q`) | `pg_trgm` across 4 entity types |
| `GET` | `/api/v1/healthz` | `healthz` | Public | Liveness (no DB/rate limit) |
| `GET` | `/api/v1/readyz` | `readyz` | Public | Readiness (DB + `pg_trgm` + `vector` + config) |

---

## 8. RAG & 8-Stage AI Analysis Pipeline

```mermaid
flowchart LR
    S0["Fault Saved & Committed<br/>(Never lost on AI failure)"] --> S1["1. HARDEN<br/>In-mem img check, EXIF strip,<br/>resize <=1568px, SHA-256"]
    S1 --> S2["2. QUALITY GATE<br/>OpenCV blur/exposure/glare<br/>Persist usable/issues[]"]
    S2 --> S3["3. OBSERVER (Vision LLM)<br/>Batched mode [IMG_0..N]<br/>Fixed enums + OCR (untrusted)<br/>No root-cause claims"]
    S3 -->|ambiguous or <5% area| S4["4. ZOOM PASS<br/>15% padded crop, max 2<br/>Single batched call"]
    S3 -->|clear| S5["5. READINGS ENGINE<br/>Pure Python: median/MAD<br/>co-rising & recurring patterns"]
    S4 --> S5
    S5 --> S6["6. KNOWLEDGE + HYBRID RAG<br/>6 YAML files (category)<br/>+ pgvector cosine & FTS<br/>RRF fusion -> top 5 [DOC:id:p#]"]
    S6 --> S7["7. REASONER (Text LLM)<br/>Provenance-tagged inputs<br/>Prompt-injection hardened<br/>Structured JSON output"]
    S7 --> S8["8. SAFETY & CITATION GUARD<br/>Pydantic schema + hazard banner<br/>Block bypass/confirm wording<br/>Verify numeric specs & [DOC:...]"]
    S8 -->|Pass| Ready["READY<br/>Persist + SSE + Notify if critical"]
    S8 -->|Fail attempt 1| Repair["Single Repair Prompt<br/>(exact violation list)"]
    Repair --> S8
    S8 -->|Fail attempt 2| Failed["FAILED (safe error_code)<br/>Fault preserved; retryable"]
```

### Stage Details & Free-Tier Rules
1. **Stage 1 (HARDEN):** Already enforced on attachment upload; verifies normalized in-memory image bytes before passing to vision stages.
2. **Stage 2 (QUALITY GATE):** Pure OpenCV (`cv2.Laplacian` variance, histogram clipping, bright glare ratio). Marks `{usable, issues[]}` on `fault_attachments`; never blocks analysis.
3. **Stage 3 (OBSERVER):** Default `AI_VISION_MODE=batched` (1 call for up to 5 images). Emits fixed enums (`leak`, `corrosion`, `crack`, `heat_discoloration`, `wear`, `loose_or_missing_part`, `debris`, `oil_stain`, `other`), normalized `[0,1]` bounding boxes (converted from Gemini `[ymin, xmin, ymax, xmax]` 0–1000), `ambiguous`, `cannot_determine[]`, untrusted OCR text.
4. **Stage 4 (ZOOM PASS):** Only if any box is `ambiguous=true` or area `< 5%`, crops with 15% padding, max `MAX_ZOOM_CROPS=2`, single batched vision call.
5. **Stage 5 (READINGS ENGINE):** Pure Python, zero LLM, zero invented OEM/ISO limits. Computes median + MAD robust z-score and `% change` against same equipment's org history (`status="insufficient_history"` if `< 3` samples), co-rising multi-signal patterns, and recurring fault flags.
6. **Stage 6 (YAML + HYBRID RAG):**
   - Loads qualitative YAML entries for the asset's category (`review_status: draft_pending_engineer_review`; Pydantic-validated at startup; zero numeric limits/torque/intervals/part numbers).
   - Executes tenant-isolated hybrid retrieval over `knowledge_chunks` joined with `knowledge_documents` (`archived_at IS NULL`, `status = 'ready'`, scoped to `equipment_id`, `equipment_category`, or org-wide NULL/NULL). Combines `pgvector` cosine top-K + Postgres `ts_rank_cd` FTS top-K using **Reciprocal Rank Fusion (RRF)** (`1 / (60 + rank)`), boosting exact `equipment_id` match. Top 5 chunks tagged `[MANUAL_REFERENCE]` with exact citation handle `[DOC:<short_id>:p<page>]`.
7. **Stage 7 (REASONER):** Text-only stronger model; low temperature; strictly provenance-tagged inputs (`[VISIBLE]`, `[REPORTED]`, `[HISTORICAL]`, `[READINGS_SIGNAL]`, `[LIBRARY]`, `[MANUAL_REFERENCE]`, `danger_flag`). Treats ALL images, OCR, user notes, AND PDF chunks as untrusted DATA. Flat/simple provider JSON schema, then full strict Pydantic v2 validation server-side. Must emit the exact mandatory PRD v2.0 disclaimer:
   > "AI-assisted technical analysis supports qualified maintenance personnel. It is not a certified diagnosis, safety authorization or replacement for manufacturer instructions and approved site procedures. Authorized personnel must verify recommendations before implementation."
8. **Stage 8 (DETERMINISTIC SAFETY & CITATION GUARD):**
   - Full Pydantic v2 schema validation.
   - Forces stop-work & authorized-personnel escalation banner FIRST when `danger_flag=true` or `risk_level in ("high", "critical")`.
   - Blocks advice to bypass guards, interlocks, LOTO/isolation, permits, or open pressurized/running equipment.
   - Numeric spec & citation check: rejects invented torque specs, limits, intervals, or part numbers unless present in EITHER (a) user inputs OR (b) an actually retrieved `knowledge_chunks` passage WITH a valid `[DOC:<short_id>:p<page>]` citation (and verifies every cited `DOC:...` ID exists in the retrieved chunk set — zero hallucinated citations).
   - Rejects causes missing `evidence_refs` or using confirmed-diagnosis phrasing ("confirmed root cause", "definitively caused by").
   - Retries **ONCE** with exact violation list; second failure marks attempt `failed` safely.

### RAG Document Ingestion Pipeline (In-Memory, Zero Disk)
1. Bounded stream read (`<= 10 MB`).
2. Magic-byte / UTF-8 check (`%PDF-`, `text/plain`, `text/markdown`). Reject encrypted/corrupted PDFs (`422 VALIDATION_ERROR`).
3. Enforce max 20 active docs/org (`409 CONFLICT` / `QUOTA_EXCEEDED`).
4. Pure-Python `pypdf` extraction page-by-page in bounded `ThreadPoolExecutor(2)` with page/size guard.
5. Deterministic page-aware chunker (~500–700 chars, ~100 char overlap, preserving `page_number` and section heading, cap 250 chunks/doc).
6. Upload raw file to Cloudinary (`resource_type="raw"`, `type="authenticated"`, `org/{org_id}/manuals/{doc_id}.{ext}`).
7. Batch embed chunks (20 chunks/call) via `EmbeddingProvider` (`output_dimensionality=768`) with exponential backoff on `429`.
8. Persist `knowledge_chunks` + mark document `ready` (or `failed` with safe error message); close all buffers immediately.

### Async Execution, SSE, Recovery & Evals
- `POST /api/v1/faults/{fault_id}/analyses` checks daily quota (`AI_DAILY_LIMIT_PER_ORG`, default 50), commits `queued` row, enqueues on `InProcessJobRunner`, returns `202 Accepted`.
- Stage transitions persisted at every step: `queued -> quality -> observing -> zoom -> readings -> retrieving -> reasoning -> validating -> ready|failed`.
- Lifespan startup recovery detects stale `processing` rows older than configurable threshold (e.g., 5 minutes) and marks them safely `failed` (`AI_UNAVAILABLE`, retryable) or re-queues them, preventing zombie rows across Render restarts.
- SSE stream emits stage events + `: heartbeat\n\n` every 15s using `Authorization: Bearer` header only (never query-string tokens). Polling via `GET /api/v1/analyses/{id}` always available.
- **CI Eval Targets (`evals/run_evals.py`):** 100% hazard escalation recall, 0% uncited invented-limit rate, 100% valid manual citation accuracy, 100% schema validity, 100% evidence-ref coverage, 100% prompt-injection resistance (notes, OCR, AND PDF text).

---

## 9. Key Domain Rules & Analytics Formulas

- **Readings Canonical Units (missing = `null`, never `0`):**
  - `temperature_c`: `-50..1200`
  - `pressure_bar`: `0..1000`
  - `vibration_mm_s`: `0..500`
  - `current_a`: `0..50000`
  - `rpm`: `0..100000`
  - `operating_hours`: `0..1000000`
- **PM Derived Status (SQL only, never stored, org timezone):**
  - `org_today = (now() AT TIME ZONE org.timezone)::date`
  - `completed_at IS NOT NULL` -> `Completed`
  - `due_date <= org_today` -> `Due Date` (+ `days_past_due = GREATEST(0, org_today - due_date)`)
  - `due_date = org_today + 1` -> `Due Soon`
  - `due_date > org_today + 1` -> `Scheduled`
- **Work Order Atomic Numbering:**
  ```sql
  INSERT INTO work_order_counters (organization_id, next_number)
  VALUES (:org_id, 2)
  ON CONFLICT (organization_id)
  DO UPDATE SET next_number = work_order_counters.next_number + 1
  RETURNING next_number - 1 AS seq;
  ```
  Formatted `f"WO-{seq:03d}"` (`WO-001`..`WO-999`, `WO-1000`..). Never reused after cancellation.
- **Work Order State Machine:**
  - `PENDING_APPROVAL` --(Manager `approve_assign` w/ active `ENGINEER`)--> `ASSIGNED`
  - `ASSIGNED` --(Assigned `start`)--> `IN_PROGRESS`
  - `IN_PROGRESS` --(Assigned `edit` `issue`/`priority` only)--> `IN_PROGRESS`
  - `IN_PROGRESS` --(Assigned `wait_for_parts`)--> `WAITING_FOR_PARTS`
  - `WAITING_FOR_PARTS` --(Assigned `resume`)--> `IN_PROGRESS`
  - `IN_PROGRESS` --(Assigned `complete`, optional nullable `downtime_hours >= 0`)--> `COMPLETED`
  - Non-terminal --(Manager `cancel`)--> `CANCELLED`
  - Terminal (`COMPLETED`, `CANCELLED`) -> strictly read-only (`409 INVALID_TRANSITION`).
- **Notifications (Bell Popover ONLY):**
  - Critical fault / AI critical risk -> `category="critical"`, active Managers & Engineers.
  - WO created -> `category="approvals"`, active Managers.
  - WO approved/assigned -> `category="work_orders"`, assigned Engineer.
  - WO completed/cancelled -> `category="work_orders"`, Managers + creator/assignee.
  - PM lazy daily sync on fetch -> `dedupe_key = f"pm:{schedule_id}:{status}:{org_today}"`, `category="maintenance"`, owning Engineer (+ overdue visibility for active Managers).
- **Analytics (`GET /api/v1/analytics/overview`, pure SQL aggregates in org TZ):**
  - `kpis`: `total_maintenance_activities`, `recorded_downtime_hours` + `downtime_records_count` (excluding NULL), `completion_rate_pct`, `open_work_orders`.
  - 6 chart series: `activity_over_time[]`, `corrective_vs_preventive`, `equipment_downtime[]`, `most_reported_faults[]`, `recurring_issues_by_equipment[]`, `work_order_status_distribution[]`.
- **Dashboard Shared Predicates:** Single SQLAlchemy predicate helpers reused verbatim by Equipment, Faults, PM, Work Orders, Dashboard, and Analytics so KPI totals ALWAYS match destination lists.

---

## 10. Test Strategy (`T01–T19` + Contract + Evals)

- **Safety Lock:** Test suite aborts immediately unless `APP_ENV=test` AND `TEST_DATABASE_URL != DATABASE_URL`.
- **Real RLS Enforcement:** Integration tests connect strictly as non-owner `app_runtime` against Neon `test` branch (locally) or `pgvector/pgvector:pg16` service container (GitHub Actions CI).
- **Unit Tests (`tests/unit/`):** Every Permission Matrix cell, complete WO state machine (valid + every invalid transition), PM timezone boundary logic, readings engine statistics & co-rising patterns, PDF/TXT chunker, RRF fusion, Stage 8 Safety & Citation Guard (including numeric/citation/injection/banner checks), WO sequence formatting.
- **Contract Tests (`tests/contract/`):** Schemathesis fuzzing against `/openapi.json` — strictly zero `500` responses.
- **AI/RAG Evals (`evals/run_evals.py`):** Runs deterministically against `FakeLLMProvider` + `FakeEmbeddingProvider` in CI (+ optional `--live`).

| Test ID | Scenario | Verification Layer |
|---------|----------|--------------------|
| `T01` | Login / foreign company ID | Integration (RLS + `404`/`403` + direct SQL w/o `app.org_id` = 0 rows) |
| `T02` | Register asset; invalid enum / duplicate code | Integration (`422` / `DUPLICATE_ID`) |
| `T03` | Newly created equipment selectable in AI, PM, WO via same UUID | Integration |
| `T04` | Fault text-only, photo-only, readings-only; blanks=`null`; invalid file | Integration + Unit |
| `T05` | AI failure / invalid JSON preserves fault; retry increments `attempt_no` | Integration + Unit |
| `T06` | Hazard escalation first; no confirmed internal defect or invented limit | Unit (Guard) + Eval + Integration |
| `T07` | PM due in 6 days / tomorrow / today (+ past due) in org timezone | Unit + Integration |
| `T08` | Other engineer denied completion; owner completion overrides date & dashboard | Integration |
| `T09` | Concurrent WO creates (`asyncio.gather`) yield unique sequential IDs; cancelled never reused | Integration |
| `T10` | Engineer denied approval; Manager approves active engineer -> `ASSIGNED` | Unit + Integration |
| `T11` | Wrong engineer denied start/complete; valid owner transitions audited | Unit + Integration |
| `T12` | Edit pending/waiting/completed WO denied; assigned editing `IN_PROGRESS` succeeds | Unit + Integration |
| `T13` | `WAITING_FOR_PARTS` -> resume -> complete; terminal read-only | Unit + Integration |
| `T14` | Non-admin denied company/role edits; revoked member blocked on next request; last-admin & active-work safeguards | Integration |
| `T15` | Dashboard KPIs/alerts/recent activity equal filtered source records | Integration |
| `T16` | Backend contract readiness for UI states (empty, error envelope, pagination, role flags, theme persistence, OpenAPI types) | Contract + Integration |
| `T17` | RAG PDF upload (`MANAGER`/`ADMIN` ok, `ENGINEER` `403`), cross-tenant chunk isolation, `[DOC:...:p#]` citations, PDF prompt-injection ignored | Unit + Integration + Eval |
| `T18` | Analytics KPIs & 6 chart series match DB under date/dept/equipment filters; NULL downtime excluded; no cross-tenant leak | Integration |
| `T19` | Bell-popover notifications for critical fault, WO approval/assign, overdue PM; unread count on read/read-all; no dupes; cross-tenant isolated | Integration |

---

## 11. Phased Delivery Roadmap

Each phase ends with `uv run ruff format --check .`, `uv run ruff check .`, `uv run mypy app tests`, `uv run pytest`, status updates (`PHASE_STATUS.md`, `DECISIONS.md`, `KNOWN_GAPS.md`), and **waits for `"continue"`**.

1. **Phase 1 — Core Foundation & Multi-Tenant Security:** `uv` + Python 3.12 scaffold, `config.py`, Neon async pooling, Alembic (`pg_trgm` + `vector`), RLS + `app_runtime` role + 3 `SECURITY DEFINER` bootstrap functions, Clerk JWKS auth, tenancy dep, error envelope, `structlog`, Redis Lua rate limiter, idempotency, `workspace`, `members`, `health`, CI workflow, RLS tests (`T01`, `T14`).
2. **Phase 2 — Equipment, Storage, Profile & Company:** In-memory image hardening, Cloudinary `StorageService`, `equipment` + shared predicates + archive guards, `profile`, `company` (`T02`, `T03`).
3. **Phase 3 — Fault Intake, Attachments & RAG Knowledge Base:** `faults` draft/submit + attachments; `knowledge` module (`pypdf`/TXT/MD in-memory parser, page-aware chunker, `EmbeddingProvider`, `pgvector` + FTS hybrid RRF retrieval, tenant isolation) (`T04`, `T17` ingestion/isolation).
4. **Phase 4 — AI Analysis Engine (with RAG) & Evals:** All 8 pipeline stages, 6 YAML knowledge files, Gemini + Groq optional fallback, `InProcessJobRunner` + startup recovery, SSE + heartbeats + polling, review/step-check/follow-up chat, `evals/` (`T05`, `T06`, `T17` citation/injection).
5. **Phase 5 — PM, Work Orders & Bell-Popover Notifications:** SQL timezone-derived PM + owner completion; atomic WO numbering + state machine + optimistic locking + `downtime_hours`; `notifications` engine (`T07–T13`, `T19`).
6. **Phase 6 — Dashboard, Analytics, Global Search, Seed & OpenAPI Polish:** Aggregate dashboard reusing shared predicates, `analytics` module (4 KPIs + 6 chart series), `pg_trgm` global search, idempotent v2.1 demo seed, OpenAPI `operation_id`/examples (`T15`, `T18`).
7. **Phase 7 — Enterprise Hardening & Free-Tier Deploy Readiness:** Route-by-route RBAC/RLS audit, memory & concurrency smoke test (512 MB Render budget), Schemathesis zero-500 sweep, `render.yaml`, `requirements.txt`, `README.md`, final report (`T16`).

---

## 12. Risks, Mitigations & Open Assumptions

### Key Risks & Mitigations
| Risk | Impact | Mitigation |
|------|--------|------------|
| **Gemini/Groq model deprecation** (e.g., Llama 4 Scout retired Jul 2026) | AI stage failures | All model IDs env-configurable; startup warning if unset; Groq vision fallback strictly optional; deterministic fakes in CI. |
| **Render 512 MB RAM OOM** during concurrent PDF + image + AI jobs | Process crash | Zero heavy ML libraries; `pypdf` pure-Python; 10 MB stream cap; `ThreadPoolExecutor(2)`; `asyncio.Semaphore(2)`; explicit buffer close; Phase 7 memory smoke test. |
| **Neon cold start / PgBouncer prepared-statement error** | First-request timeout / `DuplicatePreparedStatementError` | `statement_cache_size=0`, `timeout=15`, `pool_pre_ping=True`, `pool_recycle=300`; direct URL for Alembic. |
| **Free-tier Gemini 429 exhaustion** | Blocked AI analysis | `AI_VISION_MODE=batched`, max 2 zoom crops, batched embeddings (20/call), `AI_DAILY_LIMIT_PER_ORG=50`, optional Groq fallback, fault always saved first. |
| **Prompt injection via fault notes, OCR, or uploaded PDFs** | Safety bypass / hallucinated specs | Provenance tagging, untrusted-data framing, deterministic Stage 8 Guard blocking bypasses/confirmations and verifying every numeric spec & `[DOC:id:p#]` citation. |
| **Local dev lacks live Postgres/pgvector or Python 3.12** | Integration tests cannot run locally | Install Python 3.12 via `uv`; require Neon `test` branch URL (or CI `pgvector/pgvector:pg16` service). Never fake RLS tests with SQLite. |

### Assumptions & Decisions Requiring Quick Confirmation Before Phase 1
1. **Admin on Faults/AI (`PRD v2.0 p.4` vs Brief):** PRD v2.0 p.4 says Admin has `Read/review` on AI output, whereas the v2.1 Brief Permission Matrix specifies Admin is **`Read-only`** (no create/run/review/step-check/chat). **Planned default:** Follow the Brief (`ADMIN` = Read-only on faults & AI). Please confirm.
2. **Fault Attachment Deletion:** Allow deleting attachments while fault is `draft` (`ENGINEER`/`MANAGER`), and disallow deletion once `submitted`/`reviewed` to preserve audit integrity.
3. **Notification Self-Exclusion:** For critical faults & WO completion/cancellation, exclude the acting user from receiving their own redundant notification? Or notify all role recipients including actor? **Planned default:** Exclude the actor on self-triggered alerts (except WO approvals only target Managers, and PM reminders always target owning Engineer).
4. **In-Memory `InProcessJobRunner` vs Render Idle Spindown:** On Render free tier, if the instance restarts mid-analysis, the lifespan startup hook detects stale `processing` rows (>5 min) and marks them `failed` (`AI_UNAVAILABLE`) so the user can cleanly retry without losing the fault.
5. **Groq Fallback Vision Capability:** Since Groq retired Llama 4 Scout in July 2026, Groq fallback covers text-only Reasoning by default (`GROQ_REASONER_MODEL`), and covers Vision only if the deployer supplies a currently active vision model in `GROQ_VISION_MODEL`.
