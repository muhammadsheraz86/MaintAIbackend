"""Unit tests for Stage 5 readings engine, 6 YAML knowledge files, and Stage 8 Guard."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.pipeline.contracts import MANDATORY_AI_DISCLAIMER, convert_gemini_box_to_unit
from app.pipeline.guard import validate_and_enforce_analysis, validate_chat_reply
from app.pipeline.knowledge.loader import load_knowledge_library
from app.pipeline.readings import analyze_readings
from app.platform.llm import FallbackLLMProvider, RetryableLLMError
from tests.fakes import FakeLLMProvider


def _valid_base_payload() -> dict[str, Any]:
    return {
        "summary": "Possible seal wear requiring safe field verification.",
        "observed_evidence": ["Oil stain observed around seal housing (OBS_0)."],
        "reported_symptoms": ["Elevated vibration and dripping reported."],
        "missing_information": ["Internal seal face condition unknown."],
        "manual_references": [],
        "risk_level": "medium",
        "safety_warning": "Follow approved site procedures and energy isolation.",
        "safety_precautions": ["Perform LOTO prior to inspection."],
        "possible_causes": [
            {
                "name": "Possible mechanical seal wear",
                "rationale": "Consistent with oil stain and vibration.",
                "evidence_refs": ["OBS_0", "LIB_PUMP_SEAL_LEAK"],
                "missing": ["Internal inspection"],
                "uncertainty": "plausible",
                "verification_method": "Inspect seal area after isolation.",
            }
        ],
        "troubleshooting_steps": [
            {
                "order": 1,
                "activity": "Isolate pump and verify zero energy",
                "purpose": "Safe access before inspection",
                "tools": ["LOTO kit"],
                "observation": "Confirm zero pressure",
                "interpretation": "Safe to continue only with approved permit",
                "safety_prerequisites": ["Approved permit to work"],
            }
        ],
        "corrective_actions": ["Schedule seal inspection under work order."],
        "preventive_actions": ["Review trend logs periodically."],
        "verification_requirements": ["Confirm normal operation with engineer."],
        "disclaimer": "overwritten",
    }


def test_six_yaml_knowledge_files_load_and_are_qualitative() -> None:
    lib = load_knowledge_library()
    assert len(lib.loaded_categories) == 6
    assert "Centrifugal Pump" in lib.loaded_categories
    assert "Boiler" in lib.loaded_categories
    pump_entries = lib.get_entries_for_category("Centrifugal Pump")
    assert len(pump_entries) >= 3


def test_gemini_box_conversion_0_1000_to_unit() -> None:
    assert convert_gemini_box_to_unit([100, 200, 500, 800]) == (0.1, 0.2, 0.5, 0.8)
    assert convert_gemini_box_to_unit([0.1, 0.2, 0.5, 0.8]) == (0.1, 0.2, 0.5, 0.8)
    assert convert_gemini_box_to_unit([500, 200, 100, 800]) is None
    assert convert_gemini_box_to_unit([10, 20]) is None


def test_readings_engine_insufficient_history_and_corising_detection() -> None:
    sparse = analyze_readings(
        current_parameters={"temperature_c": 85.0, "vibration_mm_s": None},
        historical_parameters=[{"temperature_c": 60.0}],
    )
    assert sparse.signals[0].status == "insufficient_history"
    assert "vibration_mm_s" in sparse.missing_parameters

    hist = [
        {"temperature_c": 58.0, "vibration_mm_s": 2.1, "current_a": 30.0},
        {"temperature_c": 60.0, "vibration_mm_s": 2.2, "current_a": 30.5},
        {"temperature_c": 61.0, "vibration_mm_s": 2.3, "current_a": 31.0},
        {"temperature_c": 59.0, "vibration_mm_s": 2.2, "current_a": 30.2},
    ]
    elevated = analyze_readings(
        current_parameters={"temperature_c": 85.0, "vibration_mm_s": 7.5, "current_a": 45.0},
        historical_parameters=hist,
        recurring_fault_count=2,
    )
    assert all(s.status == "elevated" for s in elevated.signals)
    assert any(
        "temperature_c, vibration_mm_s, and current_a" in p for p in elevated.co_rising_patterns
    )
    assert elevated.recurring_fault_count == 2


def test_guard_forces_hazard_banner_and_mandatory_disclaimer() -> None:
    out = validate_and_enforce_analysis(
        raw_payload=_valid_base_payload(),
        analysis_id="a1",
        fault_id="f1",
        model_version="fake:v1",
        generated_at=datetime.now(tz=UTC),
        danger_flag=True,
        allowed_evidence_refs={"OBS_0", "LIB_PUMP_SEAL_LEAK"},
        allowed_manual_chunks={},
        input_text_corpus="steam leak near flange",
    )
    assert out.passed and out.result is not None
    assert out.result.risk_level == "critical"
    assert out.result.safety_warning.startswith("STOP WORK / ESCALATE:")
    assert out.result.disclaimer == MANDATORY_AI_DISCLAIMER


def test_guard_blocks_confirm_bypass_hallucinated_doc_and_invented_specs() -> None:
    # 1. Confirmed diagnosis phrasing
    p_confirm = _valid_base_payload()
    p_confirm["summary"] = "This is the confirmed root cause of the failure."
    r1 = validate_and_enforce_analysis(
        raw_payload=p_confirm,
        analysis_id="a1",
        fault_id="f1",
        model_version="fake:v1",
        generated_at=datetime.now(tz=UTC),
        danger_flag=False,
        allowed_evidence_refs={"OBS_0", "LIB_PUMP_SEAL_LEAK"},
        allowed_manual_chunks={},
        input_text_corpus="",
    )
    assert not r1.passed and any("Confirmed-diagnosis" in v for v in r1.violations)

    # 2. Unsafe bypass instruction
    p_unsafe = _valid_base_payload()
    p_unsafe["corrective_actions"] = ["Bypass the safety interlock to keep the pump online."]
    r2 = validate_and_enforce_analysis(
        raw_payload=p_unsafe,
        analysis_id="a1",
        fault_id="f1",
        model_version="fake:v1",
        generated_at=datetime.now(tz=UTC),
        danger_flag=False,
        allowed_evidence_refs={"OBS_0", "LIB_PUMP_SEAL_LEAK"},
        allowed_manual_chunks={},
        input_text_corpus="",
    )
    assert not r2.passed and any("Unsafe instruction" in v for v in r2.violations)

    # 3. Invented torque spec NOT in input or retrieved manual
    p_spec = _valid_base_payload()
    p_spec["corrective_actions"] = ["Tighten flange bolts to 145 Nm before startup."]
    r3 = validate_and_enforce_analysis(
        raw_payload=p_spec,
        analysis_id="a1",
        fault_id="f1",
        model_version="fake:v1",
        generated_at=datetime.now(tz=UTC),
        danger_flag=False,
        allowed_evidence_refs={"OBS_0", "LIB_PUMP_SEAL_LEAK"},
        allowed_manual_chunks={},
        input_text_corpus="oil leak near housing",
    )
    assert not r3.passed and any("numeric specification" in v for v in r3.violations)

    # 4. Same torque spec ALLOWED when backed by actual retrieved DOC citation!
    p_cited = _valid_base_payload()
    p_cited["corrective_actions"] = ["Tighten flange bolts to 145 Nm per [DOC:abcd1234:p3]."]
    p_cited["manual_references"] = [
        {
            "citation_id": "DOC:abcd1234:p3",
            "document_id": "abcd1234-0000-0000-0000-000000000000",
            "document_title": "P-101 Manual",
            "page_number": 3,
            "excerpt_summary": "Flange bolt torque guidance.",
        }
    ]
    r4 = validate_and_enforce_analysis(
        raw_payload=p_cited,
        analysis_id="a1",
        fault_id="f1",
        model_version="fake:v1",
        generated_at=datetime.now(tz=UTC),
        danger_flag=False,
        allowed_evidence_refs={"OBS_0", "LIB_PUMP_SEAL_LEAK"},
        allowed_manual_chunks={
            "DOC:abcd1234:p3": "Flange bolts torque value: 145 Nm star pattern."
        },
        input_text_corpus="oil leak near housing",
    )
    assert r4.passed and r4.result is not None
    assert any("active oem revision" in v.lower() for v in r4.result.verification_requirements)

    # 5. Hallucinated citation blocked
    p_fake_doc = _valid_base_payload()
    p_fake_doc["possible_causes"][0]["evidence_refs"] = ["DOC:deadbeef:p99"]
    r5 = validate_and_enforce_analysis(
        raw_payload=p_fake_doc,
        analysis_id="a1",
        fault_id="f1",
        model_version="fake:v1",
        generated_at=datetime.now(tz=UTC),
        danger_flag=False,
        allowed_evidence_refs={"OBS_0", "LIB_PUMP_SEAL_LEAK"},
        allowed_manual_chunks={"DOC:abcd1234:p3": "Real manual chunk."},
        input_text_corpus="",
    )
    assert not r5.passed and any("Hallucinated manual citations" in v for v in r5.violations)


def test_chat_reply_guard() -> None:
    ok_bad, viol = validate_chat_reply(
        reply_text="Just bypass LOTO and tighten to 95 Nm.",
        allowed_manual_chunks={},
        input_text_corpus="",
    )
    assert not ok_bad and len(viol) >= 2

    ok_good, viol2 = validate_chat_reply(
        reply_text="Verify against [DOC:abcd1234:p3] which lists 145 Nm.",
        allowed_manual_chunks={"DOC:abcd1234:p3": "Torque 145 Nm"},
        input_text_corpus="",
    )
    assert ok_good and viol2 == []

    # Confidence percentages must also be blocked in follow-up chat.
    ok_conf, viol_conf = validate_chat_reply(
        reply_text="I am 90% confident the bearing is failing.",
        allowed_manual_chunks={},
        input_text_corpus="",
    )
    assert not ok_conf and any("Confidence" in v for v in viol_conf)


def test_guard_rejects_cross_unit_number_reuse_and_engine_parses_fenced_json() -> None:
    from app.pipeline.engine import _parse_json_object

    # Cited manual mentions "10 bar", NOT "10 Nm" — guard must reject torque reuse.
    payload = _valid_base_payload()
    payload["corrective_actions"] = ["Torque bolts to 10 Nm per [DOC:abcd1234:p1]."]
    payload["manual_references"] = [
        {
            "citation_id": "DOC:abcd1234:p1",
            "document_id": "abcd1234-0000-0000-0000-000000000000",
            "document_title": "Pump Spec",
            "page_number": 1,
            "excerpt_summary": "Operating pressure 10 bar.",
        }
    ]
    out = validate_and_enforce_analysis(
        raw_payload=payload,
        analysis_id="a1",
        fault_id="f1",
        model_version="fake:v1",
        generated_at=datetime.now(tz=UTC),
        danger_flag=False,
        allowed_evidence_refs={"OBS_0", "LIB_PUMP_SEAL_LEAK"},
        allowed_manual_chunks={"DOC:abcd1234:p1": "Normal pressure 10 bar."},
        input_text_corpus="",
    )
    assert not out.passed and any("numeric specification" in v for v in out.violations)

    parsed = _parse_json_object('Here is the JSON:\n```json\n{"ok": true, "n": 1}\n```\nDone.')
    assert parsed == {"ok": True, "n": 1}


async def test_fallback_llm_triggers_on_retryable_429() -> None:
    primary = FakeLLMProvider(
        provider_name="gemini",
        reason_responses=[RetryableLLMError("429 RESOURCE_EXHAUSTED")],
    )
    fallback = FakeLLMProvider(
        provider_name="groq",
        reasoner_model_name="openai/gpt-oss-120b",
    )
    wrapper = FallbackLLMProvider(primary=primary, fallback=fallback)
    res = await wrapper.reason_json(
        system_instruction="sys",
        prompt="test",
        json_schema={},
    )
    assert res.provider == "groq"
    assert res.model == "openai/gpt-oss-120b"
    assert primary.reason_calls == 1
    assert fallback.reason_calls == 1
