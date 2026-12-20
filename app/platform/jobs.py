"""JobRunner protocol and bounded in-process async runner with SSE pub/sub."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.core.logging import get_logger

logger = get_logger(__name__)

JobCoroutineFactory = Callable[[], Awaitable[None]]


class JobRunner(Protocol):
    """Protocol for background AI pipeline execution and SSE progress events."""

    def enqueue(self, analysis_id: uuid.UUID, factory: JobCoroutineFactory) -> None: ...

    def subscribe(self, analysis_id: uuid.UUID) -> asyncio.Queue[dict[str, Any]]: ...

    def unsubscribe(self, analysis_id: uuid.UUID, queue: asyncio.Queue[dict[str, Any]]) -> None: ...

    def publish(self, analysis_id: uuid.UUID, event: dict[str, Any]) -> None: ...

    async def shutdown(self) -> None: ...


class InProcessJobRunner:
    """Bounded async job runner (asyncio.Semaphore(2)) for Render Free 512 MB RAM."""

    def __init__(self, *, max_concurrency: int = 2) -> None:
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._tasks: set[asyncio.Task[None]] = set()
        self._subscribers: dict[uuid.UUID, list[asyncio.Queue[dict[str, Any]]]] = {}

    def enqueue(self, analysis_id: uuid.UUID, factory: JobCoroutineFactory) -> None:
        async def _guarded() -> None:
            async with self._semaphore:
                try:
                    await factory()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception(
                        "background_job_crashed",
                        analysis_id=str(analysis_id),
                        error=type(exc).__name__,
                    )

        task = asyncio.create_task(_guarded(), name=f"analysis-{analysis_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def subscribe(self, analysis_id: uuid.UUID) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=32)
        self._subscribers.setdefault(analysis_id, []).append(queue)
        return queue

    def unsubscribe(self, analysis_id: uuid.UUID, queue: asyncio.Queue[dict[str, Any]]) -> None:
        queues = self._subscribers.get(analysis_id)
        if not queues:
            return
        if queue in queues:
            queues.remove(queue)
        if not queues:
            self._subscribers.pop(analysis_id, None)

    def publish(self, analysis_id: uuid.UUID, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(analysis_id, ())):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    async def shutdown(self) -> None:
        pending = list(self._tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
        self._subscribers.clear()
