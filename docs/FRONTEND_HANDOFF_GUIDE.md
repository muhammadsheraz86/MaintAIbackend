# MaintAI v2.1 — Frontend Integration & Handoff Guide

> **Purpose:** Give this single file (alongside `openapi.json`) to Cursor, Claude Code, or any frontend engineer building the MaintAI web app. Every endpoint, field name, enum value, header, error code, and workflow rule below matches the **live, CI-verified FastAPI backend** (`OpenAPI 3.1.0`, **56 operations**). Do not invent routes, roles, or fields outside this contract.

---

## 1. Quick Start & Repository References

- **Backend Repo:** `https://github.com/muhammadsheraz86/MaintAIbackend.git`
- **Local Dev Base URL:** `http://localhost:8000`
- **API Prefix:** `/api/v1` (public health probes also mounted at root `/healthz` and `/readyz`)
- **Swagger UI (dev only):** `http://localhost:8000/api/v1/docs`
- **OpenAPI Spec:** `openapi.json` (in backend repo root, or live at `GET /api/v1/openapi.json`)
- **Generate Typed TS Client:**
  ```bash
  npx openapi-typescript ./openapi.json -o ./src/api/schema.d.ts
  ```
- **Local Backend Start Command:**
  ```powershell
  uv run uvicorn app.main:app --reload --port 8000
  ```

### Strict Anti-Scope-Creep Rules (Do NOT Build These UI Pages or Fields)
- **NO** standalone Notifications page — notifications live **only** in the **top-bar bell-icon popover**.
- **NO** PDF Report Centre or standalone Maintenance History page.
- **NO** Technician or Viewer roles — **only** `ENGINEER`, `MANAGER`, `ADMIN`.
- **NO** Equipment `manufacturer`, `model`, `serial_number`, `location`, or `specifications` fields.
- **NO** PM `recurrence`/`frequency`, checklists, parts replaced, or technician notes fields.
- **NO** Work Order `due_date`, `planned_start`, tools/materials, `"Open"` status, `"Critical"` priority, or `"Request Changes"` button. (Only optional nullable `downtime_hours` when completing a Work Order.)
- **AI Safety Principle (Mandatory UX):** AI outputs **only suggest**. Never label AI output as a "confirmed root cause" or display fake confidence percentages. Always display the exact backend-supplied `structured_result.disclaimer` and show a prominent **STOP WORK / ESCALATE** banner whenever `danger_flag === true` or `risk_level` is `"high"` or `"critical"`.

---

## 2. Authentication, Multi-Tenancy & Headers

### Auth Provider: Clerk
- The backend verifies Clerk **RS256 Bearer JWTs** locally via cached JWKS (`exp`, `nbf`, `iss`, `azp`).
- Send this header on **every** `/api/v1/*` request (except `/healthz` and `/readyz`):
  ```http
  Authorization: Bearer <clerk_session_jwt>
  ```
- **Do NOT put tokens in query strings** — SSE streaming (`/analyses/{id}/stream`) also requires the `Authorization: Bearer` header (use `fetch` streaming, **not** native `EventSource`).
- **CORS Allowed Headers:** `Authorization`, `Content-Type`, `X-Organization-Id`, `Idempotency-Key`, `X-Request-ID`
- **CORS Exposed Headers:** `X-Request-ID`, `Retry-After`
- When deploying frontend to a live origin, backend env vars `CORS_ORIGINS`, `FRONTEND_URL`, and `CLERK_AUTHORIZED_PARTIES` must include that exact frontend origin.

### First-Time User Onboarding & Workspace Selection
1. Call `GET /api/v1/profile` after Clerk sign-in.
   - If the user was **invited** by an Admin (matching verified Clerk primary email), the backend **automatically activates** their membership on first authenticated request!
   - If the user has **0 active orgs**, backend returns `403 ACCESS_DENIED` (`"No active organization membership found"`). Show the **Create Workspace** onboarding screen calling `POST /api/v1/workspace/provision` (makes them first `ADMIN`).
   - If the user belongs to **multiple active orgs**, omitting `X-Organization-Id` returns `400 VALIDATION_ERROR`. Store the selected org ID in app state and pass:
     ```http
     X-Organization-Id: <active_organization_uuid>
     ```
   - If the user has **exactly 1 active org**, `X-Organization-Id` is optional (backend auto-selects it).
