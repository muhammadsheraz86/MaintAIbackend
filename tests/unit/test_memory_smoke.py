"""Memory & concurrency smoke test verifying peak allocation stays well below Render 512 MB RAM."""

from __future__ import annotations

import asyncio
import io
import tracemalloc

import numpy as np
from PIL import Image

from app.platform.doc_ops import chunk_document, extract_document_bytes
from app.platform.image_ops import harden_image_bytes
from app.platform.image_quality import assess_image_quality, crop_normalized_region
from tests.fakes import FakeEmbeddingProvider

_MAX_ALLOWED_PEAK_MB = 120.0


def _make_large_png(width: int = 2000, height: int = 1500) -> bytes:
    arr = np.random.default_rng(42).integers(0, 255, size=(height, width, 3), dtype=np.uint8)
    img = Image.fromarray(arr)
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()
        buf.close()


async def test_concurrent_image_doc_and_embedding_memory_budget() -> None:
    raw_img = _make_large_png(2000, 1500)
    raw_doc = (
        "# Maintenance Procedure\n\n"
        + ("Inspect seal gland, verify LOTO isolation, and record bearing temperatures. " * 25)
    ).encode("utf-8")
    embedder = FakeEmbeddingProvider()

    tracemalloc.start()
    try:

        async def _worker() -> None:
            hardened = harden_image_bytes(raw_img, max_edge_px=1568)
            _ = assess_image_quality(hardened.data)
            _ = crop_normalized_region(hardened.data, (0.2, 0.2, 0.6, 0.6))
            extracted = extract_document_bytes(raw_doc, filename="sop.md")
            chunks = chunk_document(extracted)
            _ = await embedder.embed_texts([c.content for c in chunks])

        # Simulate 2 concurrent jobs (matches Render Free Semaphore(2) ceiling).
        await asyncio.gather(_worker(), _worker())
        _current, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    peak_mb = peak_bytes / (1024 * 1024)
    assert peak_mb < _MAX_ALLOWED_PEAK_MB, (
        f"Peak traced allocation {peak_mb:.1f} MB exceeded {_MAX_ALLOWED_PEAK_MB} MB budget"
    )
