# Known Gaps & Deferred Items — MaintAI v2.1

| ID | Phase | Description | Status |
|----|-------|-------------|--------|
| GAP-001 | Phases 1–7 | All 8 live PostgreSQL RLS integration tests (`T01`–`T15`, `T17`–`T19`, concurrent WO numbering, archive/revoke safeguards, and cross-tenant vector/notification isolation) executed and passed live against Neon PG 18.7 `test` branch as non-owner `NOBYPASSRLS` `app_runtime` (after ADR-015 fix). | Closed |
| GAP-002 | Phase 5 | Active-PM blocking of `equipment.archive` verified live in `test_phase5_pm_wo_notifications.py` against Neon PG 18.7 `test` branch. | Closed |
| GAP-003 | Phase 7 | Complete — all 15 feature modules, 8-stage AI+RAG pipeline, evals, seed, `render.yaml`, `requirements.txt`, `openapi.json`, and `README.md` are delivered. | Closed |
| GAP-004 | Phase 1 | `get_current_user` calls `fn_claim_pending_invites` on every authenticated request for existing users to catch newly issued invites to an already-verified email. Under high read traffic this adds 1 fast indexed query; revisit if profiling warrants short-circuiting. | Low priority optimization |
| GAP-005 | Live Verification | `CLOUDINARY_URL` cloud_name fixed in local `.env` (missing trailing digit); live ping, authenticated image upload/signed download/delete, and authenticated raw doc upload/signed download/delete all PASS. | Closed |
