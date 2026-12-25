"""One bounded, project-local second look for ambiguous work-record questions."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone

from .retrieval_evidence import strip_questions
from .retrieval_policy import (
    _ACTION,
    _EVENT,
    _FUTURE_REQUEST,
    _PAST_RESULT,
    _PAST_VERB,
    _PRESENT,
    _PRESENT_ACTION,
    evaluate,
    explicit_scope,
)
from .retrieval_record_time import record_time
from .retrieval_references import lookup_keys
from .retrieval_session_passages import session_passage

_TOTAL_SECONDS = 22.0
_OPERATE = re.compile(
    r"\b(?:how to|how (?:can|do|should) (?:we|i)|can (?:you|i|we)|please|"
    r"should|would|will|live status|still|today|как (?:мне |нам |можно )?[а-я]+ть(?:ся)?|"
    r"установи\w*|настроить|покажи|запусти|будет|будут|следует|предстоит|стоит ли|"
    r"состояни[ея]|по-прежнему|последн\w*|действует ли)\b"
)
_WORK = re.compile(
    r"\b(?:после|при (?:сверке|проверке|инвентаризации)|по итогам|after|during|"
    r"specified|preserved|observed|adopted|documented|recorded)\b"
)
_ACTIVE = re.compile(
    r"\b(?:is|are|can|do|does|статус|работает|используется|показывает|"
    r"возвращает|действует|остается|делать|проверить|устанавливать|"
    r"доступ(?:ен|на|но|ны)|qualif(?:y|ies))\b"
)
_TASK = re.compile(r"(?:[a-z]{2,12}-\d+(?:\.\d+)*[a-z]?|[a-z]\d+(?:\.\d+)+)")


def retry_intent(request) -> bool:
    if (
        explicit_scope(request)
        or not hasattr(request, "model_copy")
        or request.offset
        or not 1 <= request.limit <= 20
        or len(request.query) > 512
    ):
        return False
    text = " ".join(request.query.casefold().replace("ё", "е").split())
    if not _EVENT.search(text) or any(
        p.search(text) for p in (_PRESENT, _FUTURE_REQUEST, _OPERATE, _ACTIVE)
    ):
        return False
    past = any(p.search(text) for p in (_ACTION, _PAST_RESULT, _PAST_VERB))
    task = any(_TASK.fullmatch(k) for k in lookup_keys(text, query=True))
    return bool(
        (task and past)
        or (_WORK.search(text) and (past or task and not _PRESENT_ACTION.search(text)))
    )


def _failed(outcome):
    trace = getattr(outcome, "contour_trace", None) or {}
    return any(
        c.get("status") in ("failed", "timed_out") for c in trace.get("contours", [])
    )


def _support(query, records, now):
    keys = set(lookup_keys(query, query=True))
    matched, spans, grade = set(), 0, 0
    for row in records[:3]:
        meta = row.get("metadata") or {}
        score = meta.get("llm_rerank_score")
        if (
            meta.get("no_direct_answer")
            or meta.get("reviewed_relevance")
            or record_time(row, now=now) in ("future", "expired", "conflict")
            or score is not None
            and (type(score) not in (int, float) or not 4 < score <= 10)
        ):
            continue
        body = strip_questions(row.get("content") or row.get("memory") or "")
        found = keys.intersection(lookup_keys(body))
        if keys and not found:
            continue
        matched.update(found)
        spans += int(bool(session_passage(query, row)))
        grade = max(grade, score or 0)
    return matched, spans, grade


def _improved(query, before, after, first, second, now):
    if second.get("status") not in ("weak", "confident"):
        return False
    old, spans, grade = _support(query, before, now)
    new, more, score = _support(query, after, now)
    keys = set(lookup_keys(query, query=True))
    if not old <= new or (keys and not new):
        return False
    if first["reason"] == "missing_named_subjects" and not keys <= new:
        return False

    def covered(result):
        parts = (result.get("signals") or {}).get("parts") or {}
        return {i for i, pos in enumerate(parts.get("positions", [])) if pos}

    if not covered(first) <= covered(second):
        return False
    if not (
        score >= 7
        or (new and (more or second.get("signals", {}).get("local_evidence")))
    ):
        return False
    return (
        old < new
        or covered(first) < covered(second)
        or first["status"] == "none"
        or (more > spans and score > grade)
        or score >= grade + 2
    )


async def search_with_history(deps, request, project, kwargs, started):
    primary = await deps.federated_search(request.query, project, **kwargs)
    if not retry_intent(request) or _failed(primary):
        return primary, None
    hits, _ = primary
    before = [deps.serialize_vector_hit(row) for row in hits]
    now = datetime.now(timezone.utc)
    first = evaluate(request, before)
    if first["status"] == "confident" or any(
        record_time(row, now=now) == "conflict" for row in before
    ):
        return primary, None
    keys, spans, grade = _support(request.query, before, now)
    wanted = set(lookup_keys(request.query, query=True))
    if (
        first["status"] != "none"
        and wanted <= keys
        and (spans or grade >= 8)
        and (first.get("signals", {}).get("parts") or {}).get("status")
        not in ("partial", "unsupported")
    ):
        return primary, None
    attempt = time.perf_counter()
    remaining = _TOTAL_SECONDS - (attempt - started)
    if remaining < 1:
        return primary, {"status": "budget", "duration_ms": 0}
    scoped = {
        **kwargs,
        "include_historical": True,
        "include_global": False,
        "include_graph_expansion": False,
    }
    status = "unchanged"
    try:
        async with asyncio.timeout(remaining):
            candidate = await deps.federated_search(request.query, project, **scoped)
            hits, _ = candidate
            after = [deps.serialize_vector_hit(row) for row in hits]
            if _failed(candidate):
                status = "degraded"
            elif (
                after
                and all(row.get("project") == project for row in after)
                and not any(
                    record_time(row, now=now) in ("conflict", "expired", "future")
                    for row in after
                )
            ):
                extended = request.model_copy(
                    update={"history_scope": "all", "include_historical": True}
                )
                if _improved(
                    request.query, before, after, first, evaluate(extended, after), now
                ):
                    primary, status = candidate, "selected"
    except TimeoutError:
        status = "timeout"
    except Exception:
        # A failed optional lookup must never discard the authorized primary page.
        status = "error"
    return primary, {
        "status": status,
        "duration_ms": round((time.perf_counter() - attempt) * 1000),
    }