2. **Revoked Members:** Active membership is re-verified on **every** request. A revoked user immediately gets `403 ACCESS_DENIED` even with an unexpired Clerk token — handle cleanly by showing an access-revoked state.

### Idempotency & Optimistic Locking
- **`Idempotency-Key`** (optional but strongly recommended on `POST` creates, invites, RAG uploads, and AI runs/retries): up to 128 chars (use `crypto.randomUUID()` per user action).
  - Same key + same body → replays saved response (`200 OK`).
  - Same key + different body → `409 CONFLICT`.
- **Optimistic Locking (`version`):** Every Work Order mutation (`approve-assign`, `transition`, `PATCH`, `cancel`) requires the current integer `version` from the fetched Work Order. A stale `version` returns `409 CONFLICT` with `details.current_version` — prompt user to refresh.

---

## 3. Standard Error Envelope

Every `4xx`/`5xx` response returns JSON + `X-Request-ID` header:

```json
{
  "code": "VALIDATION_ERROR",
  "message": "Request validation failed",
  "request_id": "550e8400-e29b-41d4-a716-446655440000",
  "field_errors": [
    { "field": "due_date", "message": "Due date cannot be in the past" }
  ],
  "details": null
}
```

| Error `code` | Typical HTTP | Frontend Handling |
|--------------|-------------|-------------------|
| `AUTH_REQUIRED` | 401 | Redirect / re-authenticate with Clerk |
| `ACCESS_DENIED` | 403 | Show permission denied (or workspace onboarding if 0 orgs) |
| `VALIDATION_ERROR` | 400 / 422 | Map `field_errors[]` inline to form fields |
| `NOT_FOUND` | 404 | Resource missing or belongs to another org (zero leakage) |
| `CONFLICT` | 409 | Show conflict toast; inspect `details` (e.g. blocking PM/WO IDs on archive/revoke, stale `version`) |
| `INVALID_TRANSITION` | 409 | Refresh record state; action not valid in current status |
| `DUPLICATE_ID` | 409 | Highlight duplicate field (e.g. `equipment_code`, attachment SHA-256, active manual SHA-256) |
| `UPLOAD_FAILED` | 400 / 413 / 502 / 503 | Show file size/type/storage message (`<= 10 MB`) |
| `RATE_LIMITED` | 429 | Disable button briefly using `Retry-After` header |
| `QUOTA_EXCEEDED` | 429 | Show daily org AI limit or max 20 manuals message |
| `AI_UNAVAILABLE` | 503 | Show retry option — fault report is always safely persisted |

---

## 4. Role & Permission Matrix

Use `profile.active_role` (and `dashboard.quick_actions`) to hide/disable unavailable actions. **Backend enforces all rules authoritatively.**

| Feature / Action | `ENGINEER` | `MANAGER` | `ADMIN` |
|------------------|:----------:|:---------:|:-------:|
| View Dashboard, Analytics, Equipment, Faults, PM, WOs, Manuals, Search | Yes | Yes | Yes |
| Bell-popover Notifications (own only: list / unread count / mark read) | Yes | Yes | Yes |
| Register / edit Equipment & upload photo | Yes | Yes | Yes |
| Archive Equipment (blocked if active PM or open WO exists) | No | Yes | Yes |
| Upload / archive Technical Manuals (RAG Knowledge Base) | No | Yes | Yes |
| Create / save draft / edit draft / submit Fault, upload/delete draft photos | Yes | Yes | **Read-only** |
| Run / retry AI analysis, review AI, check steps, follow-up AI chat | Yes | Yes | **Read-only** |
| Create PM inspection (always assigned to self) | Yes | No | No |
| Complete PM inspection | **Own only** | No | No |
| Create Work Order | Yes | No | No |
| Approve & Assign Work Order (to active `ENGINEER`) | No | **Yes only** | No |
| Start / Wait-for-Parts / Resume / Complete WO (+ optional `downtime_hours`) | **Assigned only** | No | No |
| Edit WO (`issue` / `priority` only, while `IN_PROGRESS`) | **Assigned only** | No | No |
| Cancel non-terminal Work Order | No | **Yes only** | No |
| Edit own profile, avatar, theme | Yes | Yes | Yes |
| Edit company settings, logo, timezone; invite/change-role/revoke members; view access logs | No | No | **Yes only** |

