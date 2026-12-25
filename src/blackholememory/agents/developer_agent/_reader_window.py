"""Consume bounded search recommendations without mutating API results."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .quarantine import BHMSearchResult


def reader_items(
    data: dict[str, Any], default_window: int | None
) -> Iterator[tuple[dict, dict]]:
    raw_items = data.get("results")
    if raw_items is None:
        raw_items = data.get("memories")
    if raw_items is None:
        raw_items = data.get("matches")
    if raw_items is None:
        raw_items = []

    decision = data.get("answerability") or {}
    if decision.get("status") == "none":
        return
    signals = decision.get("signals") or {}
    hint = signals.get("evidence_window")
    size = hint.get("size") if isinstance(hint, dict) else None
    if type(size) is not int or not 1 <= size <= 7:
        size = default_window
    # Positions refer to the original page. Never backfill from outside
    # the recommended prefix after applying the local lifecycle checks.
    if size is not None:
        raw_items = raw_items[:size]
    disputed = any(
        signals.get(k) for k in ("open_temporal_conflict", "possible_conflict")
    )
    for item in raw_items:
        metadata = dict(item.get("metadata") or {})
        for flag in ("open_temporal_conflict", "possible_conflict"):
            if item.get(flag):
                metadata[flag] = True
        if disputed:
            metadata["disputed_window"] = True
        if isinstance(hint, dict) and hint.get("missing_parts"):
            metadata["incomplete_window"] = True
        yield item, metadata


def render_sources(
    rows: list[BHMSearchResult],
    *,
    heading: str,
    intro: str,
    fact_label: str,
    text_limit: int,
) -> str:
    marked = [
        row
        for row in rows
        if row.metadata.get("open_temporal_conflict")
        or row.metadata.get("possible_conflict")
    ]
    disputed = bool(marked) or any(row.metadata.get("disputed_window") for row in rows)
    incomplete = any(row.metadata.get("incomplete_window") for row in rows)
    if disputed and len({row.id for row in marked}) < 2:
        rows = [row for row in rows if row not in marked]
    texts = [" ".join(row.content.split()) for row in rows if row.content.strip()]
    if not texts:
        return ""
    warnings = []
    if disputed:
        warnings.append("Отмечены возможные противоречия. Требуется проверка.")
    if incomplete:
        warnings.append("Часть вопроса осталась без подтверждения.")
    description = " ".join(warnings) or intro
    label = "Источник" if warnings else fact_label
    header = f"{heading}\n{description}"
    prefixes = [f"\n- {label} {i + 1}: " for i in range(len(texts))]
    # Reserve room for every selected source, including the last one.
    remaining = text_limit - len(header) - sum(map(len, prefixes))
    if remaining < len(texts):
        return ""
    for n, i in enumerate(sorted(range(len(texts)), key=lambda j: len(texts[j]))):
        limit = remaining // (len(texts) - n)
        if len(texts[i]) > limit:
            texts[i] = texts[i][: limit - 1].rstrip() + "…"
        remaining -= len(texts[i])
    return header + "".join(p + t for p, t in zip(prefixes, texts, strict=True))
