"""Report per-provider durations and effective deadlines for federated search."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Sequence

from . import app_core_hit
from .search_degradation import safe_error_class


@dataclass(frozen=True)
class _TimedRetrievalContour:
    name: str
    duration_ms: float
    result: Any = None
    error: Exception | None = None
    timed_out: bool = False


def _federated_contour_trace(
    *,
    started: float,
    contour_timeout: float,
    embedding_timeout: float,
    embedding_duration_ms: float,
    embedding_enabled: bool,
    contours: Sequence[_TimedRetrievalContour],
    exact_enabled: bool,
    rerank: dict | None = None,
) -> dict[str, Any]:
    """Return only non-sensitive timings for one completed read-only search."""

    recorded = [
        {
            "name": contour.name,
            **({"error_class": safe_error_class(contour.error)} if contour.error is not None else {}),
            "enabled": True,
            "status": "timed_out" if contour.timed_out else "failed" if contour.error is not None else "completed",
            "duration_ms": app_core_hit._bounded_trace_duration_ms(contour.duration_ms),
            "deadline_ms": contour_timeout * 1000.0,
        }
        for contour in contours
    ]
    if rerank and rerank.get("enabled"):
        recorded.append({"name": "rerank", **rerank})
    if not exact_enabled:
        recorded.append({"name": "exact_identifier", "enabled": False, "status": "disabled", "duration_ms": 0.0})
    return {
        "schema_version": "bhm.retrieval-contour-trace.v1",
        "total_duration_ms": app_core_hit._bounded_trace_duration_ms((time.perf_counter() - started) * 1000.0),
        "embedding": {
            "enabled": embedding_enabled,
            "status": "completed" if embedding_enabled else "skipped",
            "duration_ms": app_core_hit._bounded_trace_duration_ms(embedding_duration_ms),
            "deadline_ms": embedding_timeout * 1000.0,
        },
        "contours": recorded,
        "storage_mutation": False,
        "ranking_changed": False,
    }