> **Important:** `ADMIN` is **never** an approver, manager, or substitute engineer.

---

## 5. Canonical Enums & Reading Units

Use these exact string values (case-sensitive):

- **`MemberRole`:** `ENGINEER` | `MANAGER` | `ADMIN`
- **`MemberStatus`:** `active` | `revoked`
- **`InviteStatus`:** `pending` | `accepted` | `revoked` | `expired`
- **`ThemePreference`:** `light` | `dark` | `system`
- **`Department`:** `Utilities` | `Production` | `Process` | `Steam Plant`
- **`EquipmentCategory`:** `Centrifugal Pump` | `Electric Motor` | `Compressor` | `Heat Exchanger` | `Gearbox` | `Boiler`
- **`OperatingStatus`:** `Operational` | `Under Maintenance` | `Inspection Required` | `Critical`
- **`KnowledgeDocumentStatus`:** `processing` | `ready` | `failed`
- **`FaultStatus`:** `draft` | `submitted` | `reviewed`
- **`AnalysisMode`:** `standard` | `thorough`
- **`AnalysisStatus`:** `queued` | `processing` | `ready` | `failed`
- **`AnalysisStage`:** `queued` | `quality` | `observing` | `zoom` | `readings` | `retrieving` | `reasoning` | `validating` | `ready` | `failed`
- **`PMDerivedStatus`** (server-computed in org timezone, never stored): `Scheduled` | `Due Soon` | `Due Date` | `Completed`
- **`WorkOrderPriority`:** `High` | `Medium` | `Low`
- **`WorkOrderStatus`:** `PENDING_APPROVAL` | `ASSIGNED` | `IN_PROGRESS` | `WAITING_FOR_PARTS` | `COMPLETED` | `CANCELLED`
- **`WOAction`:** `start` | `wait_for_parts` | `resume` | `complete`
- **`NotificationCategory`:** `critical` | `maintenance` | `work_orders` | `approvals` (filter param also accepts `all`, `unread`)
- **`NotificationSeverity`:** `info` | `warning` | `critical`
- **`NotificationEntityType`:** `fault` | `work_order` | `maintenance`

### Canonical Fault Operating Readings (`parameters`)
**Missing values MUST be sent as `null` — NEVER `0`!**

| Field | Unit | Allowed Range |
|-------|------|---------------|
| `temperature_c` | `°C` | `-50` .. `1200` |
| `pressure_bar` | `bar` | `0` .. `1000` |
| `vibration_mm_s` | `mm/s RMS` | `0` .. `500` |
| `current_a` | `A` | `0` .. `50000` |
| `rpm` | `RPM` | `0` .. `100000` |
| `operating_hours` | `h` | `0` .. `1000000` |

---

## 6. Complete API Reference (56 Operations)

All paths below are relative to base URL (e.g. `http://localhost:8000`). `*` marks required query params.

### Health (Public, No Rate Limit)
| Method | Path | `operation_id` | Notes |
|--------|------|----------------|-------|
| `GET` | `/healthz` or `/api/v1/healthz` | `healthz` | Liveness `{ status: "ok" }` |
| `GET` | `/readyz` or `/api/v1/readyz` | `readyz` | Checks DB, `pg_trgm`, `pgvector`, Clerk config |

