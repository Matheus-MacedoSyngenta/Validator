"""Resizable asyncio semaphore for gateway requests on one event loop."""

import asyncio
from types import TracebackType
from typing import Self


class ConcurrencyLimiter:
    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("Concurrency limit must be positive")
        self._limit = limit
        self._semaphore = asyncio.Semaphore(limit)
        self._retiring = 0

    @property
    def limit(self) -> int:
        return self._limit

    def resize(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("Concurrency limit must be positive")
        # Retire excess permits on their next acquisition. In-flight calls finish normally.
        self._retiring += self._limit - limit
        self._limit = limit
        while self._retiring < 0:
            self._semaphore.release()
            self._retiring += 1

    async def __aenter__(self) -> Self:
        await self._semaphore.acquire()
        while self._retiring:
            self._retiring -= 1
            await self._semaphore.acquire()
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._semaphore.release()
