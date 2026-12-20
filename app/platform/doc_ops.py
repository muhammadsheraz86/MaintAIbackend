"""In-memory PDF/TXT/MD text extraction (pypdf) and deterministic page-aware chunker."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from typing import Literal

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.errors import AppError, ErrorCode

MAX_DOC_BYTES = 10 * 1024 * 1024  # 10 MB hard cap
MAX_PDF_PAGES = 200
MAX_CHUNKS_PER_DOC = 250
DEFAULT_CHUNK_CHARS = 650
DEFAULT_CHUNK_OVERLAP = 100

AllowedDocMime = Literal["application/pdf", "text/plain", "text/markdown"]

_HEADING_MD_RE = re.compile(r"^#{1,4}\s+(.+)$")
_WHITESPACE_RE = re.compile(r"[ \t]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


@dataclass(frozen=True, slots=True)
class ExtractedPage:
    page_number: int
    text: str


@dataclass(frozen=True, slots=True)
class ExtractedDocument:
    mime_type: AllowedDocMime
    file_ext: str
    sha256: str
    byte_size: int
    page_count: int
    pages: list[ExtractedPage]


@dataclass(frozen=True, slots=True)
class TextChunk:
    chunk_index: int
    page_number: int
    section_heading: str | None
    content: str
    token_estimate: int


def detect_document_mime(raw: bytes, filename: str) -> tuple[AllowedDocMime, str]:
    """Detect allowed document MIME from magic bytes / UTF-8 text check."""
    if len(raw) >= 5 and raw[:5] == b"%PDF-":
        return "application/pdf", "pdf"

    # Reject obvious binary payloads (NUL bytes or common image/zip signatures).
    if b"\x00" in raw[:4096]:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Unsupported binary file. Allowed formats: PDF, TXT, Markdown (.md)",
        )
    if raw[:4] in (b"\x89PNG", b"PK\x03\x04", b"RIFF") or raw[:3] == b"\xff\xd8\xff":
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Unsupported file format. Allowed formats: PDF, TXT, Markdown (.md)",
        )

    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Text/Markdown documents must be valid UTF-8 encoded",
        ) from exc

    lower_name = filename.strip().lower()
    if lower_name.endswith((".md", ".markdown")):
        return "text/markdown", "md"
    if lower_name.endswith(".txt"):
        return "text/plain", "txt"
    raise AppError(
        code=ErrorCode.VALIDATION_ERROR,
        message="Unsupported document format. Allowed formats: PDF, TXT, Markdown (.md)",
    )


def _normalize_text(text: str) -> str:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in cleaned.split("\n")]
    return _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(lines)).strip()


def extract_document_bytes(
    raw: bytes,
    *,
    filename: str,
    max_pages: int = MAX_PDF_PAGES,
) -> ExtractedDocument:
    """Extract normalized page text completely in memory (zero local disk writes)."""
    if not raw:
        raise AppError(code=ErrorCode.VALIDATION_ERROR, message="Uploaded document is empty")
    if len(raw) > MAX_DOC_BYTES:
        raise AppError(
            code=ErrorCode.UPLOAD_FAILED,
            message="Document exceeds maximum allowed size of 10 MB",
            status_code=413,
        )

    mime_type, file_ext = detect_document_mime(raw, filename)
    sha256 = hashlib.sha256(raw).hexdigest()

    if mime_type == "application/pdf":
        buf = io.BytesIO(raw)
        try:
            reader = PdfReader(buf, strict=False)
            if reader.is_encrypted:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="Encrypted or password-protected PDFs are not supported",
                )
            page_count = len(reader.pages)
            if page_count == 0:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message="PDF contains no readable pages",
                )
            if page_count > max_pages:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"PDF exceeds maximum allowed page count of {max_pages}",
                )

            pages: list[ExtractedPage] = []
            for idx, page in enumerate(reader.pages, start=1):
                extracted = _normalize_text(page.extract_text() or "")
                if extracted:
                    pages.append(ExtractedPage(page_number=idx, text=extracted))
            if not pages:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message=(
                        "No selectable text found in PDF (scanned image-only PDFs are unsupported)"
                    ),
                )
        except AppError:
            raise
        except (PdfReadError, ValueError, KeyError, OSError, TypeError) as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="Invalid or corrupted PDF document",
            ) from exc
        finally:
            buf.close()

        return ExtractedDocument(
            mime_type=mime_type,
            file_ext=file_ext,
            sha256=sha256,
            byte_size=len(raw),
            page_count=page_count,
            pages=pages,
        )

    decoded = _normalize_text(raw.decode("utf-8"))
    if not decoded:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Document contains no readable text",
        )
    return ExtractedDocument(
        mime_type=mime_type,
        file_ext=file_ext,
        sha256=sha256,
        byte_size=len(raw),
        page_count=1,
        pages=[ExtractedPage(page_number=1, text=decoded)],
    )


def _detect_heading(paragraph: str) -> str | None:
    first_line = paragraph.split("\n", 1)[0].strip()
    if not first_line or len(first_line) > 100:
        return None
    md_match = _HEADING_MD_RE.match(first_line)
    if md_match:
        return md_match.group(1).strip()
    if first_line.isupper() and len(first_line) >= 4 and len(first_line.split()) <= 10:
        return first_line.title()
    return None


def _split_long_text(text: str, max_chars: int, overlap: int) -> list[str]:
    pieces: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(length, start + max_chars)
        if end < length:
            # Prefer splitting on a sentence or word boundary inside the final 25%.
            floor = start + int(max_chars * 0.75)
            split_at = max(text.rfind(". ", floor, end), text.rfind(" ", floor, end))
            if split_at > floor:
                end = split_at + 1
        chunk = text[start:end].strip()
        if chunk:
            pieces.append(chunk)
        if end >= length:
            break
        start = max(start + 1, end - overlap)
    return pieces


def chunk_document(
    doc: ExtractedDocument,
    *,
    target_chars: int = DEFAULT_CHUNK_CHARS,
    overlap_chars: int = DEFAULT_CHUNK_OVERLAP,
    max_chunks: int = MAX_CHUNKS_PER_DOC,
) -> list[TextChunk]:
    """Deterministic page-aware paragraph chunker preserving headings & page numbers."""
    chunks: list[TextChunk] = []
    current_heading: str | None = None

    for page in doc.pages:
        paragraphs = [p.strip() for p in page.text.split("\n\n") if p.strip()]
        buffer = ""

        def _flush(buf_text: str, page_no: int, heading: str | None) -> None:
            cleaned = buf_text.strip()
            if not cleaned:
                return
            token_est = max(1, (len(cleaned) + 3) // 4)
            chunks.append(
                TextChunk(
                    chunk_index=len(chunks),
                    page_number=page_no,
                    section_heading=heading,
                    content=cleaned,
                    token_estimate=token_est,
                )
            )

        for para in paragraphs:
            maybe_heading = _detect_heading(para)
            if maybe_heading is not None and "\n" not in para:
                if buffer:
                    _flush(buffer, page.page_number, current_heading)
                    buffer = ""
                current_heading = maybe_heading
                continue
            if maybe_heading is not None:
                current_heading = maybe_heading

            if len(para) > target_chars:
                if buffer:
                    _flush(buffer, page.page_number, current_heading)
                    buffer = ""
                for sub in _split_long_text(para, target_chars, overlap_chars):
                    _flush(sub, page.page_number, current_heading)
                continue

            if not buffer:
                buffer = para
            elif len(buffer) + 2 + len(para) <= target_chars:
                buffer = f"{buffer}\n\n{para}"
            else:
                _flush(buffer, page.page_number, current_heading)
                tail = buffer[-overlap_chars:].strip() if overlap_chars > 0 else ""
                buffer = (
                    f"{tail}\n\n{para}" if tail and len(tail) + len(para) < target_chars else para
                )

        if buffer:
            _flush(buffer, page.page_number, current_heading)

    if len(chunks) > max_chunks:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=(
                f"Document produces {len(chunks)} chunks, exceeding maximum limit of "
                f"{max_chunks} chunks per document"
            ),
        )
    if not chunks:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Document produced zero indexable text chunks",
        )
    return chunks
