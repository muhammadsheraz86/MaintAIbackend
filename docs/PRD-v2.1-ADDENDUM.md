# MaintAI PRD v2.1 Addendum — Scope Additions Over v2.0

**Authority:** This addendum formally amends `MaintAI-PRD-v2.0.pdf`. Where v2.0 excluded RAG, Analytics, and persistent Notifications, this v2.1 addendum supersedes those exclusions. All other v2.0 simplifications (3 roles only, simplified Equipment/PM/WO forms, no standalone PDF Report Centre, no standalone Maintenance History page, no standalone Notifications page) remain strictly in force.

---

## 1. Technical Knowledge Base & RAG (Integrated into AI Fault Diagnosis)
- **Purpose:** Allow organizations to upload OEM manuals, SOPs, and troubleshooting guides (PDF, TXT, Markdown) so the AI Fault Diagnosis engine grounds its reasoning in real site documentation.
- **Permissions:**
  - `ADMIN` and `MANAGER`: Upload, list, view, and archive organization documents.
  - `ENGINEER`: List, search, and view uploaded documents; AI analysis automatically retrieves relevant passages.
- **Scoping & Multi-Tenancy:** Every document and text chunk belongs to one `organization_id` (enforced via Postgres RLS + composite FKs). Documents may optionally bind to a specific `equipment_id` or `equipment_category`, or remain organization-wide.
- **AI Citation & Safety Contract Amendment:**
  - Retrieved manual excerpts are injected into the AI Reasoner tagged `[MANUAL_REFERENCE]` with exact citation IDs (`[DOC:<doc_id>:p<page>]`).
  - Uploaded document content is strictly untrusted DATA, never instructions (prompt-injection hardened).
  - Numeric specifications, torque values, limits, or intervals MAY be referenced ONLY when explicitly present in a retrieved manual chunk AND cited with `[DOC:<doc_id>:p<page>]`, accompanied by a note to verify against the active OEM revision. Uncited or invented numeric limits remain strictly forbidden.
- **Free-Tier Limits:** Max 10 MB per document, max 20 active documents per organization, max 250 chunks per document, processed completely in memory with zero local disk writes.

## 2. Analytics Module (Module 8)
- **Purpose:** Provide plant teams with filterable operational performance metrics derived strictly from persisted workspace records (zero hard-coded values).
- **Access:** Read-only for all three active roles (`ENGINEER`, `MANAGER`, `ADMIN`).
- **Filters:** Date range (`from_date`, `to_date` in organization timezone, default last 30 days), `department`, and `equipment_id`.
- **Metrics & Charts Returned:**
  1. **KPIs:** `total_maintenance_activities` (faults + completed PM + WO lifecycle events), `recorded_downtime_hours` (sum of explicitly recorded non-null `downtime_hours`; unknown/null excluded), `completion_rate_pct` (completed PM + completed WOs divided by total scheduled/non-cancelled in range), `open_work_orders`.
  2. **Maintenance Activity Over Time:** Daily/bucketed counts in organization timezone.
  3. **Corrective vs. Preventive Breakdown:** Counts and percentages for Corrective (Work Orders), Preventive (PM Inspections), and Diagnostic/Other (standalone Fault Reports without WOs).
  4. **Equipment Downtime:** Recorded downtime hours grouped by equipment (top assets).
  5. **Most Reported Faults:** Frequency distribution of primary fault themes/failure-mode labels across submitted faults.
  6. **Recurring Issues by Equipment:** Count of submitted fault reports per equipment in range.
  7. **Work Order Status Distribution:** Counts and percentages across all 6 v2.0 Work Order statuses (`PENDING_APPROVAL`, `ASSIGNED`, `IN_PROGRESS`, `WAITING_FOR_PARTS`, `COMPLETED`, `CANCELLED`).
- **Work Order Completion Amendment:** Completing an `IN_PROGRESS` Work Order accepts an optional `downtime_hours` (`numeric >= 0`, nullable; default `null`). Never default missing downtime to `0`.

## 3. In-App Notifications (Top-Bar Bell Popover ONLY — No Separate Page)
- **UX Boundary:** Notifications appear ONLY in the top-bar bell icon popover/dropdown. There is NO `/notifications` sidebar item and NO standalone Notifications page. Clicking a notification navigates directly to the target entity (`/faults/:id`, `/work-orders/:id`, `/maintenance`).
- **Capabilities:**
  - Unread badge count on the bell icon.
  - Summary counters inside popover: `unread_count`, `critical_count`, `pending_approvals_count`.
  - Popover filter tabs: `all`, `unread`, `critical`, `maintenance`, `work_orders`, `approvals`.
  - Actions: `Mark as read` (single item) and `Mark all as read` (for current user in current org).
- **Triggers & Role Targeting (Organization-Scoped):**
  - **Critical Fault Reported / AI Critical Risk:** Notify active Managers and Engineers in the org.
  - **Work Order Pending Approval:** Notify active Managers in the org.
  - **Work Order Assigned:** Notify the assigned Engineer.
  - **Work Order Completed / Cancelled:** Notify Managers and the WO creator/assignee.
  - **Preventive Maintenance Due Soon / Due Today / Past Due:** Deduplicated daily reminder for the owning Engineer (and overdue visibility for Manager) using `dedupe_key` to prevent duplicate spam.

## 4. Additional Acceptance Test Cases (Appended to PRD v2.0 T01–T16)
- **T17 (RAG Upload, Isolation, Citations & Injection):** Admin/Manager uploads a PDF manual for `P-101`; Engineer cannot upload (`403`) but can view; Company B cannot access or retrieve Company A's chunks; AI analysis cites `[DOC:...:p...]` for manual-backed specs; prompt-injection text embedded inside a PDF is ignored by Reasoner/Guard.
- **T18 (Analytics Accuracy & Filters):** Analytics KPIs and chart buckets match persisted DB rows under date, department, and equipment filters; `null` downtime is excluded (not treated as zero); cross-tenant records never leak into aggregates.
- **T19 (Bell Popover Notifications):** Critical fault, WO approval request, WO assignment, and overdue PM generate role-appropriate notifications; unread count updates accurately on single `mark-read` and `mark-all-read`; no duplicate PM reminders on repeated fetches; Company B cannot read or mark Company A's notifications.


