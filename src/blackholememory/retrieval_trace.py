"""Build bounded rank receipts and filter in-process retrieval telemetry."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

_ALLOWED_CONTOUR_NAMES = frozenset({"local_vector", "global_vector", "exact_identifier", "alias", "rerank"})
_ALLOWED_CONTOUR_STATUS = frozenset({"completed", "failed", "timed_out", "disabled", "skipped"})
_RERANK_REASONS = frozenset({
    "ranked", "cache_hit", "empty", "budget_exhausted", "deadline",
    "review_confirmed", "review_declined", "review_failed",
    "provider_timeout", "provider_error", "cancelled", "disabled", "confident_head", "condition_mismatch",
    "http_error", "transport_error", "invalid_response", "truncated_response", "model_mismatch", "missing_identifier",
})
_RANK_STAGES = ("eligible", "selected", "hybrid", "model_input", "reranked", "filtered", "merged")


def source_positions(hits: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Request-local only. Never expose the lookup keys to a client."""
    positions = {}
    for rank, hit in enumerate(hits, 1):
        if rank > 1000:
            break
        meta = hit.get("metadata") or {}
        key = meta.get("source_id") or hit.get("source_id") or hit.get("id")
        if isinstance(key, str) and key:
            positions.setdefault(key, rank)
    return positions


def rank_receipt(page: list[dict], stages: dict, batches: dict) -> list[dict]:
    """Only numeric ranks for the records actually on this page, no query text."""
    clauses = [source_positions(rows) for rows in list(batches.values())[:6]]
    receipt = []
    for item in page[:200]:
        key = (item.get("metadata") or {}).get("source_id") or item.get("source_id") or item.get("id")
        receipt.append({
            **{name: stages.get(name, {}).get(key) for name in _RANK_STAGES},
            "clauses": [ranks.get(key) for ranks in clauses],
        })
    return receipt


def _rank_stage(trace: Mapping[str, Any] | None, count: int) -> dict | None:
    if not isinstance(trace, Mapping) or trace.get("schema_version") != "bhm.retrieval-contour-trace.v1":
        return None
    rows = trace.get("source_ranks")
    if not isinstance(rows, list) or not rows or len(rows) != count:
        return None

    def rank(value):
        return value if type(value) is int and 1 <= value <= 1000 else None

    safe = []
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("clauses"), list):
            return None
        safe.append({
            **{name: rank(row.get(name)) for name in _RANK_STAGES},
            "clauses": [rank(n) for n in row["clauses"][:6]],
        })
    return {"name": "source_ranks", "rows": safe}


def _candidate_stage(trace):
    """Expose counts after authority checks only. Never reflect provider payloads."""
    if not isinstance(trace, Mapping) or trace.get("schema_version") != "bhm.retrieval-contour-trace.v1":
        return None
    data = trace.get("candidate_flow")
    if not isinstance(data, Mapping):
        return None
    keys = ("authorized", "unique", "shortlisted", "hybrid", "merged")
    if not all(type(data.get(k)) is int and 0 <= data[k] <= 1000 for k in keys):
        return None
    if not data["authorized"] >= data["unique"] >= data["shortlisted"]:
        return None
    return {"name": "candidate_flow", **{k: data[k] for k in keys}}


def _clause_stage(trace):
    if not isinstance(trace, Mapping) or trace.get("schema_version") != "bhm.retrieval-contour-trace.v1":
        return None
    results = trace.get("clause_searches")
    if not isinstance(results, list):
        return None
    searches = []
    for item in results[:7]:
        if not isinstance(item, Mapping):
            continue
        part, status = item.get("part"), item.get("status")
        if type(part) is int and 1 <= part <= 6 and isinstance(status, str) and (
            status in _ALLOWED_CONTOUR_STATUS or status == "reused"
        ):
            searches.append({"part": part, "status": status, "count": _bounded_count(item.get("count"), maximum=8)})
            if item.get("offset") == 8 and type(item.get("accepted")) is bool:
                searches[-1].update(offset=8, accepted=item["accepted"])
    return {"name": "clause_searches", "results": searches} if searches else None


def _bounded_count(value: object, *, maximum: int = 200) -> int:
    try:
        return max(0, min(int(value), maximum))
    except (TypeError, ValueError):
        return 0


def _bounded_duration_ms(value: object) -> float:
    try:
        return round(max(0.0, min(float(value), 60_000.0)), 3)
    except (TypeError, ValueError):
        return 0.0


def _contour_timing_stage(trace: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Sanitize an in-process trace; never reflect raw caller-controlled fields."""

    if not isinstance(trace, Mapping) or trace.get("schema_version") != "bhm.retrieval-contour-trace.v1":
        return None
    raw_embedding = trace.get("embedding") if isinstance(trace.get("embedding"), Mapping) else {}
    contours: list[dict[str, Any]] = []
    raw_contours = trace.get("contours") if isinstance(trace.get("contours"), list) else []
    for raw_contour in raw_contours:
        if not isinstance(raw_contour, Mapping):
            continue
        name = str(raw_contour.get("name") or "")
        status = str(raw_contour.get("status") or "")
        if name not in _ALLOWED_CONTOUR_NAMES or status not in _ALLOWED_CONTOUR_STATUS:
            continue
        reason = raw_contour.get("reason")
        show_reason = name == "rerank" and isinstance(reason, str) and reason in _RERANK_REASONS
        contours.append(
            {
                "name": name,
                **({"cached": bool(raw_contour.get("cached"))} if name == "rerank" else {}),
                **({"reason": reason} if show_reason else {}),
                "enabled": bool(raw_contour.get("enabled")),
                "status": status,
                "duration_ms": _bounded_duration_ms(raw_contour.get("duration_ms")),
                "deadline_ms": _bounded_duration_ms(raw_contour.get("deadline_ms")),
            }
        )
    from .search_degradation import _provider_timings

    provider = _provider_timings(trace.get("provider"))
    return {
        "name": "contour_timings",
        **({"provider": provider} if provider else {}),
        "schema_version": "bhm.retrieval-contour-trace.v1",
        "total_duration_ms": _bounded_duration_ms(trace.get("total_duration_ms")),
        "embedding": {
            "enabled": bool(raw_embedding.get("enabled")),
            "status": "completed" if bool(raw_embedding.get("enabled")) else "skipped",
            "duration_ms": _bounded_duration_ms(raw_embedding.get("duration_ms")),
            "deadline_ms": _bounded_duration_ms(raw_embedding.get("deadline_ms")),
        },
        "contours": contours,
    }
