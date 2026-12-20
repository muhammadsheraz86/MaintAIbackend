"""LLMProvider protocol, Gemini primary adapter, optional Groq fallback, and retryable wrapper."""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from typing import Any, Protocol, cast

from google import genai
from google.genai import types
from groq import AsyncGroq

from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger

logger = get_logger(__name__)


class RetryableLLMError(Exception):
    """Raised when an upstream LLM returns 429, 5xx, or timeout (eligible for Groq fallback)."""


@dataclass(frozen=True, slots=True)
class ImagePayload:
    """In-memory hardened image passed to multimodal Observer/Zoom calls."""

    label: str  # e.g. IMG_0, ZOOM_0
    mime_type: str
    data: bytes


@dataclass(frozen=True, slots=True)
class LLMCallResult:
    """Normalized LLM text/JSON response with provenance metadata."""

    text: str
    provider: str
    model: str


class LLMProvider(Protocol):
    """Protocol for multimodal vision observation, structured reasoning, and follow-up chat."""

    @property
    def name(self) -> str: ...

    @property
    def observer_model(self) -> str: ...

    @property
    def reasoner_model(self) -> str: ...

    @property
    def supports_vision(self) -> bool: ...

    async def observe_images(
        self,
        *,
        images: list[ImagePayload],
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult: ...

    async def reason_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult: ...

    async def chat_reply(
        self,
        *,
        system_instruction: str,
        prompt: str,
    ) -> LLMCallResult: ...


def _is_retryable_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        token in text
        for token in (
            "429",
            "500",
            "502",
            "503",
            "504",
            "quota",
            "rate limit",
            "resource_exhausted",
            "timeout",
            "timed out",
            "overloaded",
            "unavailable",
        )
    )


class GeminiProvider:
    """Primary multimodal/reasoning adapter using official google-genai SDK."""

    def __init__(
        self,
        *,
        api_key: str,
        observer_model: str,
        reasoner_model: str,
    ) -> None:
        self._api_key = api_key.strip()
        self._observer_model = observer_model.strip() or "gemini-2.5-flash"
        self._reasoner_model = reasoner_model.strip() or "gemini-2.5-flash"
        self._client: genai.Client | None = (
            genai.Client(api_key=self._api_key) if self._api_key else None
        )

    @property
    def name(self) -> str:
        return "gemini"

    @property
    def observer_model(self) -> str:
        return self._observer_model

    @property
    def reasoner_model(self) -> str:
        return self._reasoner_model

    @property
    def supports_vision(self) -> bool:
        return self._client is not None

    def _require_client(self) -> genai.Client:
        if self._client is None:
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="AI provider is not configured on this server",
            )
        return self._client

    async def observe_images(
        self,
        *,
        images: list[ImagePayload],
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        client = self._require_client()
        parts: list[types.Part] = []
        for img in images:
            parts.append(types.Part.from_text(text=f"[{img.label}]"))
            parts.append(types.Part.from_bytes(data=img.data, mime_type=img.mime_type))
        parts.append(types.Part.from_text(text=prompt))
        contents: list[types.Content] = [types.Content(role="user", parts=parts)]

        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self._observer_model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        temperature=0.1,
                    ),
                ),
                timeout=60.0,
            )
            return LLMCallResult(
                text=response.text or "{}",
                provider=self.name,
                model=self._observer_model,
            )
        except Exception as exc:
            if isinstance(exc, TimeoutError) or _is_retryable_error(exc):
                raise RetryableLLMError(type(exc).__name__) from exc
            logger.warning("gemini_observe_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Vision analysis service failed. Please retry shortly.",
            ) from exc

    async def reason_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        client = self._require_client()
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self._reasoner_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        temperature=0.1,
                    ),
                ),
                timeout=60.0,
            )
            return LLMCallResult(
                text=response.text or "{}",
                provider=self.name,
                model=self._reasoner_model,
            )
        except Exception as exc:
            if isinstance(exc, TimeoutError) or _is_retryable_error(exc):
                raise RetryableLLMError(type(exc).__name__) from exc
            logger.warning("gemini_reason_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Reasoning service failed. Please retry shortly.",
            ) from exc

    async def chat_reply(
        self,
        *,
        system_instruction: str,
        prompt: str,
    ) -> LLMCallResult:
        client = self._require_client()
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self._reasoner_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.2,
                    ),
                ),
                timeout=30.0,
            )
            return LLMCallResult(
                text=(response.text or "").strip(),
                provider=self.name,
                model=self._reasoner_model,
            )
        except Exception as exc:
            if isinstance(exc, TimeoutError) or _is_retryable_error(exc):
                raise RetryableLLMError(type(exc).__name__) from exc
            logger.warning("gemini_chat_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Follow-up assistant is temporarily unavailable.",
            ) from exc


