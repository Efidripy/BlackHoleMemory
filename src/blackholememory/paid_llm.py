"""Shared switches for sending text to the paid LLM (opt-in via BHM_LLM_TIER=paid)."""

from __future__ import annotations

import math
import os
import sys
import threading
from typing import Any, NamedTuple

from .config import settings
from .ecpa_endpoint_policy import PaidECPAEndpointError
from .ecpa_endpoint_policy import load_paid_ecpa_config
from .egress_filter import sanitize_for_egress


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
            metrics = {"calls": 0, "errors": 0, "last_error_class": None, "total_ms": 0.0, "max_ms": 0.0}
            _METRICS[normalized_site] = metrics
        metrics["calls"] += 1
        metrics["total_ms"] += latency
        metrics["max_ms"] = max(metrics["max_ms"], latency)
        if not ok:
            metrics["errors"] += 1
            error_type, _, _ = sys.exc_info()
            metrics["last_error_class"] = error_type.__name__ if error_type is not None else "unknown"


def snapshot() -> dict[str, dict[str, Any]]:
    """Return a privacy-safe snapshot of paid LLM call aggregates."""

    with _METRIC_LOCK:
        return {
            site: {
                "calls": values["calls"],
                "errors": values["errors"],
                "last_error_class": values["last_error_class"],
                "avg_ms": values["total_ms"] / values["calls"] if values["calls"] else 0.0,
                "max_ms": values["max_ms"],
            }
            for site, values in _METRICS.items()
        }


def paid_ready() -> bool:
    """Explicit operator opt-in plus a complete endpoint; never inferred from a URL."""
    if settings.llm_tier != "paid":
        return False
    try:
        base_url, model, api_key = load_paid_ecpa_config()
    except PaidECPAEndpointError:
        return False
    configured = (settings.paid_llm_base_url or base_url).rstrip("/")
    configured_model = settings.paid_llm_model or model
    configured_key = settings.paid_llm_api_key or api_key
    return configured == base_url and configured_model == model and bool(configured_key)


def rerank_uses_paid() -> bool:
    """Rerank runs on every search, so it needs its own opt-in on top of the paid tier."""

    return paid_ready() and os.getenv("BHM_PAID_RERANK", "").strip() == "1"


def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.paid_llm_api_key}"} if rerank_uses_paid() else {}


def local_chat_kwargs() -> dict[str, Any]:
    """Qwen-only request field; the paid endpoint must not receive it."""

    return {} if rerank_uses_paid() else {"chat_template_kwargs": {"enable_thinking": False}}


def outbound(text: str) -> str:
    """Secrets and personal data are stripped from anything sent to the paid model."""

    return sanitize_for_egress(text).text if rerank_uses_paid() else text


class ChatEndpoint(NamedTuple):
    base_url: str
    model: str
    api_key: str
    paid: bool


def chat_endpoint() -> ChatEndpoint:
    """Chat model for every non-embedding consumer; embeddings always stay on the local endpoint."""

    if settings.llm_tier == "paid":
        try:
            base_url, model, api_key = load_paid_ecpa_config()
        except PaidECPAEndpointError:
            raise
        configured = (settings.paid_llm_base_url or base_url).rstrip("/")
        configured_model = settings.paid_llm_model or model
        configured_key = settings.paid_llm_api_key or api_key
        if configured != base_url or configured_model != model or not configured_key:
            raise PaidECPAEndpointError("paid ECPA settings do not match central configuration")
        return ChatEndpoint(base_url, model, configured_key, True)
    return ChatEndpoint(settings.mem0_openai_base_url, settings.mem0_llm_model, settings.mem0_api_key, False)


def chat_outbound(text: str) -> str:
    """Secret/PII filter for chat calls; a no-op for the local model."""

    return sanitize_for_egress(text).text if paid_ready() else text