### Workspace, Profile, Company & Members
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `POST` | `/api/v1/workspace/provision` | `workspace_provision` | JSON: `{ name*, industry*, timezone }` | Verified Clerk user (pre-tenant) |
| `GET` | `/api/v1/profile` | `profile_get` | — | Active member |
| `PATCH` | `/api/v1/profile` | `profile_update` | JSON: `{ full_name?, designation?, theme? }` | Own only |
| `POST` | `/api/v1/profile/avatar` | `profile_upload_avatar` | `multipart/form-data`: `file*` | Own only |
| `GET` | `/api/v1/company` | `company_get` | — | Active member |
| `PATCH` | `/api/v1/company` | `company_update` | JSON: `{ name?, industry?, timezone? }` | `ADMIN` only |
| `POST` | `/api/v1/company/logo` | `company_upload_logo` | `multipart/form-data`: `file*` | `ADMIN` only |
| `GET` | `/api/v1/members` | `members_list` | `?role&status&q&limit&offset` | Active member |
| `POST` | `/api/v1/members/invite` | `members_invite` | JSON: `{ full_name*, email*, role* }` | `ADMIN` only |
| `PATCH` | `/api/v1/members/{member_id}/role` | `members_change_role` | JSON: `{ role* }` | `ADMIN` only |
| `POST` | `/api/v1/members/{member_id}/revoke` | `members_revoke` | — | `ADMIN` only |
| `GET` | `/api/v1/members/activity` | `members_activity_list` | `?limit&offset` | `ADMIN` only |

### Equipment Register
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `GET` | `/api/v1/equipment` | `equipment_list` | `?include_archived&archived_only&category&department&status&q&limit&offset` | All |
| `POST` | `/api/v1/equipment` | `equipment_create` | JSON: `{ equipment_code*, name*, category*, department*, operating_status?, installation_date? }` | All |
| `GET` | `/api/v1/equipment/{equipment_id}` | `equipment_get` | — | All |
| `PATCH` | `/api/v1/equipment/{equipment_id}` | `equipment_update` | JSON: partial create fields | All |
| `POST` | `/api/v1/equipment/{equipment_id}/archive` | `equipment_archive` | — | `MANAGER`/`ADMIN` |
| `POST` | `/api/v1/equipment/{equipment_id}/photo` | `equipment_upload_photo` | `multipart/form-data`: `file*` | All |

*`equipment_list` returns `{ items, total, limit, offset, summary_counts: { total, operational, under_maintenance, inspection_required, critical } }` (counts exclude archived).*

### Technical Knowledge Base (RAG Manuals)
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `GET` | `/api/v1/knowledge/documents` | `knowledge_documents_list` | `?equipment_id&equipment_category&include_archived&q&limit&offset` | All |
| `POST` | `/api/v1/knowledge/documents` | `knowledge_documents_upload` | `multipart/form-data`: `title*`, `file*` (PDF/TXT/MD), `equipment_id?`, `equipment_category?` | `MANAGER`/`ADMIN` |
| `GET` | `/api/v1/knowledge/documents/{document_id}` | `knowledge_documents_get` | — | All |
| `POST` | `/api/v1/knowledge/documents/{document_id}/archive` | `knowledge_documents_archive` | — | `MANAGER`/`ADMIN` |
| `GET` | `/api/v1/knowledge/search` | `knowledge_search` | `?q*&equipment_id&equipment_category&top_n` | All |

*Limits: max 10 MB per doc, max 20 active docs/org (`active_count` / `max_docs_per_org` returned in list), max 250 chunks/doc. If both `equipment_id` and `equipment_category` are provided, they must match.*

