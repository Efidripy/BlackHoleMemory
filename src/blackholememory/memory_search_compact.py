"""Compact projection for memory search responses."""

from __future__ import annotations

import os
import re
from typing import Any, Mapping

from .retrieval_evidence import TOKEN_RE as _TOKEN_RE, strip_questions as _strip_questions
from .retrieval_routing import classify_query
from .retrieval_time import compact_time_evidence

_MAX_TOKEN_OCCURRENCES = 40


def _best_window_start(lowered: str, tokens: list[str], limit: int) -> int:
    """Start of the window that covers the most distinct query tokens."""

    best_start, best_hits = 0, 0
    for token in tokens:
        position = lowered.find(token)
        for _ in range(_MAX_TOKEN_OCCURRENCES):
            if position < 0:
                break
            start = max(0, position - limit // 4)
            window = lowered[start : start + limit]
            hits = sum(1 for other in tokens if other in window)
            if hits > best_hits:
                best_start, best_hits = start, hits
            position = lowered.find(token, position + len(token))
    return best_start


def _snippet(content: str, query: str, limit: int) -> tuple[str, bool]:
    text = str(content or "").strip()
    source = re.split(r"(?im)^[ \t]*(?:синонимы|synonyms):", _strip_questions(text), maxsplit=1)[0].rstrip() or text
    if len(source) <= limit:
        return source, False
    # Short words ("как", "что") match everywhere and would pin the window to noise.
    query_tokens = sorted({token.casefold() for token in _TOKEN_RE.findall(query or "") if len(token) >= 4})
    lowered = source.casefold()
    start = _best_window_start(lowered, query_tokens, limit)
    budget = max(limit - 1, 1)
    excerpt = source[start : start + budget]
    excerpt = excerpt.split(" ", 1)[-1] if start else excerpt
    if len(excerpt) >= budget:
        excerpt = excerpt[:budget].rsplit(" ", 1)[0]
    return excerpt.rstrip() + "…", True


def compact_search_response(response: dict, *, snippet_chars: int = 280) -> dict:
    """Remove large metadata while retaining useful search context."""

    compact: dict[str, Any] = {
        key: response[key] for key in ("total", "limit", "offset", "query", "answerability", "weak_matches", "hint", "suggested_source", "routing") if key in response
    }
    cross_project = response.get("cross_project")
    if isinstance(cross_project, Mapping):
        compact["cross_project"] = {
            key: cross_project[key]
            for key in ("projects_searched", "projects_with_hits", "skipped")
            if key in cross_project
        }
    memories = []
    query = str(response.get("query") or "")
    signals = (response.get("answerability") or {}).get("signals") or {}
    refs = signals.get("part_evidence") or signals.get("local_evidence") or []
    for item in response.get("memories") or []:
        metadata = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
        content = item.get("content", item.get("memory", ""))
        limit = max(int(snippet_chars), 1)
        snippet, has_more = _snippet(content, query, limit)
        # Prefer verbatim evidence over an unrelated high-overlap window.
        # Offsets refer to the unmodified full record, not the compact snippet.
        for ref in refs[:6]:
            if not isinstance(ref, Mapping) or ref.get("position") != len(memories) + 1:
                continue
            start, end = ref.get("start"), ref.get("end")
            if type(start) is int and type(end) is int and isinstance(content, str) and 0 <= start < end <= len(content):
                if end - start <= limit:
                    snippet, has_more = content[start:end], start > 0 or end < len(content)
                    break
        channels = item.get("fusion_channels", metadata.get("fusion_channels", [])) or []
        projected = {
            "id": item.get("id"),
            "title": item.get("title"),
            "project": item.get("project", metadata.get("project")),
            "type": item.get("type", item.get("memory_type", metadata.get("memory_type"))),
            "memory_class": item.get("memory_class", metadata.get("memory_class")),
            "score": item.get("score"), "semantic_rank": item.get("semantic_rank", metadata.get("semantic_rank")), "lexical_rank": item.get("lexical_rank", metadata.get("lexical_rank")),
            "fusion_channels": channels,
            "snippet": snippet,
            "files": list(item.get("files", metadata.get("files", [])) or [])[:3],
            "upsert_key": item.get("upsert_key") or metadata.get("upsert_key"),
            "lifecycle": item.get("lifecycle", metadata.get("lifecycle")),
            "has_more": has_more,
        }
        for timestamp in ("updated_at", "observed_at"):
            if item.get(timestamp) is not None or metadata.get(timestamp) is not None:
                projected[timestamp] = item.get(timestamp, metadata.get(timestamp))
        for flag in ("open_temporal_conflict", "possible_conflict"):
            if metadata.get(flag):
                projected[flag] = True
        if evidence := compact_time_evidence(metadata):
            projected["time_evidence"] = evidence
        group = metadata.get("consolidation")
        if (isinstance(group, Mapping) and group.get("reason") == "same_current_content"
                and isinstance(group.get("member_count"), int) and isinstance(group.get("member_ids"), list)):
            projected["consolidation"] = {
                "member_count": group["member_count"],
                "member_ids": group["member_ids"][:5],
                "truncated": group["member_count"] > 5,
            }
        memories.append(projected)
    compact["memories"] = memories
    retrieval = response.get("retrieval") if isinstance(response.get("retrieval"), Mapping) else {}
    compact["retrieval"] = {key: retrieval[key] for key in ("mode", "local_collection", "global_collection", "duration_ms", "returned_by_route") if key in retrieval}
    compact.update(side_effects=response.get("side_effects", {}), detail="compact")
    return compact


def apply_abstain(response: dict, request: Any) -> dict:
    cross_project = response.get("cross_project")
    skipped = cross_project.get("skipped") if isinstance(cross_project, Mapping) else None
    memories = response.get("memories") or []
    skipped_hint = None
    if skipped:
        reasons = sorted({str(item.get("reason") or "error") for item in skipped if isinstance(item, Mapping)})
        skipped_hint = f"Пропущено проектов: {len(skipped)} ({', '.join(reasons) or 'error'})"
        if not memories:
            response["hint"] = skipped_hint
    answerability = response.get("answerability") or {}
    if not getattr(request, "abstain", False) or answerability.get("status") != "none":
        return response
    retrieval = response.get("retrieval") or {}
    plan = retrieval.get("query_plan") or {}
    if plan.get("stages"):
        response["retrieval"] = {
            **retrieval,
            "query_plan": {**plan, "stages": [s for s in plan["stages"] if s.get("name") != "source_ranks"]},
        }
    # Positions refer to facts in the returned page, never the unverified
    # weak-match hints. Do not retain coordinates into a page we just hid.
    signals = answerability.get("signals") or {}
    parts = signals.get("parts")
    visible = dict(signals)
    for key in ("part_evidence", "local_evidence", "supporting_candidate_rank"):
        visible.pop(key, None)
    if isinstance(parts, Mapping) and type(parts.get("total")) is int and 1 <= parts["total"] <= 6:
        total = parts["total"]
        visible["parts"] = {"total": total, "covered": 0, "positions": [None] * total, "status": "unsupported"}
    if visible != signals:
        response["answerability"] = {**answerability, "signals": visible}
    response["memories"] = []
    response["weak_matches"] = [{"id": item.get("id"), "title": item.get("title"), "score": item.get("score")} for item in memories[:5]]
    response["hint"] = skipped_hint or "Ничего уверенно подходящего не найдено"
    return response


def finalize_search_response(response: dict, request: Any) -> dict:
    if "suggested_source" not in response:
        query = getattr(request, "query", None)
        if query is None and isinstance(request, Mapping):
            query = request.get("query")
        if query is None:
            query = response.get("query")
        route = classify_query(str(query or ""))
        response["suggested_source"] = route["suggested_source"]
        if route["suggested_source"] != "memory" and "routing" not in response:
            response["routing"] = {
                "intent": route["intent"],
                "confidence": route["confidence"],
                "reason": route["reason"],
                "tools": list(route.get("tools") or []),
                "hint": route.get("hint", ""),
            }
    detail = getattr(request, "detail", None) or os.getenv("BHM_SEARCH_DETAIL_DEFAULT", "full").strip().lower()
    return compact_search_response(response) if detail == "compact" else response
