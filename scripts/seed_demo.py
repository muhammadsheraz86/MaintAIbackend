"""Idempotent demo seed script for 'Atlas Process Industries' (MaintAI v2.1).

Usage (PowerShell / macOS / Linux):
    uv run python scripts/seed_demo.py

Uses MIGRATION_DATABASE_URL (or DATABASE_URL fallback) so the migration owner can
seed cleanly in one idempotent transaction. Never deletes existing non-demo data.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.db import create_db_engine, create_session_factory  # noqa: E402
from app.models.core import (  # noqa: E402
    ActivityLog,
    MemberRole,
    MemberStatus,
    Organization,
    OrganizationMember,
    User,
)
from app.models.domain import (  # noqa: E402
    AIAnalysis,
    AnalysisMode,
    AnalysisStage,
    AnalysisStatus,
    Department,
    Equipment,
    EquipmentCategory,
    FaultReport,
    FaultStatus,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentStatus,
    Notification,
    NotificationCategory,
    NotificationEntityType,
    NotificationSeverity,
    OperatingStatus,
    PreventiveMaintenanceSchedule,
    WorkOrder,
    WorkOrderCounter,
    WorkOrderPriority,
    WorkOrderStatus,
)
from app.pipeline.contracts import MANDATORY_AI_DISCLAIMER, SCHEMA_VERSION  # noqa: E402
from app.platform.doc_ops import chunk_document, extract_document_bytes  # noqa: E402
from app.platform.embeddings import EMBEDDING_DIMENSIONS, GeminiEmbeddingProvider, l2_normalize  # noqa: E402

# Deterministic UUID namespace so repeated runs are 100% idempotent.
_NS = uuid.UUID("a71a5000-0000-4000-8000-000000000001")


def _did(key: str) -> uuid.UUID:
    return uuid.uuid5(_NS, key)


def _deterministic_vec(text: str) -> list[float]:
    vec = [0.0] * EMBEDDING_DIMENSIONS
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMENSIONS
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign
    return l2_normalize(vec)


async def _embed_seed_chunks(settings: Settings, texts: list[str]) -> tuple[list[list[float]], str]:
    if settings.gemini_api_key.strip():
        try:
            provider = GeminiEmbeddingProvider(
                api_key=settings.gemini_api_key,
                model=settings.gemini_embedding_model,
            )
            return await provider.embed_texts(
                texts, task_type="RETRIEVAL_DOCUMENT"
            ), provider.model_name
        except Exception as exc:
            print(f"[seed] Gemini skipped ({type(exc).__name__}); using deterministic vectors.")
    return [_deterministic_vec(t) for t in texts], "demo-deterministic-768"


async def _upsert_user(
    session: AsyncSession,
    *,
    key: str,
    clerk_user_id: str,
    email: str,
    full_name: str,
    designation: str,
) -> User:
    uid = _did(f"user:{key}")
    existing = (await session.execute(select(User).where(User.id == uid))).scalar_one_or_none()
    if existing is not None:
        return existing
    user = User(
        id=uid,
        clerk_user_id=clerk_user_id,
        email=email.strip().lower(),
        full_name=full_name,
        designation=designation,
        theme="light",
    )
    session.add(user)
    await session.flush()
    return user


async def seed_atlas_demo() -> None:
    settings = get_settings()
    raw_url = (
        os.getenv("MIGRATION_DATABASE_URL")
        or settings.migration_database_url
        or settings.database_url
    )
    engine = create_db_engine(settings, url_override=raw_url)
    session_factory = create_session_factory(engine)
    now = datetime.now(tz=UTC)
    org_tz = "Asia/Karachi"
    today = now.astimezone(ZoneInfo(org_tz)).date()

    try:
        async with session_factory() as session:
            org_id = _did("org:atlas")
            org = (
                await session.execute(select(Organization).where(Organization.id == org_id))
            ).scalar_one_or_none()
            if org is None:
                org = Organization(
                    id=org_id,
                    name="Atlas Process Industries",
                    industry="Petrochemical Manufacturing",
                    timezone=org_tz,
                    is_demo=True,
                    created_at=now - timedelta(days=60),
                    updated_at=now,
                )
                session.add(org)
                await session.flush()
                print("[seed] Created demo organization: Atlas Process Industries")
            else:
                print("[seed] Demo organization already exists; skipping duplicates.")
                return

            # 1. Six Demo Accounts (with optional env email overrides)
            admin_email = settings.demo_admin_email.strip() or "admin@atlasprocess.demo"
            mgr_email = settings.demo_manager_email.strip() or "manager@atlasprocess.demo"
            saad_email = settings.demo_engineer_email.strip() or "saad.usman@atlasprocess.demo"

            accounts = [
                (
                    "admin",
                    "demo_clerk_admin",
                    admin_email,
                    "Ali Raza",
                    "Plant Administrator",
                    MemberRole.ADMIN,
                ),
                (
                    "manager",
                    "demo_clerk_manager",
                    mgr_email,
                    "Hamza Siddiqui",
                    "Maintenance Manager",
                    MemberRole.MANAGER,
                ),
                (
                    "saad",
                    "demo_clerk_saad",
                    saad_email,
                    "Saad Usman",
                    "Senior Mechanical Engineer",
                    MemberRole.ENGINEER,
                ),
                (
                    "sara",
                    "demo_clerk_sara",
                    "sara.khan@atlasprocess.demo",
                    "Sara Khan",
                    "Reliability Engineer",
                    MemberRole.ENGINEER,
                ),
                (
                    "omar",
                    "demo_clerk_omar",
                    "omar.malik@atlasprocess.demo",
                    "Omar Malik",
                    "Rotating Equipment Engineer",
                    MemberRole.ENGINEER,
                ),
                (
                    "ayesha",
                    "demo_clerk_ayesha",
                    "ayesha.noor@atlasprocess.demo",
                    "Ayesha Noor",
                    "Process Maintenance Engineer",
                    MemberRole.ENGINEER,
                ),
            ]
            users_by_key: dict[str, User] = {}
            for key, clerk_id, email, name, desig, role in accounts:
                u = await _upsert_user(
                    session,
                    key=key,
                    clerk_user_id=clerk_id,
                    email=email,
                    full_name=name,
                    designation=desig,
                )
                users_by_key[key] = u
                session.add(
                    OrganizationMember(
                        id=_did(f"member:{key}"),
                        organization_id=org_id,
                        user_id=u.id,
                        role=role.value,
                        status=MemberStatus.ACTIVE.value,
                        invited_by=users_by_key["admin"].id if key != "admin" else None,
                        invited_at=now - timedelta(days=59),
                        created_at=now - timedelta(days=59),
                        updated_at=now - timedelta(days=59),
                    )
                )
            await session.flush()

            # 2. Six Assets across 4 Departments
            asset_defs = [
                (
                    "P-101",
                    "Process Water Pump",
                    EquipmentCategory.CENTRIFUGAL_PUMP,
                    Department.UTILITIES,
                    OperatingStatus.INSPECTION_REQUIRED,
                ),
                (
                    "M-201",
                    "Electric Motor",
                    EquipmentCategory.ELECTRIC_MOTOR,
                    Department.PRODUCTION,
                    OperatingStatus.OPERATIONAL,
                ),
                (
                    "CP-301",
                    "Air Compressor",
                    EquipmentCategory.COMPRESSOR,
                    Department.UTILITIES,
                    OperatingStatus.UNDER_MAINTENANCE,
                ),
                (
                    "HX-501",
                    "Heat Exchanger",
                    EquipmentCategory.HEAT_EXCHANGER,
                    Department.PROCESS,
                    OperatingStatus.OPERATIONAL,
                ),
                (
                    "GB-601",
                    "Gearbox",
                    EquipmentCategory.GEARBOX,
                    Department.PRODUCTION,
                    OperatingStatus.OPERATIONAL,
                ),
                (
                    "B-401",
                    "Boiler",
                    EquipmentCategory.BOILER,
                    Department.STEAM_PLANT,
                    OperatingStatus.CRITICAL,
                ),
            ]
            eq_by_code: dict[str, Equipment] = {}
            for code, name, cat, dept, status in asset_defs:
                eq = Equipment(
                    id=_did(f"eq:{code}"),
                    organization_id=org_id,
                    equipment_code=code,
                    name=name,
                    category=cat.value,
                    department=dept.value,
                    operating_status=status.value,
                    installation_date=today - timedelta(days=900),
                    created_by=users_by_key["admin"].id,
                    created_at=now - timedelta(days=55),
                    updated_at=now - timedelta(days=2),
                )
                session.add(eq)
                eq_by_code[code] = eq
            await session.flush()

            # 3. Two Fictional Technical Manuals (pre-chunked & embedded for instant RAG demo)
            manuals = [
                (
                    "pump_sop",
                    "P-101 Centrifugal Pump Seal & Bearing SOP (Demo)",
                    "p101_seal_sop.md",
                    eq_by_code["P-101"],
                    EquipmentCategory.CENTRIFUGAL_PUMP,
                    (
                        "# Safety Isolation\n\n"
                        "Always close suction and discharge isolation valves, depressurize casing, "
                        "and apply LOTO before inspecting the mechanical seal housing on P-101.\n\n"
                        "# Seal Gland Inspection\n\n"
                        "If weeping persists around the seal gland, check flush continuity "
                        "and inspect flange bolting evenly in a star pattern per OEM manual.\n\n"
                        "# Bearing Housing Temperature\n\n"
                        "Rising bearing temperature with elevated vibration and motor current "
                        "warrants oil condition inspection and qualified vibration analysis.\n"
                    ),
                ),
                (
                    "comp_sop",
                    "CP-301 Air Compressor Inspection Guide (Demo)",
                    "cp301_guide.md",
                    eq_by_code["CP-301"],
                    EquipmentCategory.COMPRESSOR,
                    (
                        "# Depressurization Prerequisite\n\n"
                        "Depressurize the compressor receiver and manifold before checking "
                        "discharge hoses, gaskets, or intake filter elements.\n\n"
                        "# Air Leak Checks\n\n"
                        "Use non-invasive ultrasonic leak detection from a safe barrier. "
                        "Never tighten pressurized fittings during operation.\n"
                    ),
                ),
            ]
            for mkey, title, fname, eq_obj, cat, body in manuals:
                raw_bytes = body.encode("utf-8")
                extracted = extract_document_bytes(raw_bytes, filename=fname)
                chunks = chunk_document(extracted)
                vecs, emb_model = await _embed_seed_chunks(settings, [c.content for c in chunks])
                doc_id = _did(f"doc:{mkey}")
                session.add(
                    KnowledgeDocument(
                        id=doc_id,
                        organization_id=org_id,
                        title=title,
                        equipment_id=eq_obj.id,
                        equipment_category=cat.value,
                        public_id=f"org/{org_id}/manuals/{doc_id}.md",
                        filename=fname,
                        mime_type="text/markdown",
                        sha256=extracted.sha256,
                        byte_size=extracted.byte_size,
                        page_count=extracted.page_count,
                        chunk_count=len(chunks),
                        status=KnowledgeDocumentStatus.READY.value,
                        uploaded_by=users_by_key["manager"].id,
                        created_at=now - timedelta(days=20),
                        updated_at=now - timedelta(days=20),
                    )
                )
                await session.flush()
                for ch, emb in zip(chunks, vecs, strict=True):
                    session.add(
                        KnowledgeChunk(
                            id=_did(f"chunk:{mkey}:{ch.chunk_index}"),
                            organization_id=org_id,
                            document_id=doc_id,
                            chunk_index=ch.chunk_index,
                            page_number=ch.page_number,
                            section_heading=ch.section_heading,
                            content=ch.content,
                            token_estimate=ch.token_estimate,
                            embedding=emb,
                            created_at=now - timedelta(days=20),
                        )
                    )
                print(f"[seed] Seeded manual '{title}' ({len(chunks)} chunks, {emb_model})")

            # 4. Fault Reports + Sample Ready AI Analysis
            f_crit = FaultReport(
                id=_did("fault:b401_crit"),
                organization_id=org_id,
                equipment_id=eq_by_code["B-401"].id,
                reporter_id=users_by_key["saad"].id,
                symptoms="Audible steam hiss near main flange gasket; escalate immediately.",
                parameters={
                    "temperature_c": 182.0,
                    "pressure_bar": 9.4,
                    "vibration_mm_s": None,
                    "current_a": None,
                    "rpm": None,
                    "operating_hours": 14200.0,
                },
                observed_at=now - timedelta(hours=3),
                danger_flag=True,
                status=FaultStatus.SUBMITTED.value,
                created_at=now - timedelta(hours=3),
                updated_at=now - timedelta(hours=3),
            )
            f_pump = FaultReport(
                id=_did("fault:p101_vib"),
                organization_id=org_id,
                equipment_id=eq_by_code["P-101"].id,
                reporter_id=users_by_key["saad"].id,
                symptoms="Excessive vibration and bearing noise on drive end with oil mist sheen.",
                parameters={
                    "temperature_c": 78.5,
                    "pressure_bar": 5.2,
                    "vibration_mm_s": 7.6,
                    "current_a": 36.8,
                    "rpm": 1480.0,
                    "operating_hours": 8450.0,
                },
                observed_at=now - timedelta(days=2),
                prior_notes="Bearing housing lubricated last quarter with no issues noted.",
                danger_flag=False,
                status=FaultStatus.REVIEWED.value,
                created_at=now - timedelta(days=2),
                updated_at=now - timedelta(days=1),
            )
            f_draft = FaultReport(
                id=_did("fault:m201_draft"),
                organization_id=org_id,
                equipment_id=eq_by_code["M-201"].id,
                reporter_id=users_by_key["sara"].id,
                symptoms="Mild humming observed during high-load shift; monitoring.",
                parameters={
                    "temperature_c": 62.0,
                    "pressure_bar": None,
                    "vibration_mm_s": 3.1,
                    "current_a": 24.5,
                    "rpm": None,
                    "operating_hours": None,
                },
                observed_at=now - timedelta(hours=12),
                danger_flag=False,
                status=FaultStatus.DRAFT.value,
                created_at=now - timedelta(hours=12),
                updated_at=now - timedelta(hours=12),
            )
            session.add_all([f_crit, f_pump, f_draft])
            await session.flush()

            analysis_id = _did("analysis:p101_1")
            session.add(
                AIAnalysis(
                    id=analysis_id,
                    organization_id=org_id,
                    fault_id=f_pump.id,
                    attempt_no=1,
                    status=AnalysisStatus.READY.value,
                    stage=AnalysisStage.READY.value,
                    mode=AnalysisMode.STANDARD.value,
                    provider="seed",
                    observer_model="seed-demo",
                    reasoner_model="seed-demo",
                    embedding_model="demo-deterministic-768",
                    prompt_version="v2.1.0",
                    input_snapshot={"symptoms": f_pump.symptoms, "danger_flag": False},
                    structured_result={
                        "schema_version": SCHEMA_VERSION,
                        "analysis_id": str(analysis_id),
                        "fault_id": str(f_pump.id),
                        "model_version": "seed:demo",
                        "generated_at": (now - timedelta(days=2)).isoformat(),
                        "summary": (
                            "Possible drive-end bearing distress or mechanical seal weeping "
                            "requiring qualified verification."
                        ),
                        "observed_evidence": [],
                        "reported_symptoms": [f_pump.symptoms],
                        "missing_information": ["Internal bearing inspection"],
                        "manual_references": [],
                        "risk_level": "medium",
                        "safety_warning": (
                            "Follow approved site isolation/LOTO procedures before inspection."
                        ),
                        "safety_precautions": [
                            "Isolate suction and discharge valves before seal checks."
                        ],
                        "possible_causes": [
                            {
                                "name": "Possible mechanical seal wear",
                                "rationale": "Consistent with oil mist sheen and vibration report.",
                                "evidence_refs": ["REPORTED", "LIB_PUMP_SEAL_LEAK"],
                                "missing": ["Internal seal face condition"],
                                "uncertainty": "plausible",
                                "verification_method": "Inspect seal housing after safe isolation.",
                            }
                        ],
                        "troubleshooting_steps": [
                            {
                                "order": 1,
                                "activity": "Apply LOTO and verify zero pressure",
                                "purpose": "Safe access before seal housing inspection",
                                "tools": ["LOTO locks"],
                                "observation": "Confirm zero pressure reading",
                                "interpretation": "Proceed only under authorized work permit",
                                "safety_prerequisites": ["Approved permit to work"],
                            }
                        ],
                        "corrective_actions": ["Schedule seal inspection under work order."],
                        "preventive_actions": ["Trend bearing temperature and vibration."],
                        "verification_requirements": ["Engineer sign-off after safe restart."],
                        "disclaimer": MANDATORY_AI_DISCLAIMER,
                    },
                    review_note="Acoustic inspection confirmed bearing roughness.",
                    verified_finding="Drive-end bearing wear verified.",
                    verified_evidence="Verified during isolated teardown check.",
                    reviewed_by=users_by_key["saad"].id,
                    reviewed_at=now - timedelta(days=1),
                    created_by=users_by_key["saad"].id,
                    started_at=now - timedelta(days=2),
                    completed_at=now - timedelta(days=2),
                    created_at=now - timedelta(days=2),
                    updated_at=now - timedelta(days=1),
                )
            )

            # 5. PM Schedules covering Scheduled, Due Soon, Due Date, Past Due, Completed
            pm_defs = [
                ("past_due", "P-101", "saad", today - timedelta(days=2), None),
                ("due_today", "B-401", "ayesha", today, None),
                ("due_soon", "CP-301", "omar", today + timedelta(days=1), None),
                ("scheduled", "HX-501", "sara", today + timedelta(days=6), None),
                ("completed", "M-201", "sara", today - timedelta(days=3), now - timedelta(days=3)),
            ]
            for pkey, eq_code, eng_key, due, comp_at in pm_defs:
                session.add(
                    PreventiveMaintenanceSchedule(
                        id=_did(f"pm:{pkey}"),
                        organization_id=org_id,
                        equipment_id=eq_by_code[eq_code].id,
                        engineer_id=users_by_key[eng_key].id,
                        due_date=due,
                        completed_at=comp_at,
                        completed_by=users_by_key[eng_key].id if comp_at else None,
                        created_by=users_by_key[eng_key].id,
                        created_at=now - timedelta(days=10),
                        updated_at=now - timedelta(days=3),
                    )
                )

            # 6. Work Orders WO-001..WO-006 across all 6 canonical statuses
            wo_defs = [
                (
                    1,
                    "WO-001",
                    "P-101",
                    f_pump.id,
                    "Excessive vibration on drive end",
                    WorkOrderPriority.HIGH,
                    WorkOrderStatus.PENDING_APPROVAL,
                    "saad",
                    None,
                    None,
                    None,
                ),
                (
                    2,
                    "WO-002",
                    "M-201",
                    None,
                    "Unusual hum during load ramp",
                    WorkOrderPriority.MEDIUM,
                    WorkOrderStatus.ASSIGNED,
                    "saad",
                    "sara",
                    None,
                    None,
                ),
                (
                    3,
                    "WO-003",
                    "CP-301",
                    None,
                    "Air manifold fitting leakage",
                    WorkOrderPriority.MEDIUM,
                    WorkOrderStatus.IN_PROGRESS,
                    "omar",
                    "omar",
                    now - timedelta(days=1),
                    None,
                ),
                (
                    4,
                    "WO-004",
                    "HX-501",
                    None,
                    "Gasket replacement awaiting spares",
                    WorkOrderPriority.HIGH,
                    WorkOrderStatus.WAITING_FOR_PARTS,
                    "ayesha",
                    "ayesha",
                    now - timedelta(days=4),
                    None,
                ),
                (
                    5,
                    "WO-005",
                    "GB-601",
                    None,
                    "Shaft seal oil leak repair",
                    WorkOrderPriority.LOW,
                    WorkOrderStatus.COMPLETED,
                    "saad",
                    "saad",
                    now - timedelta(days=8),
                    Decimal("4.50"),
                ),
                (
                    6,
                    "WO-006",
                    "B-401",
                    None,
                    "Duplicate inspection request",
                    WorkOrderPriority.LOW,
                    WorkOrderStatus.CANCELLED,
                    "sara",
                    None,
                    None,
                    None,
                ),
            ]
            for (
                seq,
                wno,
                eq_code,
                sfid,
                issue,
                prio,
                status,
                creator_k,
                assign_k,
                started,
                dt,
            ) in wo_defs:
                wo_id = _did(f"wo:{wno}")
                session.add(
                    WorkOrder(
                        id=wo_id,
                        organization_id=org_id,
                        sequence_no=seq,
                        work_order_no=wno,
                        equipment_id=eq_by_code[eq_code].id,
                        source_fault_id=sfid,
                        issue=issue,
                        priority=prio.value,
                        status=status.value,
                        created_by=users_by_key[creator_k].id,
                        assignee_id=users_by_key[assign_k].id if assign_k else None,
                        approved_by=users_by_key["manager"].id if assign_k else None,
                        approved_at=now - timedelta(days=5) if assign_k else None,
                        started_at=started,
                        completed_at=now - timedelta(days=6)
                        if status == WorkOrderStatus.COMPLETED
                        else None,
                        downtime_hours=dt,
                        cancelled_by=users_by_key["manager"].id
                        if status == WorkOrderStatus.CANCELLED
                        else None,
                        cancelled_at=now - timedelta(days=2)
                        if status == WorkOrderStatus.CANCELLED
                        else None,
                        version=2 if assign_k else 1,
                        created_at=now - timedelta(days=seq + 1),
                        updated_at=now - timedelta(days=1),
                    )
                )
                session.add(
                    ActivityLog(
                        id=_did(f"act:wo:{wno}"),
                        organization_id=org_id,
                        actor_id=users_by_key[creator_k].id,
                        entity_type="work_order",
                        entity_id=wo_id,
                        action="wo_created",
                        previous_state=None,
                        new_state=status.value,
                        metadata_json={"work_order_no": wno, "equipment_code": eq_code},
                        occurred_at=now - timedelta(days=seq + 1),
                    )
                )

            session.add(WorkOrderCounter(organization_id=org_id, next_number=7))

            # 7. Initial bell-popover notifications
            session.add_all(
                [
                    Notification(
                        id=_did("notif:b401_mgr"),
                        organization_id=org_id,
                        recipient_user_id=users_by_key["manager"].id,
                        category=NotificationCategory.CRITICAL.value,
                        severity=NotificationSeverity.CRITICAL.value,
                        title="B-401 — Critical Fault Reported",
                        body="Suspected immediate danger flagged on Boiler B-401.",
                        entity_type=NotificationEntityType.FAULT.value,
                        entity_id=f_crit.id,
                        equipment_id=eq_by_code["B-401"].id,
                        dedupe_key=f"fault_crit:{f_crit.id}",
                        created_at=now - timedelta(hours=3),
                    ),
                    Notification(
                        id=_did("notif:wo001_mgr"),
                        organization_id=org_id,
                        recipient_user_id=users_by_key["manager"].id,
                        category=NotificationCategory.APPROVALS.value,
                        severity=NotificationSeverity.WARNING.value,
                        title="WO-001 — Approval Required",
                        body="Work order for P-101 awaiting manager approval and assignment.",
                        entity_type=NotificationEntityType.WORK_ORDER.value,
                        entity_id=_did("wo:WO-001"),
                        equipment_id=eq_by_code["P-101"].id,
                        dedupe_key=f"wo_approval:{_did('wo:WO-001')}",
                        created_at=now - timedelta(days=2),
                    ),
                ]
            )

            await session.commit()
            print("[seed] Atlas Process Industries demo seed completed successfully.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_atlas_demo())
