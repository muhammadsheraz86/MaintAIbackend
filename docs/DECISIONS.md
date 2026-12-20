# Architecture Decision Records (ADRs) — MaintAI v2.1

---

## ADR-001: Admin Read-Only on Faults and AI Diagnosis
- **Context:** PRD v2.0 p. 4 lists `ADMIN` as `Read/review` on AI output, whereas the v2.1 Engineering Brief Permission Matrix specifies `ADMIN` as strictly `Read-only` (no fault create/submit, run/retry AI, review, step-check, or chat).
- **Decision:** Follow the v2.1 Brief — `ADMIN` is strictly Read-only on faults and AI diagnosis.
- **Consequences:** Enforced in `policies.py` and integration tests starting in Phases 3–4. Confirmed during Phase 0 approval.

## ADR-002: Pre-Tenant Idempotency for `POST /api/v1/workspace/provision`
- **Context:** `idempotency_keys` enforces `organization_id NOT NULL` + `FORCE ROW LEVEL SECURITY`. Workspace provisioning occurs before any `organization_id` exists, so inserting into `idempotency_keys` would violate tenancy constraints.
- **Decision:** Added `workspace_provision_keys` (`FORCE ROW LEVEL SECURITY` with zero direct runtime policies, all privileges revoked from `app_runtime`) keyed by `(user_id, key)`. `fn_provision_workspace` (`SECURITY DEFINER`) checks and persists idempotency atomically inside the same transaction, returning `replayed: true` on matching SHA-256 hash or raising `ERRCODE 'P0409'` (`IDEMPOTENCY_CONFLICT`) on hash mismatch.
- **Consequences:** Zero RLS deadlock or bypass; safe concurrent retries before an org exists.

## ADR-003: Multi-Tenant `pgvector` HNSW Iterative Scan Under RLS (Phase 3)
- **Context:** Standard HNSW graph traversal combined with RLS post-filtering can starve smaller tenants of recall if most nearest neighbors belong to larger tenants.
- **Decision:** In Phase 3 hybrid RAG retrieval, execute `SET LOCAL hnsw.iterative_scan = relaxed_order` (when pgvector >= 0.8) alongside `SET LOCAL hnsw.ef_search = 100` inside the query transaction.
- **Consequences:** Consistent recall across small and large tenants under forced RLS.

## ADR-004: Minimal Clerk Backend API via `httpx.AsyncClient` + Local JWKS via `PyJWT`
- **Context:** The brief requires local TTL-cached JWKS verification (zero network calls per normal request, refresh on unknown `kid`) and minimal Backend API calls only for lazy first-time email verification and Admin invitations.
- **Decision:** Implemented `ClerkJWKSVerifier` directly using `pyjwt[crypto]` (RS256, `exp`, `nbf`, `iss`, `azp`, TTL cache + unknown-`kid` refresh) and `ClerkBackendClient` using `httpx.AsyncClient` against Clerk REST v1 endpoints. Avoids unnecessary heavy generated SDK surface and keeps Render RAM lean.
- **Consequences:** Smaller dependency footprint, deterministic async testing via `TokenVerifier` / `ClerkIdentityClient` protocols, and exact control over timeouts and key rotation.

## ADR-005: Groq Fallback Model Handling
- **Context:** Current Groq docs confirm `meta-llama/llama-4-scout-17b-16e-instruct` was retired on July 17, 2026.
- **Decision:** Keep all Gemini and Groq model IDs env-configurable. `GroqProvider` (Phase 4) falls back for text Reasoning by default when `GROQ_API_KEY` + `GROQ_REASONER_MODEL` are set, and covers Vision only when `GROQ_VISION_MODEL` is explicitly configured.
- **Consequences:** No hard-coded retired model IDs; resilient across provider model rotations.

## ADR-006: Fault Attachment Deletion & Notification Self-Exclusion
- **Context:** PRD v2.0/v2.1 did not explicitly state whether submitted fault attachments can be deleted or whether an acting user receives their own critical/WO notifications.
- **Decision:** Allow attachment deletion only while `fault.status == 'draft'` (blocked once `submitted`/`reviewed`); exclude the acting user from self-triggered alerts (WO approvals target Managers; PM reminders target owning Engineer).
- **Consequences:** Preserves audit integrity on submitted faults and avoids noisy self-alerts. Confirmed during Phase 0 approval.

## ADR-007: Stale `processing` AI Jobs Recovery
- **Context:** Render Free Native Python can spin down or restart mid-analysis, potentially leaving `ai_analyses` rows stuck in `processing`.
- **Decision:** In Phase 4 lifespan startup hook, mark `processing` rows older than 5 minutes as `failed` (`AI_UNAVAILABLE`) so engineers can safely retry without duplicating the fault.
- **Consequences:** No zombie jobs across Render restarts. Confirmed during Phase 0 approval.

## ADR-008: Re-Inviting a Previously Revoked Member
- **Context:** `fn_claim_pending_invites` uses `IF NOT EXISTS` on `organization_members` so an old invite or unreviewed email match never silently reactivates a previously revoked member.
- **Decision:** Keep `fn_claim_pending_invites` conservative (never silently un-revoke); any explicit reactivation flow will require a deliberate Admin action if needed later.
- **Consequences:** Prevents accidental security regressions when historical revocations exist.