### Fault Intake & Attachments
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `GET` | `/api/v1/faults` | `faults_list` | `?equipment_id&status&critical_only&q&limit&offset` | All |
| `POST` | `/api/v1/faults` | `faults_create` | JSON: `{ equipment_id*, symptoms?, parameters?, observed_at?, prior_notes?, danger_flag?, submit? }` | `ENGINEER`/`MANAGER` |
| `GET` | `/api/v1/faults/{fault_id}` | `faults_get` | — | All |
| `PATCH` | `/api/v1/faults/{fault_id}` | `faults_update` | JSON: partial draft fields + `submit?` | `ENGINEER`/`MANAGER` |
| `POST` | `/api/v1/faults/{fault_id}/attachments` | `faults_upload_attachment` | `multipart/form-data`: `file*` (JPG/PNG/WEBP, max 5/fault, draft only) | `ENGINEER`/`MANAGER` |
| `DELETE` | `/api/v1/faults/{fault_id}/attachments/{attachment_id}` | `faults_delete_attachment` | — (draft only) | `ENGINEER`/`MANAGER` |

*Submitting requires ≥1 of: non-blank `symptoms`, ≥1 non-null reading, or ≥1 uploaded image. Save as `draft` first if uploading images!*

### AI Analysis, SSE Stream, Review & Follow-Up Chat
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `POST` | `/api/v1/faults/{fault_id}/analyses` | `analyses_run` | JSON: `{ mode?: "standard" \| "thorough" }` → **`202 Accepted`** | `ENGINEER`/`MANAGER` |
| `GET` | `/api/v1/analyses/{analysis_id}` | `analyses_get` | — (polling fallback) | All |
| `GET` | `/api/v1/analyses/{analysis_id}/stream` | `analyses_stream` | **SSE** (`Authorization: Bearer` header, 15s `: heartbeat`) | All |
| `POST` | `/api/v1/analyses/{analysis_id}/review` | `analyses_review` | JSON: `{ review_note?, verified_finding?, verified_evidence? }` | `ENGINEER`/`MANAGER` |
| `PATCH` | `/api/v1/analyses/{analysis_id}/steps/{step_index}` | `analyses_update_step` | JSON: `{ checked*, note? }` (`step_index` is 1-based!) | `ENGINEER`/`MANAGER` |
| `GET` | `/api/v1/analyses/{analysis_id}/messages` | `analyses_messages_list` | `?limit&offset` | All |
| `POST` | `/api/v1/analyses/{analysis_id}/messages` | `analyses_messages_create` | JSON: `{ content* }` | `ENGINEER`/`MANAGER` |

*Review rule: if `verified_finding` is provided, `verified_evidence` is **required**. Retrying AI creates `attempt_no + 1` on the same `fault_id` without losing the fault.*

### Preventive Maintenance (PM)
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `GET` | `/api/v1/maintenance` | `maintenance_list` | `?from_date&to_date&equipment_id&department&status&q&limit&offset` | All |
| `POST` | `/api/v1/maintenance` | `maintenance_create` | JSON: `{ equipment_id*, due_date* }` (`>= org_today`) | `ENGINEER` only |
| `POST` | `/api/v1/maintenance/{schedule_id}/complete` | `maintenance_complete` | — | Owning `ENGINEER` only |

*`maintenance_list` returns `{ items, total, limit, offset, summary_counts: { scheduled, due_soon, due_date, completed } }`. Each item includes server-derived `status` and `days_past_due`.*

### Work Orders
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `GET` | `/api/v1/work-orders` | `work_orders_list` | `?equipment_id&priority&status&open_only&assignee_id&q&limit&offset` | All |
| `POST` | `/api/v1/work-orders` | `work_orders_create` | JSON: `{ equipment_id*, priority*, issue*, source_fault_id? }` | `ENGINEER` only |
| `GET` | `/api/v1/work-orders/{work_order_id}` | `work_orders_get` | — (includes `history[]`) | All |
| `PATCH` | `/api/v1/work-orders/{work_order_id}` | `work_orders_update` | JSON: `{ version*, issue?, priority? }` (`IN_PROGRESS` only) | Assigned `ENGINEER` |
| `POST` | `/api/v1/work-orders/{work_order_id}/approve-assign` | `work_orders_approve_assign` | JSON: `{ engineer_id*, version* }` | `MANAGER` only |
| `POST` | `/api/v1/work-orders/{work_order_id}/transition` | `work_orders_transition` | JSON: `{ action*, version*, downtime_hours? }` | Assigned `ENGINEER` |
| `POST` | `/api/v1/work-orders/{work_order_id}/cancel` | `work_orders_cancel` | JSON: `{ version* }` | `MANAGER` only |

