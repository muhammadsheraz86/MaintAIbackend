"""Pydantic schemas for AI analysis jobs, reviews, troubleshooting steps, and chat."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.domain import AnalysisMode, AnalysisStage, AnalysisStatus


class AnalysisRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: AnalysisMode = AnalysisMode.STANDARD


class AnalysisStepState(BaseModel):
    step_index: int
    checked: bool
    note: str | None
    completed_by: uuid.UUID | None
    completed_at: datetime | None
    updated_at: datetime


class AnalysisResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    fault_id: uuid.UUID
    attempt_no: int
    status: AnalysisStatus
    stage: AnalysisStage
    mode: AnalysisMode
    provider: str | None
    observer_model: str | None
    reasoner_model: str | None
    embedding_model: str | None
    prompt_version: str | None
    retrieved_chunk_ids: list[dict[str, Any]]
    structured_result: dict[str, Any] | None
    stage_timings_ms: dict[str, Any]
    error_code: str | None
    error_message: str | None
    review_note: str | None
    verified_finding: str | None
    verified_evidence: str | None
    reviewed_by: uuid.UUID | None
    reviewed_at: datetime | None
    steps: list[AnalysisStepState]
    created_by: uuid.UUID
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AnalysisReviewRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "review_note": "Confirmed elevated bearing noise during acoustic check.",
                "verified_finding": "Drive-end bearing roughness verified on teardown.",
                "verified_evidence": "Bearing race pitting observed on inspection (WO-007).",
            }
        },
    )

    review_note: str | None = Field(default=None, max_length=2000)
    verified_finding: str | None = Field(default=None, max_length=2000)
    verified_evidence: str | None = Field(default=None, max_length=2000)

    @field_validator("review_note", "verified_finding", "verified_evidence")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AnalysisStepUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checked: bool
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AnalysisMessageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=2, max_length=2000)

    @field_validator("content")
    @classmethod
    def _strip(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Message cannot be blank")
        return cleaned


class AnalysisMessageItem(BaseModel):
    id: uuid.UUID
    analysis_id: uuid.UUID
    role: str
    content: str
    provider: str | None
    model: str | None
    created_by: uuid.UUID | None
    created_at: datetime


class AnalysisMessageListResponse(BaseModel):
    items: list[AnalysisMessageItem]
    total: int
    limit: int
    offset: int


class AnalysisChatTurnResponse(BaseModel):
    user_message: AnalysisMessageItem
    assistant_message: AnalysisMessageItem
