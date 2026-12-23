"""Keep optional query reranking inside the caller's HTTP deadline."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from .resource_limits import BHM_INTERNAL_HTTP_TIMEOUT_SECONDS

_LOGGER = logging.getLogger(__name__)
# Reserve the last fifth for response projection, encoding and loopback transport.
_RERANK_CUTOFF = BHM_INTERNAL_HTTP_TIMEOUT_SECONDS * 0.8


async def rerank_in_budget(
    rerank: Callable[[str, list[dict]], Awaitable[list[dict]]],
    query: str,
    hits: list[dict],
    started: float,
) -> list[dict]:
    remaining = _RERANK_CUTOFF - (time.perf_counter() - started)
    if remaining <= 0:
        _LOGGER.warning("Search skipped optional reranking after retrieval consumed its deadline")
        return hits
    # Keep the original ranking and metadata intact even if a scorer is cancelled
    # after partially annotating its candidates. External cancellation propagates.
    candidates = [{**hit, "metadata": dict(hit.get("metadata") or {})} for hit in hits]
    try:
        async with asyncio.timeout(remaining):
            return await rerank(query, candidates)
    except TimeoutError:
        _LOGGER.warning("Optional reranking reached the search deadline, returning original ranking")
        return hits
