"""Pure Reciprocal Rank Fusion (RRF) & citation ID helpers for Hybrid RAG."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

RRF_K = 60
EXACT_EQUIPMENT_BOOST = 0.005


@dataclass(frozen=True, slots=True)
class RankedChunkCandidate:
    """Candidate chunk returned from vector or full-text search."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    equipment_id: uuid.UUID | None
    equipment_category: str | None
    page_number: int | None
    section_heading: str | None
    content: str
    score: float = 0.0


@dataclass(frozen=True, slots=True)
class FusedChunkResult:
    """Final ranked RAG chunk with deterministic citation handle."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    citation_id: str
    equipment_id: uuid.UUID | None
    equipment_category: str | None
    page_number: int | None
    section_heading: str | None
    content: str
    rrf_score: float


def format_citation_id(document_id: uuid.UUID, page_number: int | None) -> str:
    """Canonical short citation handle: DOC:<8-hex>:p<page>."""
    short_id = str(document_id).replace("-", "")[:8]
    page = page_number if page_number and page_number > 0 else 1
    return f"DOC:{short_id}:p{page}"


def reciprocal_rank_fusion(
    *,
    vector_hits: list[RankedChunkCandidate],
    fts_hits: list[RankedChunkCandidate],
    target_equipment_id: uuid.UUID | None = None,
    k: int = RRF_K,
    top_n: int = 5,
) -> list[FusedChunkResult]:
    """Combine vector cosine hits and Postgres FTS hits using RRF + exact-asset boost."""
    scores: dict[uuid.UUID, float] = {}
    chunks: dict[uuid.UUID, RankedChunkCandidate] = {}

    for rank, item in enumerate(vector_hits, start=1):
        scores[item.chunk_id] = scores.get(item.chunk_id, 0.0) + (1.0 / (k + rank))
        chunks[item.chunk_id] = item

    for rank, item in enumerate(fts_hits, start=1):
        scores[item.chunk_id] = scores.get(item.chunk_id, 0.0) + (1.0 / (k + rank))
        chunks[item.chunk_id] = item

    if target_equipment_id is not None:
        for cid, candidate in chunks.items():
            if candidate.equipment_id == target_equipment_id:
                scores[cid] += EXACT_EQUIPMENT_BOOST

    ordered = sorted(
        chunks.values(),
        key=lambda c: (-scores[c.chunk_id], c.document_title, c.page_number or 0, str(c.chunk_id)),
    )[:top_n]

    return [
        FusedChunkResult(
            chunk_id=c.chunk_id,
            document_id=c.document_id,
            document_title=c.document_title,
            citation_id=format_citation_id(c.document_id, c.page_number),
            equipment_id=c.equipment_id,
            equipment_category=c.equipment_category,
            page_number=c.page_number,
            section_heading=c.section_heading,
            content=c.content,
            rrf_score=round(scores[c.chunk_id], 6),
        )
        for c in ordered
    ]
