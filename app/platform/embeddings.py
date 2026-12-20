"""EmbeddingProvider protocol and Google Gemini 768-d batched embedding adapter."""

from __future__ import annotations

import asyncio
import math
from typing import Literal, Protocol, cast

from google import genai
from google.genai import types

from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger

logger = get_logger(__name__)

EMBEDDING_DIMENSIONS = 768
EMBEDDING_BATCH_SIZE = 20
EmbeddingTaskType = Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"]


def l2_normalize(vector: list[float]) -> list[float]:
    """L2-normalize embedding vector (recommended for MRL-truncated 768-d Gemini vectors)."""
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0.0:
        return vector
    return [v / norm for v in vector]


class EmbeddingProvider(Protocol):
    """Protocol for batched text embedding generation."""

    @property
    def model_name(self) -> str: ...

    async def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: EmbeddingTaskType = "RETRIEVAL_DOCUMENT",
    ) -> list[list[float]]: ...


class GeminiEmbeddingProvider:
    """Google Gemini embedding provider using official google-genai SDK (768-d MRL)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-embedding-001",
        dimensions: int = EMBEDDING_DIMENSIONS,
        batch_size: int = EMBEDDING_BATCH_SIZE,
    ) -> None:
        self._api_key = api_key.strip()
        self._model = model.strip() or "gemini-embedding-001"
        self._dimensions = dimensions
        self._batch_size = batch_size
        self._client: genai.Client | None = (
            genai.Client(api_key=self._api_key) if self._api_key else None
        )

    @property
    def model_name(self) -> str:
        return self._model

    def _require_client(self) -> genai.Client:
        if self._client is None:
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Embedding service is not configured on this server",
            )
        return self._client

    async def _embed_batch_with_retry(
        self,
        client: genai.Client,
        batch: list[str],
        task_type: EmbeddingTaskType,
    ) -> list[list[float]]:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = await asyncio.wait_for(
                    client.aio.models.embed_content(
                        model=self._model,
                        contents=cast(types.ContentListUnion, batch),
                        config=types.EmbedContentConfig(
                            task_type=task_type,
                            output_dimensionality=self._dimensions,
                        ),
                    ),
                    timeout=30.0,
                )
                embeddings = response.embeddings or []
                if len(embeddings) != len(batch):
                    raise AppError(
                        code=ErrorCode.AI_UNAVAILABLE,
                        message="Embedding provider returned unexpected vector count",
                    )
                vectors: list[list[float]] = []
                for emb in embeddings:
                    values = [float(x) for x in (emb.values or [])]
                    if len(values) != self._dimensions:
                        raise AppError(
                            code=ErrorCode.AI_UNAVAILABLE,
                            message="Embedding vector dimension mismatch",
                        )
                    vectors.append(l2_normalize(values))
                return vectors
            except AppError:
                raise
            except Exception as exc:
                last_exc = exc
                err_text = str(exc).lower()
                is_transient = isinstance(exc, TimeoutError) or any(
                    tok in err_text
                    for tok in (
                        "429",
                        "500",
                        "502",
                        "503",
                        "504",
                        "quota",
                        "resource_exhausted",
                        "timeout",
                        "timed out",
                    )
                )
                if is_transient and attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                break

        logger.warning(
            "gemini_embedding_failed",
            model=self._model,
            error=type(last_exc).__name__ if last_exc else "unknown",
        )
        raise AppError(
            code=ErrorCode.AI_UNAVAILABLE,
            message="Embedding provider is temporarily unavailable. Please retry shortly.",
        )

    async def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: EmbeddingTaskType = "RETRIEVAL_DOCUMENT",
    ) -> list[list[float]]:
        if not texts:
            return []
        client = self._require_client()
        results: list[list[float]] = []
        for idx in range(0, len(texts), self._batch_size):
            batch = texts[idx : idx + self._batch_size]
            results.extend(await self._embed_batch_with_retry(client, batch, task_type))
        return results


def build_embedding_provider(api_key: str, model: str) -> GeminiEmbeddingProvider:
    return GeminiEmbeddingProvider(api_key=api_key, model=model)