*`work_orders_list` returns `{ items, total, limit, offset, summary_counts: { pending_approval, assigned, in_progress, waiting_for_parts, completed, cancelled } }`. `downtime_hours` is accepted **only** on `action: "complete"` (optional, nullable, `>= 0`).*

#### Work Order State Machine
```
PENDING_APPROVAL --(Manager: approve-assign)--> ASSIGNED
ASSIGNED         --(Assigned Eng: start)------> IN_PROGRESS
IN_PROGRESS      --(Assigned Eng: edit)-------> IN_PROGRESS (issue/priority only)
IN_PROGRESS      --(Assigned Eng: wait_for_parts)--> WAITING_FOR_PARTS
WAITING_FOR_PARTS--(Assigned Eng: resume)-----> IN_PROGRESS
IN_PROGRESS      --(Assigned Eng: complete)---> COMPLETED (read-only)
Any non-terminal --(Manager: cancel)----------> CANCELLED (read-only)
```

### Notifications (Top-Bar Bell Popover Only)
| Method | Path | `operation_id` | Body / Query | Auth |
|--------|------|----------------|--------------|------|
| `GET` | `/api/v1/notifications` | `notifications_list` | `?category&unread_only&limit` (`category`: `all\|unread\|critical\|maintenance\|work_orders\|approvals`) | Own only |
| `GET` | `/api/v1/notifications/unread-count` | `notifications_unread_count` | — (no rate limit; safe to poll) | Own only |
| `PATCH` | `/api/v1/notifications/{notification_id}/read` | `notifications_mark_read` | — | Recipient only |
| `POST` | `/api/v1/notifications/read-all` | `notifications_mark_all_read` | — | Own only |

*Deep-link each item using `entity_type` (`fault` \| `work_order` \| `maintenance`) and `entity_id` (plus optional `equipment_id`).*

### Dashboard, Analytics & Global Search
| Method | Path | `operation_id` | Body / Query | Notes |
|--------|------|----------------|--------------|-------|
| `GET` | `/api/v1/dashboard` | `dashboard_get` | `?trend_days` | Single call: KPIs, health donut, trend, alerts, recent activity, `quick_actions` |
| `GET` | `/api/v1/dashboard/alerts` | `dashboard_alerts_get` | `?limit` | Dynamic alerts dropdown |
| `GET` | `/api/v1/analytics/overview` | `analytics_overview` | `?from_date&to_date&department&equipment_id` | Default last 30 days (max 365). Returns 4 KPIs + 6 chart series |
| `GET` | `/api/v1/search` | `global_search` | `?q*&limit_per_bucket` | Returns `{ query, equipment[], faults[], work_orders[], manuals[] }` |

---

## 7. Key Structured Payloads & Upload Rules

### `AnalysisResponse.structured_result` Shape (when `status === "ready"`)
```ts
interface AnalysisStructuredResult {
  schema_version: string;          // "2.1.0"
  analysis_id: string;
  fault_id: string;
  model_version: string;           // e.g. "gemini:gemini-helium"
  generated_at: string;            // ISO UTC
  summary: string;
  observed_evidence: string[];
  reported_symptoms: string[];
  missing_information: string[];
  manual_references: {
    citation_id: string;           // e.g. "DOC:e40fbb99:p1"
    document_id: string;
    document_title: string;
    page_number: number;
    excerpt_summary: string;
  }[];
  risk_level: "low" | "medium" | "high" | "critical";
  safety_warning: string;          // Starts with "STOP WORK / ESCALATE:" on high/critical/danger_flag
  safety_precautions: string[];
  possible_causes: {
    name: string;
    rationale: string;
    evidence_refs: string[];       // e.g. ["OBS_0", "SIG_1", "LIB_PUMP_SEAL_LEAK", "DOC:e40fbb99:p1"]
    missing: string[];
    uncertainty: "possible" | "plausible" | "requires_verification";
    verification_method: string;
  }[];
  troubleshooting_steps: {
    order: number;                 // Matches step_index (1-based) in PATCH .../steps/{step_index}
    activity: string;
    purpose: string;
    tools: string[];
    observation: string;
    interpretation: string;
    safety_prerequisites: string[];
  }[];
  corrective_actions: string[];
  preventive_actions: string[];
  verification_requirements: string[];
  disclaimer: string;              // Render verbatim at bottom of every analysis card!
}
```

