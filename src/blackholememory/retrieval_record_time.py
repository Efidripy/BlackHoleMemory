"""Classify the temporal evidence of a retrieved record without changing it."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from .temporal_contract import temporal_timestamp


def record_time(record: dict, *, now: datetime) -> str:
    """Return conflict, unknown, future, expired, historical or current.

    Only explicit validity bounds can establish currency. An observation or
    update timestamp alone says nothing about how long an assertion holds.
    """
    metadata = record.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    nested = metadata.get("metadata")
    layers = (record, metadata, nested if isinstance(nested, Mapping) else {})

    def field(name: str):
        for key in (name, f"temporal_{name}"):
            for layer in layers:
                if layer.get(key) is not None:
                    return layer[key]
        return None

    if any(
        layer.get(flag) in (True, 1, "true", "1")
        for layer in layers
        for flag in ("open_temporal_conflict", "possible_conflict")
    ):
        return "conflict"
    if now.utcoffset() is None:
        return "unknown"
    try:
        start = temporal_timestamp(field("valid_from"))
        end = temporal_timestamp(field("valid_to"))
        observed = temporal_timestamp(field("observed_at"))
    except (ValueError, TypeError, OverflowError):
        return "unknown"

    # Compact hits may omit open_interval. An explicit flag must agree with
    # the upper bound, as in temporal_contract.validate_temporal_interval.
    is_open = field("open_interval")
    if is_open is not None:
        if is_open not in (True, False, 1, 0):
            return "unknown"
        if bool(is_open) != (end is None):
            return "conflict"
    if start and end and start >= end:
        return "conflict"
    if (observed and observed > now) or (start and start > now):
        return "future"
    if end and now >= end:
        return "expired"

    # Both task opening and closing create session records. For untyped
    # sidecar rows require evidence of completion, not just the artifact kind.
    session = field("artifact_kind") == "session-record" or str(
        field("upsert_key") or ""
    ).startswith("session-record:")
    if (
        field("event_role") == "trace"
        or (
            field("status") == "closed"
            and (session or field("task_id") or field("session_id"))
        )
        or (
            session
            and str(field("done") or "").strip()
            and field("checks") != "task_open"
        )
    ):
        return "historical"
    return "current" if start or end else "unknown"
