"""Use past sources only for independently attested parts of a mixed question."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import datetime, timezone

from .retrieval_corroboration import missing_subjects
from .retrieval_language import _concepts, _words
from .retrieval_parts import _coverage, _source, split_parts
from .retrieval_policy import _unscored, evaluate, explicit_scope
from .retrieval_supporting import _flag


def _cited(parts, rows):
    """Keep the original page coordinates, excluding unverified text and headings."""
    for pos, coverage in enumerate(_coverage(parts, rows)):
        if _flag(rows[pos], "reviewed_relevance"):
            continue
        for index, (start, end) in coverage.items():
            quote = _source(rows[pos])[start:end]
            added = (
                _concepts(_words(quote)).keys() - _concepts(_words(parts[index])).keys()
            )
            if added and not missing_subjects(parts[index], [{"content": quote}]):
                yield index, pos


def _combine(primary, extra, prefix, limit):
    hits, total = primary
    page = [*hits[:prefix], *extra, *hits[prefix:]][:limit]
    count = max(total, len(hits)) + len(extra)
    if not hasattr(primary, "contour_trace"):
        return page, count
    trace = dict(primary.contour_trace or {})
    # Source ranks describe the original query only. Appended documents
    # came from a different query, so those coordinates cannot be reused.
    trace.pop("source_ranks", None)
    return replace(primary, hits=page, total=count, contour_trace=trace)


async def mixed_history(deps, request, project, kwargs, started, primary):
    from .retrieval_history_retry import (
        _TOTAL_SECONDS,
        _failed,
        _safe_page,
        retry_intent,
    )

    if (
        not hasattr(request, "model_copy")
        or explicit_scope(request)
        or request.offset
        or not 2 <= request.limit <= 20
    ):
        return primary, None
    parts = split_parts(request.query)
    if not parts or len(request.query) > 512:
        return primary, None
    past = {
        i
        for i, part in enumerate(parts)
        if retry_intent(request.model_copy(update={"query": part}))
    }
    if not past or len(past) == len(parts):
        return primary, None
    hits, _ = primary
    now = datetime.now(timezone.utc)
    rows = [deps.serialize_vector_hit(hit) for hit in hits]
    if not rows or not _safe_page(rows, project, now):
        return primary, None
    limit = min(7, request.limit)
    covered = {index for index, _ in _cited(parts, rows[:limit])}
    missing = set(range(len(parts))) - covered
    # An unconfirmed current answer cannot be supplied by an old source.
    if not missing or not missing <= past or len(missing) > 3:
        return primary, None
    room = limit - len(missing)
    if not covered <= {index for index, _ in _cited(parts, rows[:room])}:
        return primary, None
    attempt = time.perf_counter()
    remaining = min(8.0, _TOTAL_SECONDS - (attempt - started))
    if remaining < 1:
        return primary, {"status": "budget", "duration_ms": 0}
    scoped = dict(
        kwargs,
        include_historical=True,
        include_global=False,
        include_graph_expansion=False,
        include_rerank=False,
        limit=7,
        offset=0,
    )
    requested = sorted(missing)

    async def lookup(index):
        return await deps.federated_search(parts[index], project, **scoped)

    def receipt(status):
        return {
            "status": status,
            "duration_ms": round((time.perf_counter() - attempt) * 1000),
        }

    try:
        async with asyncio.timeout(remaining):
            outcomes = await asyncio.gather(
                *(lookup(i) for i in requested), return_exceptions=True
            )
        added = []
        seen = {row.get("id") for row in rows}
        for index, outcome in zip(requested, outcomes, strict=True):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, Exception) or _failed(outcome):
                return primary, receipt("degraded")
            candidates, _ = outcome
            docs = [deps.serialize_vector_hit(hit) for hit in candidates]
            if not _safe_page(docs, project, now):
                return primary, receipt("unchanged")
            pos = next(
                (
                    p
                    for i, p in _cited(parts, docs)
                    if i == index and docs[p].get("id") and docs[p]["id"] not in seen
                ),
                None,
            )
            if pos is None:
                return primary, receipt("unchanged")
            seen.add(docs[pos]["id"])
            added.append(_unscored(candidates[pos]))
        prefix = min(room, len(hits))
        combined = _combine(primary, added, prefix, request.limit)
        page, _ = combined
        visible = [deps.serialize_vector_hit(hit) for hit in page]
        decision = evaluate(request, visible)
        detail = decision["signals"].get("parts", {})
        if decision["status"] == "none" or detail.get("status") != "complete":
            return primary, receipt("unchanged")
        accepted = set(_cited(parts, visible[:limit]))
        positions = detail["positions"]
        if any((i, pos - 1) not in accepted for i, pos in enumerate(positions)):
            return primary, receipt("unchanged")
        if any(positions[i] != prefix + n for n, i in enumerate(requested, 1)):
            return primary, receipt("unchanged")
        if any(positions[i] > prefix for i in covered):
            return primary, receipt("unchanged")
        info = {
            **receipt("selected_parts"),
            "historical_parts": [i + 1 for i in requested],
        }
        # Inserted history does not consume positions in the current stream.
        _, total = primary
        consumed = len(page) - len(added)
        if total > consumed:
            info["continuation"] = {
                "history_scope": "current",
                "offset": consumed,
                "project": project,
            }
        return combined, info
    except TimeoutError:
        return primary, receipt("timeout")
    except Exception:
        return primary, receipt("error")
