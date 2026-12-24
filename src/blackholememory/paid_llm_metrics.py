"""Fixed, numerical counters for paid calls. Never retain provider payloads."""

from __future__ import annotations

import math
import sys
import threading
from typing import Any

_MAX_METRIC_SITES = 16
_METRIC_LOCK = threading.RLock()
_METRICS: dict[str, dict[str, Any]] = {}


def record_call(site: str, ok: bool, latency_ms: float) -> None:
    """Record bounded aggregate metrics for one paid LLM call."""

    normalized_site = str(site).strip()[:64] or "unknown"
    try:
        latency = float(latency_ms)
    except (TypeError, ValueError):
        latency = 0.0
    if not math.isfinite(latency) or latency < 0.0:
        latency = 0.0
    with _METRIC_LOCK:
        metrics = _METRICS.get(normalized_site)
        if metrics is None:
            if len(_METRICS) >= _MAX_METRIC_SITES:
                return
            metrics = {
                "calls": 0,
                "errors": 0,
                "last_error_class": None,
                "total_ms": 0.0,
                "max_ms": 0.0,
            }
            _METRICS[normalized_site] = metrics
        metrics["calls"] += 1
        metrics["total_ms"] += latency
        metrics["max_ms"] = max(metrics["max_ms"], latency)
        if not ok:
            metrics["errors"] += 1
            error_type, _, _ = sys.exc_info()
            metrics["last_error_class"] = (
                error_type.__name__ if error_type is not None else "unknown"
            )


def snapshot() -> dict[str, dict[str, Any]]:
    """Return a privacy-safe snapshot of paid LLM call aggregates."""

    with _METRIC_LOCK:
        return {
            site: {
                "calls": values["calls"],
                "errors": values["errors"],
                "last_error_class": values["last_error_class"],
                "avg_ms": values["total_ms"] / values["calls"]
                if values["calls"]
                else 0.0,
                "max_ms": values["max_ms"],
                **(
                    {name: values.get(name, 0) for name in _USAGE_FIELDS}
                    if site == "rerank"
                    else {}
                ),
            }
            for site, values in _METRICS.items()
        }


_USAGE_FIELDS = (
    "usage_calls",
    "prompt_tokens",
    "completion_tokens",
    "reasoning_tokens",
    "reasoning_calls",
)


def _count(value: Any) -> bool:
    # Provider JSON is untrusted. No coercion, arbitrary labels or oversized integers.
    return type(value) is int and 0 <= value <= 2**31 - 1


def record_rerank_usage(usage: Any) -> None:
    """Count only measured fields. An explicit zero reasoning count is significant."""
    if type(usage) is not dict:
        return
    details = usage.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if type(details) is dict else None
    values = {
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": reasoning,
    }
    counts = {name: n for name, n in values.items() if _count(n)}
    if not counts:
        return
    with _METRIC_LOCK:
        metrics = _METRICS.get("rerank")
        if metrics is None:
            return
        metrics["usage_calls"] = metrics.get("usage_calls", 0) + 1
        if "reasoning_tokens" in counts:
            metrics["reasoning_calls"] = metrics.get("reasoning_calls", 0) + 1
        for name, value in counts.items():
            metrics[name] = metrics.get(name, 0) + value
