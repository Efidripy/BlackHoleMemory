"""Content-free observability receipt for the canonical retrieval path.

The builder records bounded timings and route counts without query text or memory IDs.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = "bhm.retrieval-query-plan.v1"
_ALLOWED_ORIGINS = frozenset({"LOCAL", "GLOBAL"})
_ALLOWED_ROUTES = frozenset({"vector", "exact-identifier", "alias", "lesson"})
_ALLOWED_CONTOUR_NAMES = frozenset({"local_vector", "global_vector", "exact_identifier", "alias", "rerank"})
_ALLOWED_CONTOUR_STATUS = frozenset({"completed", "failed", "timed_out", "disabled", "skipped"})
_RERANK_REASONS = frozenset({
    "ranked", "cache_hit", "empty", "budget_exhausted", "deadline",
    "provider_timeout", "provider_error", "cancelled", "disabled", "confident_head",
    "http_error", "transport_error", "invalid_response", "truncated_response", "model_mismatch", "missing_identifier",
})
_RANK_STAGES = ("hybrid", "model_input", "reranked", "filtered", "merged")


def source_positions(hits: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Request-local only. Never expose the lookup keys to a client."""
    positions = {}
    for rank, hit in enumerate(hits, 1):
        if rank > 1000:
            break
        meta = hit.get("metadata") or {}
        key = meta.get("source_id") or hit.get("id")
        if isinstance(key, str) and key:
            positions.setdefault(key, rank)
    return positions


def rank_receipt(page: list[dict], stages: dict, batches: dict) -> list[dict]:
    """Only numeric ranks for the records actually on this page, no query text."""
    clauses = [source_positions(rows) for rows in list(batches.values())[:2]]
    receipt = []
    for item in page[:200]:
        key = (item.get("metadata") or {}).get("source_id") or item.get("id")
        receipt.append({
            **{name: stages[name].get(key) for name in _RANK_STAGES},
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
            "clauses": [rank(n) for n in row["clauses"][:2]],
        })
    return {"name": "source_ranks", "rows": safe}


def _clause_stage(trace):
    if not isinstance(trace, Mapping) or trace.get("schema_version") != "bhm.retrieval-contour-trace.v1":
        return None
    results = trace.get("clause_searches")
    if not isinstance(results, list):
        return None
    searches = []
    for item in results[:2]:
        if not isinstance(item, Mapping):
            continue
        part, status = item.get("part"), item.get("status")
        if type(part) is int and 1 <= part <= 6 and isinstance(status, str) and status in _ALLOWED_CONTOUR_STATUS:
            searches.append({"part": part, "status": status, "count": _bounded_count(item.get("count"), maximum=8)})
    return {"name": "clause_searches", "results": searches} if searches else None


def _bounded_count(value: object, *, maximum: int = 200) -> int:
    try:
        return max(0, min(int(value), maximum))
    except (TypeError, ValueError):
        return 0


def _route_counts(hits: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for hit in hits:
        metadata = hit.get("metadata") if isinstance(hit.get("metadata"), Mapping) else {}
        origin = str(hit.get("context_origin") or metadata.get("context_origin") or "LOCAL").upper()
        route = str(metadata.get("retrieval_route") or "vector").casefold()
        if origin not in _ALLOWED_ORIGINS:
            origin = "LOCAL"
        if route not in _ALLOWED_ROUTES:
            route = "vector"
        counts[f"{origin.lower()}:{route}"] += 1
    return dict(sorted(counts.items()))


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
    return {
        "name": "contour_timings",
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


def build_retrieval_query_plan(
    *,
    requested_limit: int,
    offset: int,
    total_candidates: int,
    returned_hits: Iterable[Mapping[str, Any]],
    duration_ms: float,
    include_global: bool,
    include_graph_expansion: bool,
    typed_filter_requested: bool,
    temporal_filter_requested: bool,
    contour_trace: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a bounded plan receipt for one completed read-only search."""

    requested = _bounded_count(requested_limit)
    safe_offset = _bounded_count(offset)
    total = _bounded_count(total_candidates, maximum=100_000)
    routes = _route_counts(returned_hits)
    returned = min(sum(routes.values()), requested)
    underfill_reason: str | None = None
    if returned < requested:
        underfill_reason = "no_eligible_candidates" if total == 0 else "eligible_candidates_exhausted"
    stages = [
        {"name": "identity_scope", "status": "project_bound"},
        {
            "name": "metadata_prefilter",
            "typed_filter_requested": bool(typed_filter_requested),
            "temporal_filter_requested": bool(temporal_filter_requested),
        },
        {"name": "candidate_routes", "returned_by_route": routes, "global_enabled": bool(include_global)},
    ]
    if timing_stage := _contour_timing_stage(contour_trace):
        stages.append(timing_stage)
    if ranks := _rank_stage(contour_trace, returned):
        stages.append(ranks)
    if clauses := _clause_stage(contour_trace):
        stages.append(clauses)
    stages.extend([
        {"name": "fusion", "strategy": "existing-deterministic-ranker"},
        {"name": "post_filter", "graph_expansion_enabled": bool(include_graph_expansion)},
    ])
    return {
        "schema_version": SCHEMA_VERSION,
        "read_only": True,
        "requested_limit": requested,
        "offset": safe_offset,
        "total_candidates": total,
        "returned_candidates": returned,
        "underfill_reason": underfill_reason,
        "duration_ms": _bounded_duration_ms(duration_ms),
        "stages": stages,
        "query_plan_builder": {
            "reads_completed_search_result_only": True,
            "sqlite_mutation": False,
            "qdrant_mutation": False,
            "mem0_mutation": False,
            "retrieval_policy_changed": False,
        },
    }


__all__ = ["SCHEMA_VERSION", "build_retrieval_query_plan"]
