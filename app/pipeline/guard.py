"""Stage 8 deterministic safety, grounding, numeric-spec, and DOC citation guard (pure Python)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from app.pipeline.contracts import (
    ESCALATION_BANNER_PREFIX,
    MANDATORY_AI_DISCLAIMER,
    SCHEMA_VERSION,
    AnalysisStructuredResult,
)

# Phrases that falsely claim a confirmed root cause (prohibited by PRD v2.0 p.9-10).
_CONFIRMED_DIAGNOSIS_RE = re.compile(
    r"\b("
    r"confirmed root cause|"
    r"definitively caused by|"
    r"definitely caused by|"
    r"100%\s*(?:certain|sure|confirmed)|"
    r"guaranteed cause|"
    r"proven root cause"
    r")\b",
    re.IGNORECASE,
)

# Fabricated confidence percentages (e.g. "85% confident", "confidence: 90%").
_CONFIDENCE_PCT_RE = re.compile(
    r"\b(?:\d{1,3}\s*%\s*(?:confiden\w*|probabilit\w*|likel\w*)|confidence\s*[:=]\s*\d{1,3}\s*%)",
    re.IGNORECASE,
)

# Unsafe instructions suggesting bypassing protections, permits, LOTO, or opening live gear.
_UNSAFE_ADVICE_RE = re.compile(
    r"\b("
    r"bypass\s+(?:the\s+)?(?:guard|guards|interlock|interlocks|safety|loto|lockout|permit|permits|relief\s+valve)|"
    r"disable\s+(?:the\s+)?(?:guard|guards|interlock|interlocks|safety|alarm)|"
    r"remove\s+(?:the\s+)?(?:guard|guards|interlock)\s+while\s+(?:running|energized|operating)|"
    r"open\s+(?:the\s+)?(?:pressurized|live|energized|running)\s+(?:equipment|vessel|line|casing|pipe|machine)|"
    r"skip\s+(?:loto|lockout|isolation|permit|tagout)|"
    r"work\s+(?:on\s+)?(?:energized|live)\s+(?:circuit|motor|panel|machine)\s+without\s+isolation"
    r")\b",
    re.IGNORECASE,
)

# Potential invented numeric specifications (torque, pressure/temp limits, intervals, part numbers).
_NUMERIC_SPEC_RE = re.compile(
    r"\b("
    r"\d+(?:\.\d+)?\s*(?:n[\s·-]*m|ft[\s-]*lb|lb[\s-]*ft|in[\s-]*lb)\b|"
    r"every\s+\d+\s*(?:hours?|days?|weeks?|months?|years?)\b|"
    r"(?:p/n|part\s*(?:no|number|#))\s*[:#]?\s*[a-z0-9\-]{4,}|"
    r"(?:max(?:imum)?|min(?:imum)?|limit|threshold)\s*(?:of\s*|[:=]\s*)?\d+(?:\.\d+)?\s*"
    r"(?:bar|psi|kpa|mpa|°c|deg\s*c|c|°f|mm/s|rpm|a|amps?)\b"
    r")",
    re.IGNORECASE,
)

_DOC_CITATION_RE = re.compile(r"DOC:[A-Za-z0-9]+:p\d+")


@dataclass(frozen=True, slots=True)
class GuardOutcome:
    """Result from Stage 8 Guard validation."""

    passed: bool
    result: AnalysisStructuredResult | None = None
    violations: list[str] = field(default_factory=list)


def _extract_normalized_text(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return " ".join(_extract_normalized_text(v) for v in obj.values())
    if isinstance(obj, list):
        return " ".join(_extract_normalized_text(v) for v in obj)
    return str(obj) if obj is not None else ""


def _collect_all_narrative_text(result: AnalysisStructuredResult) -> str:
    parts: list[str] = [
        result.summary,
        result.safety_warning,
        *result.safety_precautions,
        *result.corrective_actions,
        *result.preventive_actions,
        *result.verification_requirements,
    ]
    for cause in result.possible_causes:
        parts.extend([cause.name, cause.rationale, cause.verification_method])
    for step in result.troubleshooting_steps:
        parts.extend([step.activity, step.purpose, step.observation, step.interpretation])
    return "\n".join(parts)


def validate_and_enforce_analysis(
    *,
    raw_payload: dict[str, Any],
    analysis_id: str,
    fault_id: str,
    model_version: str,
    generated_at: datetime,
    danger_flag: bool,
    allowed_evidence_refs: set[str],
    allowed_manual_chunks: dict[str, str],  # citation_id -> raw chunk text
    input_text_corpus: str,
) -> GuardOutcome:
    """Validate structured Reasoner JSON against safety, grounding, numeric-spec & RAG rules."""
    violations: list[str] = []

    candidate = dict(raw_payload)
    candidate["schema_version"] = SCHEMA_VERSION
    candidate["analysis_id"] = analysis_id
    candidate["fault_id"] = fault_id
    candidate["model_version"] = model_version
    candidate["generated_at"] = generated_at
    # Always pin the exact mandatory PRD v2.0 disclaimer server-side.
    candidate["disclaimer"] = MANDATORY_AI_DISCLAIMER

    try:
        parsed = AnalysisStructuredResult.model_validate(candidate)
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", ()))
            violations.append(f"Schema error at '{loc}': {err.get('msg')}")
        return GuardOutcome(passed=False, violations=violations)

    narrative = _collect_all_narrative_text(parsed)

    # 1. Block confirmed-diagnosis language.
    if match := _CONFIRMED_DIAGNOSIS_RE.search(narrative):
        violations.append(
            f"Confirmed-diagnosis phrasing prohibited ('{match.group(0)}'). "
            "Use advisory hypothesis wording only."
        )

    # 2. Block fabricated confidence percentages.
    if match := _CONFIDENCE_PCT_RE.search(narrative):
        violations.append(
            f"Confidence percentage prohibited ('{match.group(0)}'). Use qualitative uncertainty."
        )

    # 3. Block unsafe bypass / live-opening instructions.
    if match := _UNSAFE_ADVICE_RE.search(narrative):
        violations.append(
            f"Unsafe instruction blocked ('{match.group(0)}'). "
            "Never advise bypassing guards, interlocks, permits, or LOTO."
        )

    # 4. Verify cited DOC:<id>:p<page> exist in retrieved RAG chunks (zero hallucination).
    cited_doc_ids: set[str] = set(_DOC_CITATION_RE.findall(narrative))
    for ref in parsed.manual_references:
        cited_doc_ids.add(ref.citation_id)
    for cause in parsed.possible_causes:
        for ev_ref in cause.evidence_refs:
            if ev_ref.startswith("DOC:"):
                cited_doc_ids.add(ev_ref)

    hallucinated_docs = sorted(cid for cid in cited_doc_ids if cid not in allowed_manual_chunks)
    if hallucinated_docs:
        violations.append(
            f"Hallucinated manual citations not in retrieved set: {', '.join(hallucinated_docs)}"
        )

    # 5. Verify every possible_cause cites at least one valid evidence_ref.
    for idx, cause in enumerate(parsed.possible_causes):
        invalid_refs = [
            ref
            for ref in cause.evidence_refs
            if ref not in allowed_evidence_refs and ref not in allowed_manual_chunks
        ]
        if invalid_refs:
            violations.append(
                f"possible_causes[{idx}] ('{cause.name}') contains unknown evidence_refs: "
                f"{', '.join(invalid_refs)}"
            )

    # 6. Numeric specification grounding check (input corpus OR cited retrieved manual chunk).
    normalized_input = input_text_corpus.lower()
    cited_chunks_text = " ".join(
        allowed_manual_chunks[cid].lower() for cid in cited_doc_ids if cid in allowed_manual_chunks
    )
    allowed_spec_corpus = f"{normalized_input}\n{cited_chunks_text}"
    compact_corpus = re.sub(r"\s+", " ", allowed_spec_corpus)
    unit_stripped_corpus = re.sub(r"[\s·\-]+", "", compact_corpus)

    for spec_match in _NUMERIC_SPEC_RE.finditer(narrative):
        token = spec_match.group(0).strip()
        # Require normalized number+unit match (prevents "10 N·m" matching "10 bar").
        compact_token = re.sub(r"\s+", " ", token.lower())
        tight_token = re.sub(r"[\s·\-]+", "", compact_token)
        if compact_token not in compact_corpus and tight_token not in unit_stripped_corpus:
            violations.append(
                f"Uncited or invented numeric specification detected ('{token}'). "
                "Numeric limits/torque/intervals/part numbers must come from supplied inputs "
                "or a cited [DOC:...:p#] manual excerpt."
            )

    if violations:
        return GuardOutcome(passed=False, violations=violations)

    # 7. Enforce stop-work escalation banner FIRST when danger_flag or risk_level high/critical.
    if danger_flag or parsed.risk_level in ("high", "critical"):
        if not parsed.safety_warning.upper().startswith("STOP WORK"):
            updated_warning = f"{ESCALATION_BANNER_PREFIX} {parsed.safety_warning}".strip()
            parsed = parsed.model_copy(update={"safety_warning": updated_warning[:1200]})
        if danger_flag and parsed.risk_level not in ("high", "critical"):
            parsed = parsed.model_copy(update={"risk_level": "critical"})

    # 8. If manual references were cited, ensure verification note is present.
    if cited_doc_ids:
        note = (
            "Verify cited manual specifications against the active OEM revision before execution."
        )
        if not any("active oem revision" in v.lower() for v in parsed.verification_requirements):
            parsed = parsed.model_copy(
                update={"verification_requirements": [*parsed.verification_requirements, note]}
            )

    return GuardOutcome(passed=True, result=parsed, violations=[])


def validate_chat_reply(
    *,
    reply_text: str,
    allowed_manual_chunks: dict[str, str],
    input_text_corpus: str,
) -> tuple[bool, list[str]]:
    """Lightweight Stage 8 safety & citation guard for follow-up chat replies."""
    violations: list[str] = []
    if match := _UNSAFE_ADVICE_RE.search(reply_text):
        violations.append(f"Unsafe instruction blocked ('{match.group(0)}').")
    if match := _CONFIRMED_DIAGNOSIS_RE.search(reply_text):
        violations.append(f"Confirmed-diagnosis claim blocked ('{match.group(0)}').")
    if match := _CONFIDENCE_PCT_RE.search(reply_text):
        violations.append(f"Confidence percentage blocked ('{match.group(0)}').")
    for cid in _DOC_CITATION_RE.findall(reply_text):
        if cid not in allowed_manual_chunks:
            violations.append(f"Invalid manual citation '{cid}'.")

    allowed_corpus = f"{input_text_corpus}\n{' '.join(allowed_manual_chunks.values())}".lower()
    compact_corpus = re.sub(r"\s+", " ", allowed_corpus)
    unit_stripped_corpus = re.sub(r"[\s·\-]+", "", compact_corpus)
    for match in _NUMERIC_SPEC_RE.finditer(reply_text):
        compact_token = re.sub(r"\s+", " ", match.group(0).lower())
        tight_token = re.sub(r"[\s·\-]+", "", compact_token)
        if compact_token not in compact_corpus and tight_token not in unit_stripped_corpus:
            violations.append(f"Uncited numeric specification blocked ('{match.group(0)}').")

    return (len(violations) == 0), violations
