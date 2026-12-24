"""Shared switches for sending text to the paid LLM (opt-in via BHM_LLM_TIER=paid)."""

from __future__ import annotations

import os
from typing import Any, NamedTuple

from .config import settings
from .ecpa_endpoint_policy import PaidECPAEndpointError
from .ecpa_endpoint_policy import load_paid_ecpa_config
from .egress_filter import sanitize_for_egress
from .paid_llm_metrics import (
    _METRIC_LOCK as _METRIC_LOCK,
    _METRICS as _METRICS,
    record_call as record_call,
    snapshot as snapshot,
)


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
