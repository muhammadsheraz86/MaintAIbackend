# Phase Status — MaintAI v2.1 Backend

| Phase | Name | Status | Verification |
|-------|------|--------|--------------|
| 0 | Architecture Plan (`docs/PLAN.md`) | Approved | Complete |
| 1 | Core Foundation & Multi-Tenant Security | Complete | Ruff/mypy/18 unit tests green (0 warnings); RLS tests pending `TEST_DATABASE_URL`/CI |
| 2 | Equipment, Storage, Profile & Company | Complete | Ruff/mypy/30 unit tests green (0 warnings); RLS test pending `TEST_DATABASE_URL`/CI |
| 3 | Fault Intake, Attachments & RAG Knowledge Base | Complete | Ruff/mypy/42 unit tests green (0 warnings); RLS tests pending `TEST_DATABASE_URL`/CI |
| 4 | AI Analysis Engine (with RAG) & Evals | Complete | Ruff/mypy/56 unit tests + evals green (0 warnings); RLS tests pending `TEST_DATABASE_URL`/CI |
| 5 | PM, Work Orders & Bell-Popover Notifications | Complete | Ruff/mypy/62 unit tests + evals green (0 warnings); RLS tests pending `TEST_DATABASE_URL`/CI |
| 6 | Dashboard, Analytics, Global Search, Seed & OpenAPI | Complete | Ruff/mypy/64 unit tests + evals green (0 warnings); RLS tests pending `TEST_DATABASE_URL`/CI |
| 7 | Enterprise Hardening & Free-Tier Deploy Readiness | Complete | Ruff/mypy (0 issues); 77/77 pytest (69 unit/security/memory/contract + 8 live Neon PG 18.7 FORCE RLS integration tests) green; OpenAPI export + `requirements.txt` green |
| Live | Live Cloud Verification (`.env`, Neon, Clerk, Gemini, Cloudinary) | Complete | ALL PASS: `.env`, Alembic `dev`+`test` (`0002` head), `seed_demo.py` (idempotent), 77/77 pytest (69 unit/contract + 8 live Neon PG 18.7 FORCE RLS), FastAPI `/healthz`/`/readyz`/`/docs`/`/openapi.json`, Clerk JWKS+API, Gemini (observer, reasoner, 768-d embedding), and Cloudinary (ping + authenticated image & raw round-trips) |

## Phase 1 Deliverables
- Scaffold: `.python-version` (`3.12`), `pyproject.toml`, `uv.lock`, `.env.example`, `.gitignore`, `alembic.ini`, `scripts/setup_db_role.sql`, `.github/workflows/ci.yml`.
- Core: `app/core/config.py`, `db.py`, `errors.py`, `clock.py`, `logging.py`, `rate_limit.py`, `auth.py`, `idempotency.py`, `tenancy.py`.
- Schema & RLS: `app/models/core.py`, `app/models/domain.py`, `migrations/env.py`, `migrations/versions/0001_initial_schema.py` (all 18 tables + `workspace_provision_keys`, `pg_trgm`, `vector(768)` HNSW cosine + `tsvector` GIN, composite FKs, `ENABLE/FORCE RLS`, append-only `activity_logs`, 3 `SECURITY DEFINER` bootstrap functions including pre-tenant idempotency).
- Modules: `health`, `workspace`, `members`, plus `app/main.py`.
- Tests: `tests/fakes.py`, 5 unit test modules, safety-locked `tests/integration/conftest.py`, `tests/integration/test_rls_and_phase1.py` (`T01`, `T14`).

## Phase 2 Deliverables
- Dependencies: `pillow==13.0.0`, `cloudinary==1.48.0`.
- Platform: `app/platform/image_ops.py` (10 MB bounded stream read, magic-byte check, `MAX_IMAGE_PIXELS`, EXIF transpose/strip, resize <=1568 px, explicit `.close()`), `app/platform/storage.py` (`StorageService` Protocol + `CloudinaryStorage` with `type="authenticated"`, 15m `private_download_url`, bounded `ThreadPoolExecutor(max_workers=2)`).
- Modules: `profile`, `company`, `equipment` (including shared SQLAlchemy filter predicates, 5 KPI counts, `require_active_equipment`, case-insensitive `DUPLICATE_ID`, archive dependency guard).
- Tests: `FakeStorage`, `test_image_ops.py`, `test_equipment_policies.py`, `test_api_phase2_smoke.py`, and `tests/integration/test_phase2_equipment_profile_company.py` (`T02`, `T03`).

## Phase 3 Deliverables
- Dependencies: `pypdf==7.4.2`, `google-genai==3.12.0`.
- Platform: `app/platform/doc_ops.py` (in-memory PDF/TXT/MD extractor rejecting encrypted/corrupt/binary/textless PDFs, page-aware paragraph chunker preserving headings, <=250 chunks/doc), `app/platform/embeddings.py` (`EmbeddingProvider` Protocol + `GeminiEmbeddingProvider` 768-d MRL batched w/ L2 normalization & 429 retry).
- Modules: `faults` (draft/submit, canonical readings preserving `null`, max 5 hardened images w/ SHA-256 dedupe, draft-only edits/deletes, `ADMIN` read-only, shared `build_critical_fault_predicate`), `knowledge` (`MANAGER`/`ADMIN` upload & archive, max 20 active docs/org, atomic commit with storage rollback, `pgvector` HNSW `ef_search=100` + `iterative_scan=relaxed_order` when supported + Postgres FTS + pure `reciprocal_rank_fusion` with exact-asset boost and `DOC:<8hex>:p<page>` citation handles).
- Tests: `FakeEmbeddingProvider`, `test_doc_ops_and_rrf.py`, `test_faults_and_knowledge_policies.py`, and `tests/integration/test_phase3_faults_and_rag.py` (`T04`, `T17`).

