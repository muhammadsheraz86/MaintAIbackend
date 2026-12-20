"""8-stage AI analysis pipeline orchestrator with stage persistence, RAG, Guard, and SSE."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.tenancy import bind_tenant_rls
from app.models.domain import (
    AIAnalysis,
    AnalysisStage,
    AnalysisStatus,
    Equipment,
    FaultAttachment,
    FaultReport,
    WorkOrder,
)
from app.modules.knowledge.repository import hybrid_search_chunks
from app.modules.knowledge.rrf import FusedChunkResult
from app.modules.notifications.service import notify_ai_critical_risk
from app.pipeline.contracts import (
    OBSERVER_JSON_SCHEMA,
    REASONER_JSON_SCHEMA,
    ObserverResult,
    VisualObservation,
    convert_gemini_box_to_unit,
)
from app.pipeline.guard import validate_and_enforce_analysis
from app.pipeline.knowledge.loader import KnowledgeLibrary
from app.pipeline.prompts.registry import (
    OBSERVER_SYSTEM_INSTRUCTION,
    PROMPT_VERSION,
    REASONER_SYSTEM_INSTRUCTION,
    build_observer_prompt,
    build_reasoner_prompt,
    build_repair_prompt,
    build_thorough_verify_prompt,
)
from app.pipeline.readings import analyze_readings
from app.platform.embeddings import EmbeddingProvider
from app.platform.image_quality import assess_image_quality, crop_normalized_region
from app.platform.jobs import JobRunner
from app.platform.llm import ImagePayload, LLMProvider
from app.platform.storage import StorageService, infer_image_ext_from_public_id

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class PipelineDeps:
    session_factory: async_sessionmaker[AsyncSession]
    storage: StorageService
    llm: LLMProvider
    embedder: EmbeddingProvider
    jobs: JobRunner
    knowledge_library: KnowledgeLibrary
    cpu_executor: ThreadPoolExecutor
    settings: Settings
    clock: Clock


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        fence_match = _JSON_FENCE_RE.search(cleaned)
        if fence_match:
            parsed = json.loads(fence_match.group(1))
        else:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start == -1 or end <= start:
                raise
            parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from model")
    return parsed


def _needs_zoom(obs: VisualObservation) -> bool:
    if obs.ambiguous:
        return True
    box = convert_gemini_box_to_unit(obs.box_2d)
    if box is None:
        return False
    ymin, xmin, ymax, xmax = box
    area = (ymax - ymin) * (xmax - xmin)
    return area < 0.05


async def _set_stage(
    session: AsyncSession,
    *,
    analysis: AIAnalysis,
    jobs: JobRunner,
    status: AnalysisStatus,
    stage: AnalysisStage,
    timings: dict[str, int],
    clock: Clock,
) -> None:
    org_id = analysis.organization_id
    analysis_id = analysis.id
    analysis.status = status.value
    analysis.stage = stage.value
    analysis.stage_timings_ms = dict(timings)
    analysis.updated_at = clock.now_utc()
    await session.commit()
    if status not in (AnalysisStatus.READY, AnalysisStatus.FAILED):
        # Transaction-local app.org_id resets on commit; re-bind for subsequent stages.
        await bind_tenant_rls(session, org_id)
    jobs.publish(
        analysis_id,
        {
            "analysis_id": str(analysis_id),
            "status": status.value,
            "stage": stage.value,
            "stage_timings_ms": dict(timings),
        },
    )


async def run_analysis_pipeline(
    *,
    deps: PipelineDeps,
    organization_id: uuid.UUID,
    analysis_id: uuid.UUID,
) -> None:
    """Execute Stages 1-8 for one queued ai_analyses row with full RLS & fault safety."""
    loop = asyncio.get_running_loop()
    timings: dict[str, int] = {}

    async with deps.session_factory() as session:
        await bind_tenant_rls(session, organization_id)

        analysis = (
            await session.execute(
                select(AIAnalysis).where(
                    AIAnalysis.organization_id == organization_id,
                    AIAnalysis.id == analysis_id,
                )
            )
        ).scalar_one_or_none()
        if analysis is None:
            return

        fault = (
            await session.execute(
                select(FaultReport).where(
                    FaultReport.organization_id == organization_id,
                    FaultReport.id == analysis.fault_id,
                )
            )
        ).scalar_one_or_none()
        if fault is None:
            return

        equipment = (
            await session.execute(
                select(Equipment).where(
                    Equipment.organization_id == organization_id,
                    Equipment.id == fault.equipment_id,
                )
            )
        ).scalar_one()

        attachments = list(
            (
                await session.execute(
                    select(FaultAttachment)
                    .where(
                        FaultAttachment.organization_id == organization_id,
                        FaultAttachment.fault_id == fault.id,
                    )
                    .order_by(FaultAttachment.created_at.asc())
                )
            )
            .scalars()
            .all()
        )

        analysis.started_at = deps.clock.now_utc()
        analysis.prompt_version = PROMPT_VERSION
        analysis.provider = deps.llm.name
        analysis.observer_model = deps.llm.observer_model
        analysis.reasoner_model = deps.llm.reasoner_model
        analysis.embedding_model = deps.embedder.model_name
        await _set_stage(
            session,
            analysis=analysis,
            jobs=deps.jobs,
            status=AnalysisStatus.PROCESSING,
            stage=AnalysisStage.QUALITY,
            timings=timings,
            clock=deps.clock,
        )

        try:
            # --- Stage 1 & 2: Load hardened images + OpenCV Quality Gate ---
            t0 = time.perf_counter()
            loaded_images: list[tuple[FaultAttachment, ImagePayload]] = []
            quality_issues: list[str] = []

            for idx, att in enumerate(attachments):
                ext = infer_image_ext_from_public_id(att.public_id)
                raw_bytes = await deps.storage.download_bytes(
                    att.public_id,
                    resource_type="image",
                    file_ext=ext,
                )
                quality = await loop.run_in_executor(
                    deps.cpu_executor, assess_image_quality, raw_bytes
                )
                att.quality_result = quality.to_dict()
                if not quality.usable:
                    quality_issues.extend([f"IMG_{idx}:{iss}" for iss in quality.issues])
                loaded_images.append(
                    (
                        att,
                        ImagePayload(label=f"IMG_{idx}", mime_type=att.mime_type, data=raw_bytes),
                    )
                )
            timings["quality"] = int((time.perf_counter() - t0) * 1000)

            # --- Stage 3: Vision Observer (batched default; per_image optional) ---
            observer_result = ObserverResult()
            if loaded_images:
                await _set_stage(
                    session,
                    analysis=analysis,
                    jobs=deps.jobs,
                    status=AnalysisStatus.PROCESSING,
                    stage=AnalysisStage.OBSERVING,
                    timings=timings,
                    clock=deps.clock,
                )
                t0 = time.perf_counter()
                payloads = [p for _, p in loaded_images]
                obs_prompt = build_observer_prompt(
                    equipment_name=equipment.name,
                    equipment_category=equipment.category,
                    labels=[p.label for p in payloads],
                )
                if deps.settings.ai_vision_mode == "per_image":
                    obs_sem = asyncio.Semaphore(2)

                    async def _observe_one(one: ImagePayload) -> tuple[str, str, ObserverResult]:
                        async with obs_sem:
                            res = await deps.llm.observe_images(
                                images=[one],
                                system_instruction=OBSERVER_SYSTEM_INSTRUCTION,
                                prompt=build_observer_prompt(
                                    equipment_name=equipment.name,
                                    equipment_category=equipment.category,
                                    labels=[one.label],
                                ),
                                json_schema=OBSERVER_JSON_SCHEMA,
                            )
                            return (
                                res.provider,
                                res.model,
                                ObserverResult.model_validate(_parse_json_object(res.text)),
                            )

                    per_results = await asyncio.gather(*[_observe_one(p) for p in payloads])
                    merged_obs: list[VisualObservation] = []
                    cannot_det: list[str] = []
                    ocr_all: list[str] = []
                    for prov, mod, pr in per_results:
                        analysis.provider = prov
                        analysis.observer_model = mod
                        for item in pr.observations:
                            merged_obs.append(
                                item.model_copy(update={"obs_id": f"OBS_{len(merged_obs)}"})
                            )
                        cannot_det.extend(pr.cannot_determine)
                        ocr_all.extend(pr.untrusted_ocr_summary)
                    observer_result = ObserverResult(
                        observations=merged_obs,
                        cannot_determine=cannot_det,
                        untrusted_ocr_summary=ocr_all,
                    )
                else:
                    obs_call = await deps.llm.observe_images(
                        images=payloads,
                        system_instruction=OBSERVER_SYSTEM_INSTRUCTION,
                        prompt=obs_prompt,
                        json_schema=OBSERVER_JSON_SCHEMA,
                    )
                    analysis.provider = obs_call.provider
                    analysis.observer_model = obs_call.model
                    parsed_obs = ObserverResult.model_validate(_parse_json_object(obs_call.text))
                    normalized_obs = [
                        item.model_copy(update={"obs_id": f"OBS_{i}"})
                        for i, item in enumerate(parsed_obs.observations)
                    ]
                    observer_result = parsed_obs.model_copy(update={"observations": normalized_obs})
                timings["observing"] = int((time.perf_counter() - t0) * 1000)

                # --- Stage 4: Conditional Zoom Pass (max MAX_ZOOM_CROPS=2 in 1 batched call) ---
                zoom_candidates = [obs for obs in observer_result.observations if _needs_zoom(obs)][
                    : deps.settings.max_zoom_crops
                ]
                zoom_payloads: list[ImagePayload] = []
                img_by_label = {p.label: p for _, p in loaded_images}
                for z_idx, obs in enumerate(zoom_candidates):
                    source = img_by_label.get(obs.image_label)
                    box = convert_gemini_box_to_unit(obs.box_2d)
                    if source is None or box is None:
                        continue
                    crop_bytes = await loop.run_in_executor(
                        deps.cpu_executor, crop_normalized_region, source.data, box
                    )
                    zoom_payloads.append(
                        ImagePayload(label=f"ZOOM_{z_idx}", mime_type="image/jpeg", data=crop_bytes)
                    )

                if zoom_payloads:
                    await _set_stage(
                        session,
                        analysis=analysis,
                        jobs=deps.jobs,
                        status=AnalysisStatus.PROCESSING,
                        stage=AnalysisStage.ZOOM,
                        timings=timings,
                        clock=deps.clock,
                    )
                    t0 = time.perf_counter()
                    zoom_call = await deps.llm.observe_images(
                        images=zoom_payloads,
                        system_instruction=OBSERVER_SYSTEM_INSTRUCTION,
                        prompt=build_observer_prompt(
                            equipment_name=equipment.name,
                            equipment_category=equipment.category,
                            labels=[p.label for p in zoom_payloads],
                        ),
                        json_schema=OBSERVER_JSON_SCHEMA,
                    )
                    analysis.provider = zoom_call.provider
                    analysis.observer_model = zoom_call.model
                    zoom_parsed = ObserverResult.model_validate(_parse_json_object(zoom_call.text))
                    base_idx = len(observer_result.observations)
                    merged = [
                        *observer_result.observations,
                        *[
                            item.model_copy(update={"obs_id": f"OBS_{base_idx + i}"})
                            for i, item in enumerate(zoom_parsed.observations)
                        ],
                    ]
                    observer_result = observer_result.model_copy(
                        update={
                            "observations": merged,
                            "cannot_determine": [
                                *observer_result.cannot_determine,
                                *zoom_parsed.cannot_determine,
                            ],
                        }
                    )
                    timings["zoom"] = int((time.perf_counter() - t0) * 1000)

            # --- Stage 5: Pure-Python Readings Engine ---
            await _set_stage(
                session,
                analysis=analysis,
                jobs=deps.jobs,
                status=AnalysisStatus.PROCESSING,
                stage=AnalysisStage.READINGS,
                timings=timings,
                clock=deps.clock,
            )
            t0 = time.perf_counter()
            hist_faults = list(
                (
                    await session.execute(
                        select(FaultReport)
                        .where(
                            FaultReport.organization_id == organization_id,
                            FaultReport.equipment_id == equipment.id,
                            FaultReport.id != fault.id,
                            FaultReport.status.in_(("submitted", "reviewed")),
                        )
                        .order_by(FaultReport.observed_at.desc())
                        .limit(20)
                    )
                )
                .scalars()
                .all()
            )
            hist_params = [hf.parameters for hf in hist_faults if isinstance(hf.parameters, dict)]
            readings_result = analyze_readings(
                current_parameters=fault.parameters if isinstance(fault.parameters, dict) else None,
                historical_parameters=hist_params,
                recurring_fault_count=len(hist_faults),
            )
            recent_wos = list(
                (
                    await session.execute(
                        select(WorkOrder)
                        .where(
                            WorkOrder.organization_id == organization_id,
                            WorkOrder.equipment_id == equipment.id,
                        )
                        .order_by(WorkOrder.created_at.desc())
                        .limit(5)
                    )
                )
                .scalars()
                .all()
            )
            history_events: list[dict[str, Any]] = [
                {
                    "hist_id": f"HIST_WO_{i}",
                    "type": "work_order",
                    "work_order_no": wo.work_order_no,
                    "status": wo.status,
                    "issue": wo.issue,
                }
                for i, wo in enumerate(recent_wos)
            ]
            timings["readings"] = int((time.perf_counter() - t0) * 1000)

            # --- Stage 6: Qualitative YAML Library + Tenant Hybrid RAG ---
            await _set_stage(
                session,
                analysis=analysis,
                jobs=deps.jobs,
                status=AnalysisStatus.PROCESSING,
                stage=AnalysisStage.RETRIEVING,
                timings=timings,
                clock=deps.clock,
            )
            t0 = time.perf_counter()
            library_entries = deps.knowledge_library.get_entries_for_category(equipment.category)
            manual_hits: list[FusedChunkResult] = []
            rag_query = " ".join(
                filter(
                    None,
                    [
                        equipment.name,
                        equipment.category,
                        fault.symptoms or "",
                        " ".join(o.kind for o in observer_result.observations),
                    ],
                )
            ).strip()
            if rag_query:
                try:
                    q_vecs = await deps.embedder.embed_texts(
                        [rag_query], task_type="RETRIEVAL_QUERY"
                    )
                    # Isolate retrieval inside a SAVEPOINT so DB errors never abort the pipeline tx.
                    async with session.begin_nested():
                        manual_hits = await hybrid_search_chunks(
                            session,
                            organization_id=organization_id,
                            query_text=rag_query,
                            query_embedding=q_vecs[0],
                            equipment_id=equipment.id,
                            equipment_category=equipment.category,
                            top_n=5,
                        )
                except Exception as exc:
                    logger.warning("rag_retrieval_skipped", error=type(exc).__name__)
                    manual_hits = []

            analysis.retrieved_chunk_ids = [
                {"chunk_id": str(h.chunk_id), "citation_id": h.citation_id} for h in manual_hits
            ]
            timings["retrieving"] = int((time.perf_counter() - t0) * 1000)

            # --- Stage 7: Reasoner (provenance-tagged, untrusted data framed) ---
            await _set_stage(
                session,
                analysis=analysis,
                jobs=deps.jobs,
                status=AnalysisStatus.PROCESSING,
                stage=AnalysisStage.REASONING,
                timings=timings,
                clock=deps.clock,
            )
            t0 = time.perf_counter()
            manual_payload = [
                {
                    "citation_id": h.citation_id,
                    "document_id": str(h.document_id),
                    "document_title": h.document_title,
                    "page_number": h.page_number or 1,
                    "section_heading": h.section_heading,
                    "content": h.content,
                }
                for h in manual_hits
            ]
            reason_prompt = build_reasoner_prompt(
                equipment_code=equipment.equipment_code,
                equipment_name=equipment.name,
                equipment_category=equipment.category,
                danger_flag=fault.danger_flag,
                symptoms=fault.symptoms,
                parameters=fault.parameters if isinstance(fault.parameters, dict) else None,
                prior_notes=fault.prior_notes,
                image_quality_issues=quality_issues,
                observations=[o.model_dump() for o in observer_result.observations],
                cannot_determine=observer_result.cannot_determine,
                readings_summary=readings_result.to_dict(),
                history_events=history_events,
                library_entries=library_entries,
                manual_chunks=manual_payload,
            )
            reason_call = await deps.llm.reason_json(
                system_instruction=REASONER_SYSTEM_INSTRUCTION,
                prompt=reason_prompt,
                json_schema=REASONER_JSON_SCHEMA,
            )
            analysis.provider = reason_call.provider
            analysis.reasoner_model = reason_call.model
            timings["reasoning"] = int((time.perf_counter() - t0) * 1000)

            # --- Stage 8: Deterministic Safety & Citation Guard (+ single repair retry) ---
            await _set_stage(
                session,
                analysis=analysis,
                jobs=deps.jobs,
                status=AnalysisStatus.PROCESSING,
                stage=AnalysisStage.VALIDATING,
                timings=timings,
                clock=deps.clock,
            )
            t0 = time.perf_counter()
            allowed_refs: set[str] = {o.obs_id for o in observer_result.observations}
            allowed_refs.update(s.signal_id for s in readings_result.signals)
            allowed_refs.update(str(e["failure_mode_id"]) for e in library_entries)
            allowed_refs.update(str(h["hist_id"]) for h in history_events)
            allowed_refs.add("REPORTED")
            allowed_manual_chunks = {h.citation_id: h.content for h in manual_hits}
            input_corpus = " ".join(
                filter(
                    None,
                    [
                        fault.symptoms or "",
                        fault.prior_notes or "",
                        json.dumps(fault.parameters or {}),
                        " ".join(observer_result.untrusted_ocr_summary),
                    ],
                )
            )

            raw_obj = _parse_json_object(reason_call.text)
            outcome = validate_and_enforce_analysis(
                raw_payload=raw_obj,
                analysis_id=str(analysis.id),
                fault_id=str(fault.id),
                model_version=f"{reason_call.provider}:{reason_call.model}",
                generated_at=deps.clock.now_utc(),
                danger_flag=fault.danger_flag,
                allowed_evidence_refs=allowed_refs,
                allowed_manual_chunks=allowed_manual_chunks,
                input_text_corpus=input_corpus,
            )
            if not outcome.passed:
                # Single repair attempt listing exact violations.
                repair_prompt = build_repair_prompt(
                    base_prompt=reason_prompt,
                    violations=outcome.violations,
                )
                repair_call = await deps.llm.reason_json(
                    system_instruction=REASONER_SYSTEM_INSTRUCTION,
                    prompt=repair_prompt,
                    json_schema=REASONER_JSON_SCHEMA,
                )
                analysis.provider = repair_call.provider
                analysis.reasoner_model = repair_call.model
                repaired_obj = _parse_json_object(repair_call.text)
                outcome = validate_and_enforce_analysis(
                    raw_payload=repaired_obj,
                    analysis_id=str(analysis.id),
                    fault_id=str(fault.id),
                    model_version=f"{repair_call.provider}:{repair_call.model}",
                    generated_at=deps.clock.now_utc(),
                    danger_flag=fault.danger_flag,
                    allowed_evidence_refs=allowed_refs,
                    allowed_manual_chunks=allowed_manual_chunks,
                    input_text_corpus=input_corpus,
                )

            if outcome.passed and outcome.result is not None and analysis.mode == "thorough":
                # Optional thorough mode: lightweight claim-verification pass, re-guarded.
                try:
                    verify_prompt = build_thorough_verify_prompt(
                        base_prompt=reason_prompt,
                        draft_result=outcome.result.model_dump(mode="json"),
                    )
                    verify_call = await deps.llm.reason_json(
                        system_instruction=REASONER_SYSTEM_INSTRUCTION,
                        prompt=verify_prompt,
                        json_schema=REASONER_JSON_SCHEMA,
                    )
                    verified_outcome = validate_and_enforce_analysis(
                        raw_payload=_parse_json_object(verify_call.text),
                        analysis_id=str(analysis.id),
                        fault_id=str(fault.id),
                        model_version=f"{verify_call.provider}:{verify_call.model}",
                        generated_at=deps.clock.now_utc(),
                        danger_flag=fault.danger_flag,
                        allowed_evidence_refs=allowed_refs,
                        allowed_manual_chunks=allowed_manual_chunks,
                        input_text_corpus=input_corpus,
                    )
                    if verified_outcome.passed and verified_outcome.result is not None:
                        outcome = verified_outcome
                        analysis.provider = verify_call.provider
                        analysis.reasoner_model = verify_call.model
                except Exception as exc:
                    logger.warning("thorough_verify_pass_skipped", error=type(exc).__name__)

            timings["validating"] = int((time.perf_counter() - t0) * 1000)

            if not outcome.passed or outcome.result is None:
                analysis.error_code = "AI_UNAVAILABLE"
                analysis.error_message = (
                    "AI output did not pass safety and grounding checks. "
                    "Your fault report is safely saved; please retry analysis."
                )
                analysis.completed_at = deps.clock.now_utc()
                await _set_stage(
                    session,
                    analysis=analysis,
                    jobs=deps.jobs,
                    status=AnalysisStatus.FAILED,
                    stage=AnalysisStage.FAILED,
                    timings=timings,
                    clock=deps.clock,
                )
                return

            analysis.structured_result = outcome.result.model_dump(mode="json")
            analysis.completed_at = deps.clock.now_utc()
            if outcome.result.risk_level == "critical":
                await notify_ai_critical_risk(
                    session,
                    organization_id=organization_id,
                    analysis_id=analysis.id,
                    fault_id=fault.id,
                    equipment_id=equipment.id,
                    equipment_code=equipment.equipment_code,
                    clock=deps.clock,
                )
            await _set_stage(
                session,
                analysis=analysis,
                jobs=deps.jobs,
                status=AnalysisStatus.READY,
                stage=AnalysisStage.READY,
                timings=timings,
                clock=deps.clock,
            )

        except Exception as exc:
            await session.rollback()
            logger.warning(
                "analysis_pipeline_failed",
                analysis_id=str(analysis_id),
                error=type(exc).__name__,
            )
            async with deps.session_factory() as err_session:
                await bind_tenant_rls(err_session, organization_id)
                row = (
                    await err_session.execute(
                        select(AIAnalysis).where(
                            AIAnalysis.organization_id == organization_id,
                            AIAnalysis.id == analysis_id,
                        )
                    )
                ).scalar_one_or_none()
                if row is not None:
                    safe_msg = (
                        exc.message
                        if isinstance(exc, AppError)
                        else (
                            "AI analysis failed temporarily. "
                            "Your fault report is saved; please retry."
                        )
                    )
                    row.error_code = "AI_UNAVAILABLE"
                    row.error_message = safe_msg
                    row.completed_at = deps.clock.now_utc()
                    await _set_stage(
                        err_session,
                        analysis=row,
                        jobs=deps.jobs,
                        status=AnalysisStatus.FAILED,
                        stage=AnalysisStage.FAILED,
                        timings=timings,
                        clock=deps.clock,
                    )


async def recover_stale_analyses(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    stale_minutes: int = 5,
) -> int:
    """Mark stale 'processing' rows as safely failed across all orgs on app startup (ADR-007)."""
    try:
        async with session_factory() as session:
            count = int(
                (
                    await session.execute(
                        text("SELECT fn_recover_stale_analyses(:p_stale_minutes)"),
                        {"p_stale_minutes": stale_minutes},
                    )
                ).scalar_one()
            )
            await session.commit()
            if count > 0:
                logger.warning("stale_analyses_recovered", count=count)
            return count
    except Exception as exc:
        logger.warning("stale_analysis_recovery_skipped", error=type(exc).__name__)
        return 0