### Signed File URLs & Uploads
- All image/manual URLs (`photo_url`, `avatar_url`, `logo_url`, `attachments[].url`, `download_url`) are **short-lived private signed Cloudinary URLs (15 min TTL)**. Never persist them long-term in `localStorage`; re-fetch the resource if expired.
- **Images:** JPG, PNG, or WEBP, max 10 MB (server validates magic bytes, strips EXIF, resizes long edge ≤ 1568 px).
- **Documents (RAG):** PDF (selectable text, not encrypted/scanned), TXT, or `.md`, max 10 MB.
- **Expected Latency:** Live Gemini AI analyses typically take **30–70 seconds** end-to-end (`observing` ~1–2s, `retrieving` ~4–10s, `reasoning` ~25s, optional repair retry ~20s). Always show live stage progress (`queued → quality → observing → zoom → readings → retrieving → reasoning → validating → ready`).

---

## 8. Recommended Frontend Pages (8 Core Modules + Onboarding)

1. **Auth / Onboarding:** Clerk Sign-In / Sign-Up + Create Workspace (`POST /workspace/provision`) + Org Switcher (if >1 org).
2. **Dashboard (`/`):** KPI cards, Health Donut (`health_breakdown`), Fault Trend line/bar, Alerts list, Recent Activity, role-gated Quick Actions.
3. **AI Fault Diagnosis (`/faults` & `/faults/:id`):** Fault intake form (draft → photo upload with quality badge → submit), `danger_flag` toggle, Run/Retry AI button (`standard` / `thorough`), live stage stepper (SSE + polling fallback), structured result cards + manual citation badges, troubleshooting step checklist, engineer review form, follow-up AI chat drawer, plus **Technical Knowledge Base** tab/drawer (list/upload/archive/hybrid search manuals).
4. **Equipment Register (`/equipment` & `/equipment/:id`):** 5 KPI summary cards, filter/search table, create/edit modal, photo upload, archive button (`MANAGER`/`ADMIN` only, showing blocking PM/WO IDs on `409`).
5. **Preventive Maintenance (`/maintenance`):** 4 KPI summary cards, Calendar + List views (`from_date`/`to_date`), 2-field schedule modal (`ENGINEER`), `Complete` button (owning `ENGINEER`).
6. **Work Orders (`/work-orders` & `/work-orders/:id`):** 6 status KPI cards, 3-field create modal (`ENGINEER`), Manager Approve & Assign modal (active engineers from `GET /members?role=ENGINEER&status=active`), lifecycle action buttons (`start`, `wait_for_parts`, `resume`, `complete` w/ optional `downtime_hours`, `cancel`), inline edit while `IN_PROGRESS`, event `history[]` timeline.
7. **Analytics (`/analytics`):** Date range + Department + Equipment filters, 4 KPIs (show note that `recorded_downtime_hours` covers `downtime_records_count` records — unknown downtime is excluded, never treated as 0), 6 charts (`activity_over_time`, `corrective_vs_preventive`, `equipment_downtime`, `most_reported_faults`, `recurring_issues_by_equipment`, `work_order_status_distribution`).
8. **User Profile (`/profile`):** Full name, designation, theme (`light`/`dark`/`system`), avatar upload, read-only org/role/timezone & memberships list.
9. **Company Settings / Admin (`/settings`):** Company name/industry/IANA timezone, logo upload, Members table (invite, change role, revoke w/ `409` blocking IDs), Access Audit Log (`GET /members/activity`).
10. **Global Chrome (Top Bar):** Global Search (`GET /search?q=...`) + **Notification Bell Popover** (`GET /notifications/unread-count` badge + `GET /notifications` dropdown with tabs `All`, `Unread`, `Critical`, `Maintenance`, `Work Orders`, `Approvals`, Mark Read, Mark All Read).

