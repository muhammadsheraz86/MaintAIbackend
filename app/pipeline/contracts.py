"""Strict Pydantic v2 contracts for Observer output, Reasoner output, and disclaimers."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_VERSION = "2.1.0"

# Exact mandatory display disclaimer from MaintAI PRD v2.0 p.9
MANDATORY_AI_DISCLAIMER = (
    "AI-assisted technical analysis supports qualified maintenance personnel. "
    "It is not a certified diagnosis, safety authorization or replacement for "
    "manufacturer instructions and approved site procedures. Authorized personnel "
    "must verify recommendations before implementation."
)

ESCALATION_BANNER_PREFIX = (
    "STOP WORK / ESCALATE: Potential serious hazard detected. Stop work immediately, "
    "follow approved site safety procedures and energy isolation/LOTO, and contact "
    "authorized personnel before any inspection or intervention."
)

ObservationKind = Literal[
    "leak",
    "corrosion",
    "crack",
    "heat_discoloration",
    "wear",
    "loose_or_missing_part",
    "debris",
    "oil_stain",
    "other",
]
VisualSeverity = Literal["low", "moderate", "high"]
RiskLevel = Literal["low", "medium", "high", "critical"]
UncertaintyLabel = Literal["possible", "plausible", "requires_verification"]


def convert_gemini_box_to_unit(
    box_2d: list[int | float],
) -> tuple[float, float, float, float] | None:
    """Convert Gemini native [ymin, xmin, ymax, xmax] (0-1000) to normalized [0,1]."""
    if len(box_2d) != 4:
        return None
    vals = [float(v) for v in box_2d]
    # If any coordinate exceeds 1.0, assume Gemini 0-1000 scale.
    scale = 1000.0 if max(vals) > 1.0 else 1.0
    ymin, xmin, ymax, xmax = (max(0.0, min(1.0, v / scale)) for v in vals)
    if ymax <= ymin or xmax <= xmin:
        return None
    return (round(ymin, 4), round(xmin, 4), round(ymax, 4), round(xmax, 4))


class VisualObservation(BaseModel):
    """Single visible-only observation from Stage 3/4 Observer (NO root-cause claims)."""

    model_config = ConfigDict(extra="ignore")

    obs_id: str = Field(default="OBS_0")
    image_label: str = Field(default="IMG_0")
    kind: ObservationKind = "other"
    location: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=500)
    visual_severity: VisualSeverity = "low"
    ambiguous: bool = False
    box_2d: list[float] = Field(default_factory=list)
    ocr_text: list[str] = Field(default_factory=list)

    @field_validator("box_2d", mode="before")
    @classmethod
    def _coerce_box_2d(cls, value: Any) -> list[Any]:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return []

    @field_validator("ocr_text", mode="before")
    @classmethod
    def _coerce_ocr_text(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []


class ObserverResult(BaseModel):
    """Structured output of Stage 3 Observer (and merged Stage 4 Zoom Pass)."""

    model_config = ConfigDict(extra="ignore")

    observations: list[VisualObservation] = Field(default_factory=list)
    cannot_determine: list[str] = Field(default_factory=list)
    untrusted_ocr_summary: list[str] = Field(default_factory=list)


class ManualReferenceOutput(BaseModel):
    """Citation reference linking AI claims to retrieved org manual chunks (v2.1)."""

    model_config = ConfigDict(extra="forbid")

    citation_id: str = Field(min_length=3, max_length=64)
    document_id: str
    document_title: str
    page_number: int = Field(ge=1)
    excerpt_summary: str = Field(min_length=1, max_length=500)


class PossibleCauseOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=160)
    rationale: str = Field(min_length=5, max_length=1000)
    evidence_refs: list[str] = Field(min_length=1)
    missing: list[str] = Field(default_factory=list)
    uncertainty: UncertaintyLabel = "requires_verification"
    verification_method: str = Field(min_length=3, max_length=500)


class TroubleshootingStepOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: int = Field(ge=1)
    activity: str = Field(min_length=3, max_length=300)
    purpose: str = Field(min_length=3, max_length=400)
    tools: list[str] = Field(default_factory=list)
    observation: str = Field(min_length=2, max_length=400)
    interpretation: str = Field(min_length=2, max_length=500)
    safety_prerequisites: list[str] = Field(default_factory=list)


class AnalysisStructuredResult(BaseModel):
    """Canonical validated Stage 8 structured analysis result (PRD v2.0 + v2.1)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = SCHEMA_VERSION
    analysis_id: str
    fault_id: str
    model_version: str
    generated_at: datetime
    summary: str = Field(min_length=10, max_length=1500)
    observed_evidence: list[str] = Field(default_factory=list)
    reported_symptoms: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    manual_references: list[ManualReferenceOutput] = Field(default_factory=list)
    risk_level: RiskLevel
    safety_warning: str = Field(min_length=5, max_length=1200)
    safety_precautions: list[str] = Field(default_factory=list)
    possible_causes: list[PossibleCauseOutput] = Field(min_length=1)
    troubleshooting_steps: list[TroubleshootingStepOutput] = Field(min_length=1)
    corrective_actions: list[str] = Field(default_factory=list)
    preventive_actions: list[str] = Field(default_factory=list)
    verification_requirements: list[str] = Field(default_factory=list)
    disclaimer: str = MANDATORY_AI_DISCLAIMER


# Flat provider-side JSON schemas (strict Pydantic validation runs server-side in Stage 8).
OBSERVER_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "observations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "obs_id": {"type": "string"},
                    "image_label": {"type": "string"},
                    "kind": {"type": "string"},
                    "location": {"type": "string"},
                    "description": {"type": "string"},
                    "visual_severity": {"type": "string"},
                    "ambiguous": {"type": "boolean"},
                    "box_2d": {"type": "array", "items": {"type": "number"}},
                    "ocr_text": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["image_label", "kind", "location", "description"],
            },
        },
        "cannot_determine": {"type": "array", "items": {"type": "string"}},
        "untrusted_ocr_summary": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["observations", "cannot_determine"],
}

REASONER_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "observed_evidence": {"type": "array", "items": {"type": "string"}},
        "reported_symptoms": {"type": "array", "items": {"type": "string"}},
        "missing_information": {"type": "array", "items": {"type": "string"}},
        "manual_references": {"type": "array", "items": {"type": "object"}},
        "risk_level": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "safety_warning": {"type": "string"},
        "safety_precautions": {"type": "array", "items": {"type": "string"}},
        "possible_causes": {"type": "array", "items": {"type": "object"}},
        "troubleshooting_steps": {"type": "array", "items": {"type": "object"}},
        "corrective_actions": {"type": "array", "items": {"type": "string"}},
        "preventive_actions": {"type": "array", "items": {"type": "string"}},
        "verification_requirements": {"type": "array", "items": {"type": "string"}},
        "disclaimer": {"type": "string"},
    },
    "required": [
        "summary",
        "risk_level",
        "safety_warning",
        "possible_causes",
        "troubleshooting_steps",
        "disclaimer",
    ],
}
