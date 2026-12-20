"""Unit tests for in-memory PDF/TXT/MD extraction, chunker, RRF fusion, and fake embeddings."""

from __future__ import annotations

import io
import math
import uuid

import pytest
from pypdf import PdfWriter

from app.core.errors import AppError, ErrorCode
from app.modules.knowledge.rrf import (
    RankedChunkCandidate,
    format_citation_id,
    reciprocal_rank_fusion,
)
from app.platform.doc_ops import chunk_document, extract_document_bytes
from tests.fakes import FakeEmbeddingProvider


def _build_pdf_bytes(*, encrypted: bool = False) -> bytes:
    """Create a minimal valid blank or encrypted PDF in memory."""
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if encrypted:
        writer.encrypt("secret123")
    buf = io.BytesIO()
    try:
        writer.write(buf)
        return buf.getvalue()
    finally:
        buf.close()


def test_extract_markdown_and_chunk_preserves_headings() -> None:
    md_text = (
        "# Seal Inspection Procedure\n\n"
        + ("Check mechanical seal face wear and isolate suction valve before work. " * 12)
        + "\n\n## Torque Notes\n\n"
        + ("Verify flange bolts evenly in a star pattern per site procedure. " * 8)
    )
    extracted = extract_document_bytes(md_text.encode("utf-8"), filename="pump_sop.md")
    assert extracted.mime_type == "text/markdown"
    assert extracted.page_count == 1
    assert len(extracted.sha256) == 64

    chunks = chunk_document(extracted, target_chars=300, overlap_chars=50)
    assert len(chunks) >= 2
    assert chunks[0].section_heading == "Seal Inspection Procedure"
    assert chunks[0].page_number == 1
    assert any(c.section_heading == "Torque Notes" for c in chunks)
    assert all(c.token_estimate > 0 for c in chunks)


def test_extract_rejects_corrupt_encrypted_binary_and_textless_pdf() -> None:
    with pytest.raises(AppError) as exc_corrupt:
        extract_document_bytes(b"%PDF-1.7 corrupted bytes", filename="bad.pdf")
    assert exc_corrupt.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppError) as exc_enc:
        extract_document_bytes(_build_pdf_bytes(encrypted=True), filename="enc.pdf")
    assert exc_enc.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppError) as exc_blank:
        extract_document_bytes(_build_pdf_bytes(encrypted=False), filename="scan.pdf")
    assert exc_blank.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppError) as exc_bin:
        extract_document_bytes(b"\x89PNG\r\n\x1a\nbinary", filename="img.txt")
    assert exc_bin.value.code == ErrorCode.VALIDATION_ERROR


def test_chunk_document_enforces_max_chunks_cap() -> None:
    long_txt = ("Bearing vibration monitoring paragraph with lubrication details.\n\n") * 60
    doc = extract_document_bytes(long_txt.encode("utf-8"), filename="huge.txt")
    with pytest.raises(AppError) as exc:
        chunk_document(doc, target_chars=120, overlap_chars=20, max_chunks=5)
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


def test_rrf_fusion_ranks_overlap_and_boosts_exact_equipment() -> None:
    eq_id = uuid.uuid4()
    doc1 = uuid.uuid4()
    doc2 = uuid.uuid4()
    c1 = uuid.uuid4()
    c2 = uuid.uuid4()
    c3 = uuid.uuid4()

    cand_generic = RankedChunkCandidate(
        chunk_id=c1,
        document_id=doc1,
        document_title="Org SOP",
        equipment_id=None,
        equipment_category=None,
        page_number=2,
        section_heading="General",
        content="General pump note",
    )
    cand_exact = RankedChunkCandidate(
        chunk_id=c2,
        document_id=doc2,
        document_title="P-101 Manual",
        equipment_id=eq_id,
        equipment_category="Centrifugal Pump",
        page_number=4,
        section_heading="Bearing Housing",
        content="P-101 specific vibration note",
    )
    cand_vec_only = RankedChunkCandidate(
        chunk_id=c3,
        document_id=doc1,
        document_title="Org SOP",
        equipment_id=None,
        equipment_category=None,
        page_number=1,
        section_heading=None,
        content="Other note",
    )

    fused = reciprocal_rank_fusion(
        vector_hits=[cand_generic, cand_exact, cand_vec_only],
        fts_hits=[cand_exact, cand_generic],
        target_equipment_id=eq_id,
        top_n=3,
    )
    assert fused[0].chunk_id == c2
    assert fused[0].citation_id == format_citation_id(doc2, 4)
    assert fused[0].citation_id.startswith("DOC:") and fused[0].citation_id.endswith(":p4")
    assert fused[1].chunk_id == c1
    assert fused[2].chunk_id == c3


async def test_fake_embedding_provider_is_768d_unit_normalized_and_deterministic() -> None:
    embedder = FakeEmbeddingProvider()
    vecs = await embedder.embed_texts(["pump bearing vibration", "pump bearing vibration"])
    assert len(vecs) == 2
    assert len(vecs[0]) == 768
    assert vecs[0] == vecs[1]
    norm = math.sqrt(sum(v * v for v in vecs[0]))
    assert abs(norm - 1.0) < 1e-6
