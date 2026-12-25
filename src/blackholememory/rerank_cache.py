"""Bounded model-grade reuse. The cache owns no result records or prompt text."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .retrieval_budget import record_cache_access, rerank_deadline_reached

Grades = tuple[float, ...]


def score_key(
    query: str,
    candidates: Sequence[Mapping[str, Any]],
    *,
    endpoint: str,
    model: str,
    mode: str,
    paid: bool,
    system_prompt: str,
    options: Mapping[str, Any],
) -> bytes:
    """Bind the whole ordered request, including the actual content even when a supplied digest is stale."""
    digest = hashlib.sha256()

    def add(fields: tuple) -> None:
        digest.update(
            json.dumps(
                fields,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode()
        )

    add((query, endpoint, model, mode, paid, system_prompt, options))
    for hit in candidates:
        meta = hit.get("metadata") if isinstance(hit.get("metadata"), Mapping) else {}
        add(
            (
                hit.get("project"),
                meta.get("project"),
                hit.get("id"),
                hit.get("source_id"),
                meta.get("source_id"),
                hit.get("memory_id"),
                meta.get("memory_id"),
                hit.get("revision_id"),
                meta.get("revision_id"),
                hit.get("content_sha256"),
                meta.get("content_sha256"),
                hit.get("title") or meta.get("raw_title"),
                hit.get("content") or hit.get("memory") or "",
                tuple(
                    bool(hit.get(key) or meta.get(key))
                    for key in ("no_direct_answer", "possible_conflict", "open_temporal_conflict", "reviewed_relevance")
                ),
            )
        )
    return digest.digest()


@dataclass
class _Flight:
    task: asyncio.Task[Grades]
    waiters: int = 0


def _consume_finished(task: asyncio.Task[Grades]) -> None:
    if not task.cancelled():
        task.exception()  # A disconnected last waiter may not observe the provider failure.


class ScoreCache:
    """LRU/TTL scores shared across requests; in-flight tasks never cross event loops."""

    def __init__(self, *, capacity: int = 512, ttl: float = 300.0):
        self._capacity = capacity
        self._ttl = ttl
        self._values: OrderedDict[bytes, tuple[float, Grades]] = OrderedDict()
        self._pending: dict[tuple[asyncio.AbstractEventLoop, bytes], _Flight] = {}
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._values.clear()
            # Existing callers keep their tasks, but late completions cannot repopulate the cache.
            self._pending.clear()

    async def get(self, key: bytes, compute: Callable[[], Awaitable[Grades]]) -> Grades:
        loop = asyncio.get_running_loop()
        slot = (loop, key)
        with self._lock:
            cached = self._values.pop(key, None)
            if cached is not None and time.monotonic() < cached[0]:
                self._values[key] = cached
                record_cache_access(hit=True)
                return cached[1]
            record_cache_access(hit=False)
            flight = self._pending.get(slot)
            if flight is None and len(self._pending) < self._capacity:
                flight = _Flight(loop.create_task(compute()))
                self._pending[slot] = flight
                flight.task.add_done_callback(_consume_finished)
            if flight is not None:
                flight.waiters += 1
        if flight is None:
            return await compute()
        try:
            grades = await asyncio.shield(flight.task)
            with self._lock:
                if self._pending.get(slot) is flight and not rerank_deadline_reached():
                    del self._pending[slot]
                    self._values[key] = (time.monotonic() + self._ttl, grades)
                    self._values.move_to_end(key)
                    while len(self._values) > self._capacity:
                        self._values.popitem(last=False)
            return grades
        finally:
            with self._lock:
                flight.waiters -= 1
                last = flight.waiters == 0
                if last and self._pending.get(slot) is flight:
                    del self._pending[slot]
            if last and not flight.task.done():
                flight.task.cancel()
