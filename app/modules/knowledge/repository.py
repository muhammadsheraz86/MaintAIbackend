"""SQLAlchemy repository for RAG documents and tenant-isolated hybrid vector+FTS search."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import escape_like
from app.models.domain import (
    EquipmentCategory,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentStatus,
)
from app.modules.knowledge.rrf import (
    FusedChunkResult,
    RankedChunkCandidate,
    reciprocal_rank_fusion,
)
from app.platform.doc_ops import TextChunk


async def count_active_documents(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> int:
    stmt = select(func.count(KnowledgeDocument.id)).where(
        KnowledgeDocument.organization_id == organization_id,
        KnowledgeDocument.archived_at.is_(None),
    )
    return int((await session.execute(stmt)).scalar_one())


async def find_active_by_sha(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    sha256: str,
) -> KnowledgeDocument | None:
    stmt = select(KnowledgeDocument).where(
        KnowledgeDocument.organization_id == organization_id,
        KnowledgeDocument.sha256 == sha256,
        KnowledgeDocument.archived_at.is_(None),
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_documents(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    include_archived: bool,
    equipment_id: uuid.UUID | None,
    equipment_category: EquipmentCategory | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[KnowledgeDocument], int]:
    filters: list[Any] = [KnowledgeDocument.organization_id == organization_id]
    if not include_archived:
        filters.append(KnowledgeDocument.archived_at.is_(None))
    if equipment_id is not None:
        filters.append(KnowledgeDocument.equipment_id == equipment_id)
    if equipment_category is not None:
        filters.append(KnowledgeDocument.equipment_category == equipment_category.value)
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        filters.append(
            or_(
                KnowledgeDocument.title.ilike(pattern, escape="\\"),
                KnowledgeDocument.filename.ilike(pattern, escape="\\"),
            )
        )

    total = int(
        (
            await session.execute(select(func.count(KnowledgeDocument.id)).where(*filters))
        ).scalar_one()
    )
    stmt = (
        select(KnowledgeDocument)
        .where(*filters)
        .order_by(KnowledgeDocument.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return rows, total


async def get_document_by_id(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    document_id: uuid.UUID,
    for_update: bool = False,
) -> KnowledgeDocument | None:
    stmt = select(KnowledgeDocument).where(
        KnowledgeDocument.organization_id == organization_id,
        KnowledgeDocument.id == document_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def insert_chunks(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    document_id: uuid.UUID,
    chunks: list[TextChunk],
    embeddings: list[list[float]],
) -> None:
    rows = [
        KnowledgeChunk(
            organization_id=organization_id,
            document_id=document_id,
            chunk_index=ch.chunk_index,
            page_number=ch.page_number,
            section_heading=ch.section_heading,
            content=ch.content,
            token_estimate=ch.token_estimate,
            embedding=emb,
        )
        for ch, emb in zip(chunks, embeddings, strict=True)
    ]
    session.add_all(rows)
    await session.flush()


async def _configure_hnsw_for_rls(session: AsyncSession) -> None:
    """Tune pgvector HNSW for multi-tenant RLS (ADR-003)."""
    await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
    supports_iterative = (
        await session.execute(text("SELECT 1 FROM pg_settings WHERE name = 'hnsw.iterative_scan'"))
    ).scalar_one_or_none()
    if supports_iterative is not None:
        await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))


def _scope_filter(
    *,
    equipment_id: uuid.UUID | None,
    equipment_category: str | None,
) -> Any:
    """Scope to matching asset, matching category, or org-wide manuals (both NULL)."""
    clauses: list[ColumnElement[bool]] = [
        (KnowledgeDocument.equipment_id.is_(None))
        & (KnowledgeDocument.equipment_category.is_(None))
    ]
    if equipment_id is not None:
        clauses.append(KnowledgeDocument.equipment_id == equipment_id)
    if equipment_category is not None:
        clauses.append(KnowledgeDocument.equipment_category == equipment_category)
    return or_(*clauses)


async def hybrid_search_chunks(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    query_text: str,
    query_embedding: list[float],
    equipment_id: uuid.UUID | None = None,
    equipment_category: str | None = None,
    candidate_k: int = 15,
    top_n: int = 5,
) -> list[FusedChunkResult]:
    """Run tenant-isolated pgvector cosine + Postgres FTS top-K fused with RRF."""
    await _configure_hnsw_for_rls(session)

    base_filters = [
        KnowledgeChunk.organization_id == organization_id,
        KnowledgeDocument.organization_id == organization_id,
        KnowledgeDocument.archived_at.is_(None),
        KnowledgeDocument.status == KnowledgeDocumentStatus.READY.value,
        _scope_filter(equipment_id=equipment_id, equipment_category=equipment_category),
    ]

    # 1. Vector cosine similarity top-K (explicit <=> operator for HNSW index)
    distance = KnowledgeChunk.embedding.cosine_distance(query_embedding)
    vec_stmt = (
        select(
            KnowledgeChunk.id,
            KnowledgeChunk.document_id,
            KnowledgeDocument.title,
            KnowledgeDocument.equipment_id,
            KnowledgeDocument.equipment_category,
            KnowledgeChunk.page_number,
            KnowledgeChunk.section_heading,
            KnowledgeChunk.content,
            distance.label("dist"),
        )
        .join(
            KnowledgeDocument,
            (KnowledgeDocument.id == KnowledgeChunk.document_id)
            & (KnowledgeDocument.organization_id == KnowledgeChunk.organization_id),
        )
        .where(*base_filters)
        .order_by(distance.asc())
        .limit(candidate_k)
    )
    vec_rows = (await session.execute(vec_stmt)).all()
    vector_hits = [
        RankedChunkCandidate(
            chunk_id=r[0],
            document_id=r[1],
            document_title=str(r[2]),
            equipment_id=r[3],
            equipment_category=str(r[4]) if r[4] is not None else None,
            page_number=int(r[5]) if r[5] is not None else None,
            section_heading=str(r[6]) if r[6] is not None else None,
            content=str(r[7]),
            score=float(1.0 - float(r[8])),
        )
        for r in vec_rows
    ]

    # 2. Full-text search top-K via websearch_to_tsquery + ts_rank_cd
    fts_hits: list[RankedChunkCandidate] = []
    cleaned_q = query_text.strip()
    if cleaned_q:
        ts_query = func.websearch_to_tsquery("english", cleaned_q)
        rank_expr = func.ts_rank_cd(KnowledgeChunk.search_tsv, ts_query)
        fts_stmt = (
            select(
                KnowledgeChunk.id,
                KnowledgeChunk.document_id,
                KnowledgeDocument.title,
                KnowledgeDocument.equipment_id,
                KnowledgeDocument.equipment_category,
                KnowledgeChunk.page_number,
                KnowledgeChunk.section_heading,
                KnowledgeChunk.content,
                rank_expr.label("fts_rank"),
            )
            .join(
                KnowledgeDocument,
                (KnowledgeDocument.id == KnowledgeChunk.document_id)
                & (KnowledgeDocument.organization_id == KnowledgeChunk.organization_id),
            )
            .where(*base_filters, KnowledgeChunk.search_tsv.op("@@")(ts_query))
            .order_by(rank_expr.desc())
            .limit(candidate_k)
        )
        fts_rows = (await session.execute(fts_stmt)).all()
        fts_hits = [
            RankedChunkCandidate(
                chunk_id=r[0],
                document_id=r[1],
                document_title=str(r[2]),
                equipment_id=r[3],
                equipment_category=str(r[4]) if r[4] is not None else None,
                page_number=int(r[5]) if r[5] is not None else None,
                section_heading=str(r[6]) if r[6] is not None else None,
                content=str(r[7]),
                score=float(r[8]),
            )
            for r in fts_rows
        ]

    return reciprocal_rank_fusion(
        vector_hits=vector_hits,
        fts_hits=fts_hits,
        target_equipment_id=equipment_id,
        top_n=top_n,
    )
