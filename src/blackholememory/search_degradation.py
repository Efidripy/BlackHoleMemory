"""Content-free diagnostics for degraded federated searches, scoped to this process."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import Counter
from collections.abc import Mapping

_LOG = logging.getLogger(__name__)
_CONTOURS = {"exact_identifier", "alias", "local_vector", "global_vector", "rerank"}
_STAGES = _CONTOURS | {
    "embedding_preparation",
    "retrieval_contour",
    "provider_capacity",
    "search_queue",
    "provider_transport",
    "provider_http",
    "provider_warmup",
}
_ERRORS = {
    "RetrievalProviderCapacityExceeded",
    "EmbeddingPreparationTimeout",
    "ResponseTimeout",
    "TimeoutError",
    "ConnectionError",
    "OSError",
    "HTTPException",
    "ReadTimeout",
    "ConnectTimeout",
    "ConnectError",
    "PoolTimeout",
    "ResponseHandlingException",
    "APIConnectionError",
    "APITimeoutError",
}
_PROVIDER_MS = ("queue_ms", "capacity_wait_ms", "embedding_ms", "vector_ms")


def _label(value, allowed, default="unknown"):
    return value if type(value) is str and value in allowed else default


def safe_error_class(exc: Exception) -> str:
    """Keep only recognized exception names, including known base classes."""
    for cls in type(exc).__mro__:
        if cls.__name__ in _ERRORS:
            return cls.__name__
    return "unknown"


def _duration(value):
    if (
        type(value) in (float, int)
        and 0 <= value <= 86_400_000
        and math.isfinite(value)
    ):
        return round(value, 3)
    return None


def _provider_timings(values):
    if not isinstance(values, Mapping):
        return {}
    timings = {
        k: ms for k in _PROVIDER_MS if (ms := _duration(values.get(k))) is not None
    }
    attempts = values.get("attempts")
    if type(attempts) is int and 0 <= attempts <= 2:
        timings["attempts"] = attempts
    return timings


class SearchDegradationTelemetry:
    """Aggregate only bounded labels and numeric counters, never requests or exceptions."""

    def __init__(self):
        self._lock = threading.Lock()
        self._stages = Counter()
        self._errors = Counter()
        self._durations = {}

    def record(
        self,
        stage,
        error_class,
        *,
        elapsed_ms,
        provider=None,
        contour_ms=None,
        fallback_ms=None,
    ):
        event = {
            "stage": _label(stage, _STAGES),
            "error_class": _label(error_class, _ERRORS),
            **_provider_timings(provider),
        }
        for key, value in (
            ("elapsed_ms", elapsed_ms),
            ("contour_ms", contour_ms),
            ("fallback_ms", fallback_ms),
        ):
            if (ms := _duration(value)) is not None:
                event[key] = ms
        with self._lock:
            self._stages[event["stage"]] += 1
            self._errors[event["error_class"]] += 1
            for key, ms in event.items():
                if key.endswith("_ms"):
                    stats = self._durations.setdefault(
                        key, {"count": 0, "sum": 0.0, "max": 0.0}
                    )
                    stats["count"] += 1
                    stats["sum"] += ms
                    stats["max"] = max(stats["max"], ms)
        _LOG.warning(
            "%s", json.dumps({"event": "search_degraded", **event}, allow_nan=False)
        )
        return event

    def snapshot(self):
        with self._lock:
            return {
                "total": sum(self._stages.values()),
                "by_stage": dict(self._stages),
                "by_error_class": dict(self._errors),
                "durations_ms": {
                    key: stats.copy() for key, stats in self._durations.items()
                },
            }


telemetry = SearchDegradationTelemetry()


def partial_degradations(trace, elapsed_ms):
    """A surviving contour can mask another provider's failure in a successful response."""
    if (
        not isinstance(trace, Mapping)
        or trace.get("schema_version") != "bhm.retrieval-contour-trace.v1"
    ):
        return []
    events = []
    contours = trace.get("contours")
    for row in contours if isinstance(contours, list) else ():
        if not isinstance(row, Mapping) or row.get("enabled") is not True:
            continue
        stage = _label(row.get("name"), _CONTOURS)
        status = row.get("status")
        if stage == "unknown" or status not in ("failed", "timed_out"):
            continue
        default = "TimeoutError" if status == "timed_out" else "unknown"
        events.append(
            telemetry.record(
                stage,
                _label(row.get("error_class"), _ERRORS, default),
                elapsed_ms=elapsed_ms,
                provider=trace.get("provider"),
                contour_ms=row.get("duration_ms"),
            )
        )
    return events


async def read_fallback(read, fn, route, exc, *, started, warmup, **kwargs):
    """Report the original degradation even if the bounded fallback itself fails."""
    failed_at = time.perf_counter()
    response = {}
    try:
        response = await read(fn, route, exc, **kwargs)
    finally:
        meta = response.get("fallback_grace")
        if not isinstance(meta, dict):
            meta = response["fallback_grace"] = {}
        stage = (
            "provider_warmup"
            if warmup
            else _label(
                getattr(exc, "bhm_search_stage", None),
                _STAGES,
                _label(meta.get("stage"), _STAGES),
            )
        )
        error = _label(meta.get("reason"), _ERRORS, safe_error_class(exc))
        meta.update(stage=stage, reason=error)
        event = telemetry.record(
            stage,
            error,
            elapsed_ms=(failed_at - started) * 1000,
            fallback_ms=(time.perf_counter() - failed_at) * 1000,
            provider=getattr(exc, "bhm_search_timings", None),
        )
    return response, [event]
