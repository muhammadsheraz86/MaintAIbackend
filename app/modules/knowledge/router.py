"""Technical Knowledge Base & Hybrid RAG routes (/api/v1/knowledge)."""

from __future__ import annotations

import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.idempotency import normalize_idempotency_key
from app.core.rate_limit import RateLimiter, enforce_rate_limit
from app.core.tenancy import (
    TenantContext,
    get_app_settings,
    get_clock,
    get_db_session,
    get_rate_limiter,
    get_storage_service,
    get_tenant_context,
)
from app.models.domain import EquipmentCategory
from app.modules.knowledge import service
from app.modules.knowledge.schemas import (
    KnowledgeDocumentListResponse,
    KnowledgeDocumentResponse,
    KnowledgeSearchResponse,
)
from app.platform.doc_ops import MAX_DOC_BYTES
from app.platform.embeddings import EmbeddingProvider
from app.platform.image_ops import read_upload_bounded
from app.platform.storage import StorageService

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def get_embedding_provider(request: Request) -> EmbeddingProvider:
    provider: EmbeddingProvider = request.app.state.embedding_provider
    return provider


@router.get(
    "/documents",
    response_model=KnowledgeDocumentListResponse,
    operation_id="knowledge_documents_list",
    summary="List organization technical manuals and SOPs",
)
async def knowledge_documents_list_endpoint(
    include_archived: bool = Query(default=False),
    equipment_id: uuid.UUID | None = Query(default=None),
    equipment_category: EquipmentCategory | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    settings: Settings = Depends(get_app_settings),
) -> KnowledgeDocumentListResponse:
    return await service.list_documents(
        session,
        tenant=tenant,
        storage=storage,
        settings=settings,
        include_archived=include_archived,
        equipment_id=equipment_id,
        equipment_category=equipment_category,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/documents",
    response_model=KnowledgeDocumentResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="knowledge_documents_upload",
    summary="Upload and ingest a PDF/TXT/MD manual into tenant RAG index (MANAGER/ADMIN only)",
)
async def knowledge_documents_upload_endpoint(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    title: str = Form(..., min_length=2, max_length=160),
    equipment_id: uuid.UUID | None = Form(default=None),
    equipment_category: EquipmentCategory | None = Form(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    embedder: EmbeddingProvider = Depends(get_embedding_provider),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> KnowledgeDocumentResponse:
    await enforce_rate_limit(
        limiter,
        key=f"rag_upload:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    raw = await read_upload_bounded(file, max_bytes=MAX_DOC_BYTES)
    result, replayed = await service.upload_and_ingest_document(
        session,
        tenant=tenant,
        raw_bytes=raw,
        filename=file.filename or "manual.pdf",
        title=title,
        equipment_id=equipment_id,
        equipment_category=equipment_category,
        storage=storage,
        embedder=embedder,
        cpu_executor=request.app.state.cpu_executor,
        settings=settings,
        clock=clock,
        idempotency_key=normalize_idempotency_key(idempotency_key),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return result


@router.get(
    "/documents/{document_id}",
    response_model=KnowledgeDocumentResponse,
    operation_id="knowledge_documents_get",
    summary="Get technical document metadata and signed download URL (404 across tenants)",
)
async def knowledge_documents_get_endpoint(
    document_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
) -> KnowledgeDocumentResponse:
    return await service.get_document(
        session,
        tenant=tenant,
        storage=storage,
        document_id=document_id,
    )


@router.post(
    "/documents/{document_id}/archive",
    response_model=KnowledgeDocumentResponse,
    operation_id="knowledge_documents_archive",
    summary="Archive a technical document (MANAGER/ADMIN only)",
)
async def knowledge_documents_archive_endpoint(
    document_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> KnowledgeDocumentResponse:
    await enforce_rate_limit(
        limiter,
        key=f"rag_archive:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.archive_document(
        session,
        tenant=tenant,
        document_id=document_id,
        storage=storage,
        clock=clock,
    )


@router.get(
    "/search",
    response_model=KnowledgeSearchResponse,
    operation_id="knowledge_search",
    summary="Hybrid RAG search preview (pgvector cosine + Postgres FTS + RRF)",
)
async def knowledge_search_endpoint(
    q: str = Query(..., min_length=2, max_length=300),
    equipment_id: uuid.UUID | None = Query(default=None),
    equipment_category: EquipmentCategory | None = Query(default=None),
    top_n: int = Query(default=5, ge=1, le=10),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    embedder: EmbeddingProvider = Depends(get_embedding_provider),
) -> KnowledgeSearchResponse:
    return await service.search_knowledge(
        session,
        tenant=tenant,
        query=q,
        equipment_id=equipment_id,
        equipment_category=equipment_category,
        embedder=embedder,
        top_n=top_n,
    )
