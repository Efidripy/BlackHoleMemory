"""Bound the optional scorer separately from retrieval and the HTTP deadline."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass

from .resource_limits import BHM_SEARCH_HTTP_TIMEOUT_SECONDS
from .retrieval_corroboration import preserve_consensus

_LOGGER = logging.getLogger(__name__)
# Retrieval and reranking share the clock. Reserve time for final filtering,
# serialization and the return trip inside the search client's HTTP timeout.
_RERANK_CUTOFF = BHM_SEARCH_HTTP_TIMEOUT_SECONDS - 3.0
# A slow provider can finish after 15s. The shared cutoff still wins when
# retrieval has already consumed part of the HTTP budget.
_MODEL_BUDGET_SECONDS = 19.0


def model_timeout_seconds() -> float | None:
    """Use one bounded setting for both the provider and the full scoring stage."""
    try:
        requested = float(os.getenv("BHM_LLM_RERANK_TIMEOUT_S", str(_MODEL_BUDGET_SECONDS)))
    except ValueError:
        return None
    if not math.isfinite(requested) or requested <= 0:
        return None
    return min(requested, _MODEL_BUDGET_SECONDS)


@dataclass
class _Run:
    deadline: float
    status: str = "completed"
    reason: str = "ranked"
    cache_hits: int = 0
    cache_lookups: int = 0


# Pointwise scorer tasks share the requesting call's counters. A shared model
# call carries no request identifiers, text, or mutable result records here.
_CURRENT: ContextVar[_Run | None] = ContextVar("rerank_run", default=None)


def rerank_deadline_reached() -> bool:
    """The wall clock can pass the deadline before the event loop runs its timer."""
    run = _CURRENT.get()
    return run is not None and time.perf_counter() >= run.deadline


def review_budget(remaining: float) -> float:
    """Keep the original verdict if a second opinion would consume the deadline."""
    run = _CURRENT.get()
    if run is not None:
        remaining = min(remaining, run.deadline - time.perf_counter())
    return max(0.0, min(6.0, remaining - 0.5))


def record_cache_access(*, hit: bool) -> None:
    run = _CURRENT.get()
    if run is not None:
        run.cache_lookups += 1
        run.cache_hits += int(hit)


def record_rerank_outcome(status: str, reason: str) -> None:
    run = _CURRENT.get()
    if run is not None:
        run.status, run.reason = status, reason


async def rerank_in_budget(
    rerank: Callable[[str, list[dict]], Awaitable[list[dict]]],
    query: str,
    hits: list[dict],
    started: float,
    *,
    diagnostics: dict | None = None,
) -> list[dict]:
    """Keep the original ranking on a missed deadline, propagating external cancellation."""
    begin = time.perf_counter()
    model_timeout = model_timeout_seconds()
    remaining = max(0.0, min(model_timeout or 0.0, _RERANK_CUTOFF - (begin - started)))
    run = _Run(deadline=begin + remaining)
    token = _CURRENT.set(run)
    try:
        if not hits:
            record_rerank_outcome("skipped", "empty")
            return hits
        if model_timeout is None:
            record_rerank_outcome("disabled", "invalid_timeout")
            return hits
        if not remaining:
            record_rerank_outcome("skipped", "budget_exhausted")
            return hits
        candidates = [
            {**hit, "metadata": dict(hit.get("metadata") or {})} for hit in hits
        ]
        scope = asyncio.timeout(remaining)
        try:
            async with scope:
                result = await rerank(query, candidates)
            if scope.expired() or rerank_deadline_reached():
                record_rerank_outcome("timed_out", "deadline")
                return hits
            return preserve_consensus(result, query) if run.status == "completed" else hits
        except TimeoutError:
            reason = "deadline" if scope.expired() or rerank_deadline_reached() else "provider_timeout"
            record_rerank_outcome("timed_out", reason)
            return hits
        except Exception:  # Keep authoritative hits on an optional provider failure.
            record_rerank_outcome("failed", "provider_error")
            return hits
    except asyncio.CancelledError:
        record_rerank_outcome("skipped", "cancelled")
        raise
    finally:
        _CURRENT.reset(token)
        elapsed_ms = round((time.perf_counter() - begin) * 1000, 3)
        if run.status in {"timed_out", "failed"} or run.reason == "budget_exhausted":
            _LOGGER.warning(
                "Optional reranking %s (%s) after %.0f ms, returning original ranking",
                run.status,
                run.reason,
                elapsed_ms,
            )
        if diagnostics is not None:
            cached = (
                run.cache_hits > 0
                and run.cache_hits == run.cache_lookups
                and run.status == "completed"
            )
            diagnostics.update(
                enabled=run.status != "disabled",
                status=run.status,
                reason="cache_hit" if cached else run.reason,
                duration_ms=elapsed_ms,
                deadline_ms=round(remaining * 1000, 3),
                cached=cached,
                cache_hits=run.cache_hits,
                cache_lookups=run.cache_lookups,
            )