class GroqProvider:
    """Optional fallback LLM provider (ADR-005: text Reasoner default, Vision opt-in only)."""

    def __init__(
        self,
        *,
        api_key: str,
        vision_model: str = "",
        reasoner_model: str = "",
    ) -> None:
        self._api_key = api_key.strip()
        self._vision_model = vision_model.strip()
        self._reasoner_model = reasoner_model.strip()
        self._client: AsyncGroq | None = (
            AsyncGroq(api_key=self._api_key, timeout=45.0) if self._api_key else None
        )

    @property
    def name(self) -> str:
        return "groq"

    @property
    def observer_model(self) -> str:
        return self._vision_model

    @property
    def reasoner_model(self) -> str:
        return self._reasoner_model

    @property
    def supports_vision(self) -> bool:
        return self._client is not None and bool(self._vision_model)

    async def observe_images(
        self,
        *,
        images: list[ImagePayload],
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        if self._client is None or not self._vision_model:
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Groq vision fallback model is not configured",
            )
        user_content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img in images:
            b64 = base64.b64encode(img.data).decode("ascii")
            user_content.append({"type": "text", "text": f"[{img.label}]"})
            user_content.append(
                {"type": "image_url", "image_url": {"url": f"data:{img.mime_type};base64,{b64}"}}
            )
        try:
            messages_payload: Any = [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_content},
            ]
            completion = await self._client.chat.completions.create(
                model=self._vision_model,
                messages=messages_payload,
                response_format=cast(Any, {"type": "json_object"}),
                temperature=0.1,
            )
            content = completion.choices[0].message.content or "{}"
            return LLMCallResult(text=content, provider=self.name, model=self._vision_model)
        except Exception as exc:
            logger.warning("groq_observe_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Fallback vision service is temporarily unavailable.",
            ) from exc

    async def reason_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        if self._client is None or not self._reasoner_model:
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Groq reasoning fallback model is not configured",
            )
        try:
            completion = await self._client.chat.completions.create(
                model=self._reasoner_model,
                messages=[
                    {"role": "system", "content": system_instruction},
                    {
                        "role": "user",
                        "content": (
                            f"{prompt}\n\nReturn strict JSON matching schema keys:\n"
                            f"{json.dumps(json_schema)}"
                        ),
                    },
                ],
                response_format={"type": "json_object"},
                temperature=0.1,
            )
            content = completion.choices[0].message.content or "{}"
            return LLMCallResult(text=content, provider=self.name, model=self._reasoner_model)
        except Exception as exc:
            logger.warning("groq_reason_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Fallback reasoning service is temporarily unavailable.",
            ) from exc

    async def chat_reply(
        self,
        *,
        system_instruction: str,
        prompt: str,
    ) -> LLMCallResult:
        if self._client is None or not self._reasoner_model:
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Groq fallback model is not configured",
            )
        try:
            completion = await self._client.chat.completions.create(
                model=self._reasoner_model,
                messages=[
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
            )
            content = (completion.choices[0].message.content or "").strip()
            return LLMCallResult(text=content, provider=self.name, model=self._reasoner_model)
        except Exception as exc:
            logger.warning("groq_chat_failed", error=type(exc).__name__)
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="Fallback assistant is temporarily unavailable.",
            ) from exc


class FallbackLLMProvider:
    """Routes primary Gemini calls and falls back to Groq strictly on 429/5xx/timeout."""

    def __init__(self, primary: LLMProvider, fallback: LLMProvider | None = None) -> None:
        self._primary = primary
        self._fallback = fallback

    @property
    def name(self) -> str:
        return self._primary.name

    @property
    def observer_model(self) -> str:
        return self._primary.observer_model

    @property
    def reasoner_model(self) -> str:
        return self._primary.reasoner_model

    @property
    def supports_vision(self) -> bool:
        return self._primary.supports_vision or bool(
            self._fallback and self._fallback.supports_vision
        )

    async def observe_images(
        self,
        *,
        images: list[ImagePayload],
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        try:
            return await self._primary.observe_images(
                images=images,
                system_instruction=system_instruction,
                prompt=prompt,
                json_schema=json_schema,
            )
        except RetryableLLMError as exc:
            if self._fallback is not None and self._fallback.supports_vision:
                logger.warning("llm_vision_fallback_triggered", reason=str(exc))
                return await self._fallback.observe_images(
                    images=images,
                    system_instruction=system_instruction,
                    prompt=prompt,
                    json_schema=json_schema,
                )
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="AI vision service is rate-limited or temporarily unavailable.",
            ) from exc

    async def reason_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        try:
            return await self._primary.reason_json(
                system_instruction=system_instruction,
                prompt=prompt,
                json_schema=json_schema,
            )
        except RetryableLLMError as exc:
            if self._fallback is not None and self._fallback.reasoner_model:
                logger.warning("llm_reason_fallback_triggered", reason=str(exc))
                return await self._fallback.reason_json(
                    system_instruction=system_instruction,
                    prompt=prompt,
                    json_schema=json_schema,
                )
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="AI reasoning service is rate-limited or temporarily unavailable.",
            ) from exc

    async def chat_reply(
        self,
        *,
        system_instruction: str,
        prompt: str,
    ) -> LLMCallResult:
        try:
            return await self._primary.chat_reply(
                system_instruction=system_instruction,
                prompt=prompt,
            )
        except RetryableLLMError as exc:
            if self._fallback is not None and self._fallback.reasoner_model:
                logger.warning("llm_chat_fallback_triggered", reason=str(exc))
                return await self._fallback.chat_reply(
                    system_instruction=system_instruction,
                    prompt=prompt,
                )
            raise AppError(
                code=ErrorCode.AI_UNAVAILABLE,
                message="AI assistant is rate-limited or temporarily unavailable.",
            ) from exc


def build_llm_provider(
    *,
    gemini_api_key: str,
    gemini_observer_model: str,
    gemini_reasoner_model: str,
    groq_api_key: str = "",
    groq_vision_model: str = "",
    groq_reasoner_model: str = "",
) -> LLMProvider:
    primary = GeminiProvider(
        api_key=gemini_api_key,
        observer_model=gemini_observer_model,
        reasoner_model=gemini_reasoner_model,
    )
    fallback: GroqProvider | None = None
    if groq_api_key.strip() and (groq_reasoner_model.strip() or groq_vision_model.strip()):
        fallback = GroqProvider(
            api_key=groq_api_key,
            vision_model=groq_vision_model,
            reasoner_model=groq_reasoner_model,
        )
    return FallbackLLMProvider(primary=primary, fallback=fallback)