---

## 9. Copy-Paste TypeScript Snippets

### Typed API Fetch Wrapper
```ts
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public requestId: string,
    public fieldErrors: { field: string; message: string }[] = [],
    public details?: Record<string, unknown> | null,
    public retryAfter?: string | null,
  ) {
    super(message);
  }
}

export async function apiFetch<T>(
  path: string,
  opts: {
    method?: string;
    token: string;
    orgId?: string | null;
    body?: unknown;
    formData?: FormData;
    idempotencyKey?: string;
  },
): Promise<T> {
  const headers: Record<string, string> = {
    Authorization: `Bearer ${opts.token}`,
  };
  if (opts.orgId) headers["X-Organization-Id"] = opts.orgId;
  if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;
  if (opts.body !== undefined && !opts.formData) {
    headers["Content-Type"] = "application/json";
  }

  const res = await fetch(`${API_BASE}${path}`, {
    method: opts.method ?? "GET",
    headers,
    body: opts.formData ?? (opts.body !== undefined ? JSON.stringify(opts.body) : undefined),
  });

  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new ApiError(
      res.status,
      data.code ?? "CONFLICT",
      data.message ?? "Request failed",
      data.request_id ?? res.headers.get("X-Request-ID") ?? "",
      data.field_errors ?? [],
      data.details ?? null,
      res.headers.get("Retry-After"),
    );
  }
  return data as T;
}
```

### SSE Analysis Progress Stream (`fetch` + Polling Fallback)
```ts
export async function streamAnalysisProgress(
  analysisId: string,
  token: string,
  orgId: string | null,
  onEvent: (ev: { analysis_id: string; status: string; stage: string; stage_timings_ms: Record<string, number> }) => void,
  signal: AbortSignal,
): Promise<void> {
  const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
  if (orgId) headers["X-Organization-Id"] = orgId;

  const res = await fetch(`${API_BASE}/api/v1/analyses/${analysisId}/stream`, { headers, signal });
  if (!res.ok || !res.body) throw new Error(`SSE failed: ${res.status}`);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      if (frame.startsWith(":")) continue; // 15s Render heartbeat
      const dataLine = frame.split("\n").find((l) => l.startsWith("data: "));
      if (!dataLine) continue;
      onEvent(JSON.parse(dataLine.slice(6)));
    }
  }
}
```
*If `streamAnalysisProgress` throws or disconnects, fall back to polling `GET /api/v1/analyses/{analysis_id}` every 2–3 seconds until `status` is `"ready"` or `"failed"`.*

---

## 10. Starter Prompt for Cursor / Claude Code

> You are building the React + TypeScript + Clerk frontend for **MaintAI v2.1**, an industrial maintenance copilot. Follow the attached `FRONTEND_HANDOFF_GUIDE.md` and `openapi.json` **strictly**: use exact paths, methods, field names, enums, role guards, and error codes. Do not invent removed pages (no standalone Notifications page, no PDF Report Centre, no Maintenance History page) or excluded fields. Use `fetch` streaming (not `EventSource`) for `/api/v1/analyses/{id}/stream` with polling fallback, send `Authorization: Bearer <clerk_jwt>` + `X-Organization-Id` + `Idempotency-Key`, preserve `null` (never `0`) for missing readings and `downtime_hours`, always render the mandatory AI disclaimer verbatim, and display the prominent **STOP WORK / ESCALATE** banner on high/critical/`danger_flag` analyses.