## ADR-009: Cloudinary Short-Lived Signed URLs via `private_download_url`
- **Context:** Authenticated Cloudinary assets require signed URLs; CDN token-auth (`exp` on `cloudinary_url`) is a paid add-on on Cloudinary.
- **Decision:** Use `cloudinary.utils.private_download_url(..., type="authenticated", expires_at=now+900, attachment=False)` for 15-minute expiring signed URLs on images and raw documents, generated dynamically only after server authorization.
- **Consequences:** True 15-minute expiration on Cloudinary Free Tier with zero paid add-ons.

## ADR-010: Bounded `ThreadPoolExecutor(max_workers=2)` for Image & Storage Work
- **Context:** Render Free Native Python enforces a 512 MB RAM budget; unbounded thread pools running Pillow image decoding/resizing can spike memory and OOM-kill the worker.
- **Decision:** Share a single `ThreadPoolExecutor(max_workers=2)` on `app.state.cpu_executor` for Pillow hardening and synchronous Cloudinary SDK calls; explicitly `.close()` all Pillow images and `BytesIO` buffers in `finally` blocks.
- **Consequences:** Predictable peak memory and non-blocking async event loop.

## ADR-011: Atomic RAG Document Commit with Storage Rollback on Embedding Failure
- **Context:** Uploading a manual requires both Cloudinary raw storage upload and Gemini 768-d batch embeddings. Leaving `failed` rows with orphaned raw assets or broken chunks pollutes tenant doc quotas (`max 20/org`).
- **Decision:** Extract & chunk in memory first; upload raw file to Cloudinary; compute embeddings; only then commit `knowledge_documents` (`status='ready'`) and `knowledge_chunks` in one DB transaction. If embedding fails, delete the uploaded raw file best-effort and return `503 AI_UNAVAILABLE` so retries with `Idempotency-Key` stay clean.
- **Consequences:** Zero quota-consuming zombie documents on transient Gemini `429`/`503` outages.

## ADR-012: L2-Normalization of MRL-Truncated Gemini 768-d Vectors
- **Context:** `gemini-embedding-001` uses Matryoshka Representation Learning (MRL) when truncated via `output_dimensionality=768`; truncated vectors are not guaranteed unit-length.
- **Decision:** Apply `l2_normalize` on all returned vectors (and inside `FakeEmbeddingProvider`) before persisting to `vector(768)` and querying with `pgvector` cosine distance (`<=>`).
- **Consequences:** Consistent cosine similarity ordering and optimal HNSW index behavior.

## ADR-013: Cross-Org Stale Analysis Recovery via `SECURITY DEFINER` Function
- **Context:** Under `FORCE ROW LEVEL SECURITY` as `app_runtime`, lifespan startup recovery cannot scan `ai_analyses` across all organizations without setting `app.org_id`.
- **Decision:** Added migration `0002_stale_job_recovery_fn.py` defining `fn_recover_stale_analyses(p_stale_minutes integer)` owned by the migration role (`SET search_path = public, pg_temp`), executable by `app_runtime`, transitioning stuck `processing` rows older than 5 minutes to `failed` (`AI_UNAVAILABLE`).
- **Consequences:** Clean recovery from Render Free restarts without ever weakening RLS policies.

## ADR-014: Zero-Tuple EXIF Stripping via `Image.frombytes(..., oriented.tobytes())`
- **Context:** During Phase 7's `tracemalloc` memory smoke test, `list(oriented.get_flattened_data())` materialized millions of Python pixel tuples (~140.7 MB peak heap for 2000×1500 images under 2 concurrent jobs), putting unnecessary pressure on Render Free's 512 MB RAM ceiling.
- **Decision:** Rebuild metadata-stripped images directly from raw pixel buffers using `Image.frombytes(oriented.mode, oriented.size, oriented.tobytes())`.
- **Consequences:** Completely strips EXIF/XMP/ICC metadata while cutting Python heap usage by ~10–25× and eliminating tuple-allocation latency.

## ADR-015: RLS Flush/Refresh-Before-Commit & Pipeline Re-Bind Invariant
- **Context:** Live Neon PG 18.7 integration tests running as non-owner `NOBYPASSRLS` `app_runtime` revealed that transaction-local `set_config('app.org_id', ..., true)` resets immediately upon `session.commit()`. Subsequent `session.refresh(obj)` calls failed with `InvalidRequestError`, expired `onupdate=func.now()` `updated_at` reads failed with `MissingGreenlet`, follow-up queries after commit (e.g., WO history, fault attachments, notification counters) ran with empty `app.org_id`, and `pipeline/engine.py` `_set_stage()` triggered `StaleDataError` between pipeline stages.
- **Decision:** Enforce a strict repository/service invariant across all tenant-scoped services: perform all `flush()`, `refresh()`, and related `SELECT` reads and materialize the Pydantic response **before** `await session.commit()`, then return the materialized response. In `app/pipeline/engine.py`, `_set_stage()` immediately re-binds `bind_tenant_rls(session, org_id)` after committing non-terminal intermediate stages.
- **Consequences:** Eliminates all post-commit RLS visibility, `MissingGreenlet`, and `StaleDataError` failures while keeping `app.org_id` strictly transaction-local. Verified live against Neon PG 18.7 `test` branch (all 8 RLS integration suites green).
