"""Service logic for Technical Knowledge Base ingestion, archiving, and hybrid search."""

from __future__ import annotations

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.idempotency import check_idempotency, hash_request_payload, save_idempotency
from app.core.tenancy import TenantContext
from app.models.domain import EquipmentCategory, KnowledgeDocument, KnowledgeDocumentStatus
from app.modules.equipment.repository import get_equipment_by_id, require_active_equipment
from app.modules.knowledge import policies, repository
from app.modules.knowledge.schemas import (
    KnowledgeDocumentListResponse,
    KnowledgeDocumentResponse,
    KnowledgeSearchHit,
    KnowledgeSearchResponse,
)
from app.modules.members.repository import append_activity_log
from app.platform.doc_ops import chunk_document, extract_document_bytes
from app.platform.embeddings import EmbeddingProvider
from app.platform.storage import StorageService


def _doc_to_response(doc: KnowledgeDocument, storage: StorageService) -> KnowledgeDocumentResponse:
    ext = doc.filename.rsplit(".", 1)[-1].lower() if "." in doc.filename else "pdf"
    download_url = storage.get_signed_url(
        doc.public_id,
        resource_type="raw",
        file_ext=ext,
        attachment=True,
    )
    return KnowledgeDocumentResponse(
        id=doc.id,
        organization_id=doc.organization_id,
        title=doc.title,
        equipment_id=doc.equipment_id,
        equipment_category=EquipmentCategory(doc.equipment_category)
        if doc.equipment_category
        else None,
        filename=doc.filename,
        mime_type=doc.mime_type,
        sha256=doc.sha256,
        byte_size=doc.byte_size,
        page_count=doc.page_count,
        chunk_count=doc.chunk_count,
        status=KnowledgeDocumentStatus(doc.status),
        error_message=doc.error_message,
        download_url=download_url,
        archived_at=doc.archived_at,
        uploaded_by=doc.uploaded_by,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


async def list_documents(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
    settings: Settings,
    include_archived: bool,
    equipment_id: uuid.UUID | None,
    equipment_category: EquipmentCategory | None,
    q: str | None,
    limit: int,
    offset: int,
) -> KnowledgeDocumentListResponse:
    rows, total = await repository.list_documents(
        session,
        organization_id=tenant.organization_id,
        include_archived=include_archived,
        equipment_id=equipment_id,
        equipment_category=equipment_category,
        q=q,
        limit=limit,
        offset=offset,
    )
    active_count = await repository.count_active_documents(
        session, organization_id=tenant.organization_id
    )
    return KnowledgeDocumentListResponse(
        items=[_doc_to_response(d, storage) for d in rows],
        total=total,
        active_count=active_count,
        max_docs_per_org=settings.rag_max_docs_per_org,
        limit=limit,
        offset=offset,
    )


async def get_document(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    storage: StorageService,
    document_id: uuid.UUID,
) -> KnowledgeDocumentResponse:
    doc = await repository.get_document_by_id(
        session, organization_id=tenant.organization_id, document_id=document_id
    )
    if doc is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Knowledge document not found")
    return _doc_to_response(doc, storage)


async def upload_and_ingest_document(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    raw_bytes: bytes,
    filename: str,
    title: str,
    equipment_id: uuid.UUID | None,
    equipment_category: EquipmentCategory | None,
    storage: StorageService,
    embedder: EmbeddingProvider,
    cpu_executor: ThreadPoolExecutor,
    settings: Settings,
    clock: Clock,
    idempotency_key: str | None,
) -> tuple[KnowledgeDocumentResponse, bool]:
    """Validate, extract, chunk, upload raw asset, embed, and persist atomically."""
    policies.require_manage_knowledge(tenant.role)

    cleaned_title = title.strip()
    if len(cleaned_title) < 2:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Document title must be at least 2 non-whitespace characters",
        )

    loop = asyncio.get_running_loop()
    extracted = await loop.run_in_executor(
        cpu_executor,
        lambda: extract_document_bytes(raw_bytes, filename=filename),
    )

    route_key = "POST /api/v1/knowledge/documents"
    req_hash = hash_request_payload(
        {
            "title": cleaned_title,
            "filename": filename,
            "sha256": extracted.sha256,
            "equipment_id": str(equipment_id) if equipment_id else None,
            "equipment_category": equipment_category.value if equipment_category else None,
        }
    )
    replay = await check_idempotency(
        session,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
        route=route_key,
        key=idempotency_key,
        request_hash=req_hash,
        clock=clock,
    )
    if replay is not None:
        return KnowledgeDocumentResponse.model_validate(replay.response_body), True

    # Validate active asset scope if provided (404 cross-tenant, 422 archived).
    resolved_category = equipment_category
    if equipment_id is not None:
        asset = await require_active_equipment(
            session, organization_id=tenant.organization_id, equipment_id=equipment_id
        )
        asset_category = EquipmentCategory(asset.category)
        if resolved_category is None:
            resolved_category = asset_category
        elif resolved_category != asset_category:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message=(
                    f"equipment_category '{resolved_category.value}' does not match "
                    f"equipment category '{asset_category.value}'"
                ),
            )

    dup = await repository.find_active_by_sha(
        session, organization_id=tenant.organization_id, sha256=extracted.sha256
    )
    if dup is not None:
        raise AppError(
            code=ErrorCode.DUPLICATE_ID,
            message="An identical active document already exists in this workspace",
        )

    active_count = await repository.count_active_documents(
        session, organization_id=tenant.organization_id
    )
    policies.require_doc_quota(
        active_count=active_count,
        max_docs_per_org=settings.rag_max_docs_per_org,
    )

    chunks = chunk_document(
        extracted,
        max_chunks=settings.rag_max_chunks_per_doc,
    )

    doc_id = uuid.uuid4()
    stored = await storage.upload_bytes(
        organization_id=tenant.organization_id,
        folder="manuals",
        object_id=str(doc_id),
        data=raw_bytes,
        file_ext=extracted.file_ext,
        resource_type="raw",
    )

    try:
        texts_to_embed = [
            f"{ch.section_heading}\n{ch.content}" if ch.section_heading else ch.content
            for ch in chunks
        ]
        embeddings = await embedder.embed_texts(
            texts_to_embed,
            task_type="RETRIEVAL_DOCUMENT",
        )
    except Exception:
        # Avoid orphaned raw file if embedding provider fails before DB commit.
        await storage.delete_asset(stored.public_id, resource_type="raw")
        raise

    now = clock.now_utc()
    doc = KnowledgeDocument(
        id=doc_id,
        organization_id=tenant.organization_id,
        title=cleaned_title,
        equipment_id=equipment_id,
        equipment_category=resolved_category.value if resolved_category else None,
        public_id=stored.public_id,
        filename=filename.strip()[:200] or f"manual.{extracted.file_ext}",
        mime_type=extracted.mime_type,
        sha256=extracted.sha256,
        byte_size=extracted.byte_size,
        page_count=extracted.page_count,
        chunk_count=len(chunks),
        status=KnowledgeDocumentStatus.READY.value,
        error_message=None,
        uploaded_by=tenant.user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(doc)
    try:
        await session.flush()
        await repository.insert_chunks(
            session,
            organization_id=tenant.organization_id,
            document_id=doc.id,
            chunks=chunks,
            embeddings=embeddings,
        )
        await append_activity_log(
            session,
            organization_id=tenant.organization_id,
            actor_id=tenant.user.id,
            entity_type="knowledge_document",
            entity_id=doc.id,
            action="knowledge_document_uploaded",
            previous_state=None,
            new_state=KnowledgeDocumentStatus.READY.value,
            metadata={
                "title": doc.title,
                "page_count": doc.page_count,
                "chunk_count": doc.chunk_count,
                "embedding_model": embedder.model_name,
            },
            occurred_at=now,
        )
        response = _doc_to_response(doc, storage)
        await save_idempotency(
            session,
            organization_id=tenant.organization_id,
            user_id=tenant.user.id,
            route=route_key,
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=response.model_dump(mode="json"),
            clock=clock,
            ttl_hours=settings.idempotency_ttl_hours,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        await storage.delete_asset(stored.public_id, resource_type="raw")
        raise AppError(
            code=ErrorCode.DUPLICATE_ID,
            message="An identical active document already exists in this workspace",
        ) from exc
    except Exception:
        await session.rollback()
        await storage.delete_asset(stored.public_id, resource_type="raw")
        raise

    return response, False


async def archive_document(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    document_id: uuid.UUID,
    storage: StorageService,
    clock: Clock,
) -> KnowledgeDocumentResponse:
    policies.require_manage_knowledge(tenant.role)
    doc = await repository.get_document_by_id(
        session,
        organization_id=tenant.organization_id,
        document_id=document_id,
        for_update=True,
    )
    if doc is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Knowledge document not found")
    if doc.archived_at is not None:
        raise AppError(code=ErrorCode.CONFLICT, message="Document is already archived")

    now = clock.now_utc()
    doc.archived_at = now
    doc.updated_at = now
    await session.flush()
    await append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="knowledge_document",
        entity_id=doc.id,
        action="knowledge_document_archived",
        previous_state="active",
        new_state="archived",
        metadata={"title": doc.title},
        occurred_at=now,
    )
    await session.refresh(doc)
    response = _doc_to_response(doc, storage)
    await session.commit()
    return response


async def search_knowledge(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    query: str,
    equipment_id: uuid.UUID | None,
    equipment_category: EquipmentCategory | None,
    embedder: EmbeddingProvider,
    top_n: int = 5,
) -> KnowledgeSearchResponse:
    cleaned = query.strip()
    if len(cleaned) < 2:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Search query must be at least 2 characters",
        )

    resolved_cat = equipment_category.value if equipment_category else None
    if equipment_id is not None:
        asset = await get_equipment_by_id(
            session, organization_id=tenant.organization_id, equipment_id=equipment_id
        )
        if asset is None:
            raise AppError(code=ErrorCode.NOT_FOUND, message="Equipment not found")
        if resolved_cat is None:
            resolved_cat = asset.category

    vectors = await embedder.embed_texts([cleaned], task_type="RETRIEVAL_QUERY")
    fused = await repository.hybrid_search_chunks(
        session,
        organization_id=tenant.organization_id,
        query_text=cleaned,
        query_embedding=vectors[0],
        equipment_id=equipment_id,
        equipment_category=resolved_cat,
        top_n=top_n,
    )
    return KnowledgeSearchResponse(
        query=cleaned,
        hits=[
            KnowledgeSearchHit(
                chunk_id=h.chunk_id,
                document_id=h.document_id,
                document_title=h.document_title,
                citation_id=h.citation_id,
                equipment_id=h.equipment_id,
                equipment_category=EquipmentCategory(h.equipment_category)
                if h.equipment_category
                else None,
                page_number=h.page_number,
                section_heading=h.section_heading,
                content=h.content,
                rrf_score=h.rrf_score,
            )
            for h in fused
        ],
    )