## Phase 4 Deliverables
- Dependencies: `opencv-python-headless==5.1.0.95`, `numpy==2.5.5`, `groq==1.7.0`, `pyyaml` (explicit), `types-pyyaml`.
- Platform: `app/platform/image_quality.py` (OpenCV blur/exposure/glare gate + padded region crop), `app/platform/llm.py` (`LLMProvider` Protocol, `GeminiProvider`, opt-in `GroqProvider` fallback per ADR-005, `FallbackLLMProvider`), `app/platform/jobs.py` (`InProcessJobRunner` with `asyncio.Semaphore(2)` & SSE pub/sub), `StorageService.download_bytes`.
- Migration: `migrations/versions/0002_stale_job_recovery_fn.py` (`SECURITY DEFINER fn_recover_stale_analyses` for Render restart recovery under forced RLS).
- Pipeline: `app/pipeline/contracts.py`, `readings.py` (pure-Python median/MAD + co-rising patterns), `knowledge/loader.py` + 6 qualitative YAML files (`draft_pending_engineer_review`), `prompts/registry.py` (`v2.1.0` provenance-tagged), `guard.py` (Stage 8 safety, grounding, numeric-spec & `[DOC:...:p#]` citation validator + chat guard), `engine.py` (all 8 stages + single repair retry + startup recovery).
- Module: `app/modules/analyses/` (`analyses_run` 202, `analyses_get`, `analyses_stream` SSE w/ 15s heartbeats, `analyses_review`, `analyses_update_step`, `analyses_messages_list`, `analyses_messages_create`).
- Evals & Tests: `evals/fixtures/cases.json`, `evals/run_evals.py` (added to CI), `FakeLLMProvider`, `test_pipeline_readings_and_guard.py`, `test_image_quality_and_analyses.py`, `tests/integration/test_phase4_analyses_and_sse.py` (`T05`, `T06`).

## Phase 5 Deliverables
- Modules: `notifications` (top-bar bell popover ONLY: `notifications_list`, `notifications_unread_count`, `notifications_mark_read`, `notifications_mark_all_read`, transactional triggers for critical faults, AI critical risk, WO approval/assignment/completion/cancel, and deduped daily PM reminder sync), `maintenance` (two-field create, SQL timezone-derived `Scheduled`/`Due Soon`/`Due Date`+`days_past_due`/`Completed`, owner-only single completion), `work_orders` (three-field create + optional `source_fault_id`, atomic `work_order_counters` `WO-xxx`, Manager-only approve/assign/cancel, exhaustive table-driven state machine, optimistic `version` locking, optional nullable `downtime_hours` on `complete`).
- Critical alert triggers wired into `faults/service.py` and `pipeline/engine.py`.
- Tests: `test_pm_and_wo_state_machine.py` (exhaustive state machine + anti-scope-creep + OpenAPI) and `tests/integration/test_phase5_pm_wo_notifications.py` (`T07`–`T13`, `T19`, concurrent WO numbering, archive dependency blocking).

## Phase 6 Deliverables
- Modules: `dashboard` (`dashboard_get`, `dashboard_alerts_get` reusing shared Equipment/Fault/PM/WO SQL predicates + role-gated quick actions), `analytics` (`analytics_overview`: 4 KPIs + 6 chart datasets strictly in org TZ, NULL downtime excluded), `search` (`global_search`: `pg_trgm`/`ILIKE` across equipment, faults, work orders, and manuals).
- Seed: `scripts/seed_demo.py` (idempotent `"Atlas Process Industries"`, `Asia/Karachi`, 6 assets, 6 demo accounts w/ env overrides, 2 pre-chunked SOP manuals, relative-date faults + ready AI analysis, PM across all 4 derived statuses, `WO-001`..`WO-006` w/ `downtime_hours` + counter=7, `activity_logs`, initial bell-popover notifications).
- Tests: `test_phase6_analytics_and_openapi.py` (asserts all 56 unique `operation_id`s across the entire v2.1 API surface) and `tests/integration/test_phase6_dashboard_analytics_search.py` (`T15`, `T18`, cross-tenant isolation, NULL downtime).

## Phase 7 Deliverables
- Deployment & Export: `render.yaml` (Render Free Native Python, `plan: free`, `healthCheckPath: /healthz`), `requirements.txt` (`uv export --frozen --no-dev --no-hashes`), `scripts/export_openapi.py`, generated `openapi.json` (OpenAPI 3.1.0, 56 operations), complete cross-platform `README.md` (with no-credit-card demo tunnel guide).
- Hardening & Tests: `tests/unit/test_security_and_rbac_audit.py` (route-by-route auth/tenancy, unique `operation_id`, no query-string tokens, zero Docker, zero forbidden deps/TODOs), `tests/unit/test_memory_smoke.py` (concurrent image+OpenCV+doc+embedding `tracemalloc` check; triggered ADR-014 `Image.frombytes` optimization cutting EXIF-strip RAM ~25x!), `tests/contract/test_openapi_contract.py` (Schemathesis OpenAPI 3.1.0 + zero-500 sweep).
- CI: Added deterministic evals and OpenAPI export verification to `.github/workflows/ci.yml`.
