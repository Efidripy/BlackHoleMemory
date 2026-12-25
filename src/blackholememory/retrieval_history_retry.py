"""One bounded, project-local second look for ambiguous work-record questions."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone

from .retrieval_event_intent import (
    _INSTRUCTION,
    _NAME,
    _NON_PAST,
    _PAST,
    _completed_predicate,
    future_date,
    recorded_outcome,
)
from .retrieval_language import _concepts, _words
from .retrieval_parts import _BOUNDARY, _passage, _source, question_body, split_parts
from .retrieval_policy import (
    _ACTION,
    _EVENT,
    _FUTURE_REQUEST,
    _PAST_RESULT,
    _PRESENT,
    evaluate,
    explicit_scope,
)
from .retrieval_record_time import record_time
from .retrieval_references import lookup_keys
from .retrieval_session_passages import session_passage
from .retrieval_supporting import _flag, _value

_TOTAL_SECONDS = 22.0
_EVIDENCE_LIMIT = 7
_OPERATE = re.compile(
    r"\b(?:how to|how (?:can|do|should) (?:we|i)|can (?:you|i|we)|please|"
    r"should|would|will|live status|still|today|как (?:мне |нам |можно )?[а-я]+ть(?:ся)?|"
    r"установи(?:ть|те)?|настроить|покажи|запусти|буд(?:ет|ут|ем|у|ете)|следует|предстоит|стоит ли|"
    r"состояни[ея]|по-прежнему|последн\w*|действует ли)\b"
)
_ACTIVE = re.compile(
    r"\b(?:статус|существует|хранится|хранятся|применяется|запускается|"
    r"делать|проверить|устанавливать|есть|на данный момент|до сих пор|"
    r"планиру\w+|в дальнейшем|в будущем|следующ\w+|future|next|planned|"
    r"status|presently|as of now|runs|works|uses|supports|owns|happens|"
    r"отвечает|леж(?:ит|ат)|наход(?:ит|ят)ся|висит|содержит)\b"
)
_PAST_WORK = re.compile(
    r"\b(?:(?:[а-я]{2,}(?:ивал|ывал|ировал|дил)|запускал|хранил|замерил|измерил|сверил|"
    r"развернул|обновил|собрал|проверил|протестировал|сохранил)[аои]?(?:ся|сь)?|"
    r"succeeded|broke|crashed|timed out|recovered|protected|preserved|observed|"
    r"adopted|documented|specified)\b"
)
_MODIFIER = re.compile(
    r"\b(which|what|how many|the|of|about|for|all|any) (?:[a-z]+ly )?[a-z]+ed "
    r"(?!(?:after|before|during|on|in|at|with|under|for|when|by|because|from|without)\b)(?=[a-z])"
)


def _past_clause(part: str) -> bool:
    # A filename, quoted label or attributive participle is not a predicate.
    wording = _MODIFIER.sub(r"\1 ", _NAME.sub(" ", question_body(part)))
    if not (_EVENT.search(wording) or re.match(r"^(?:was|were|did)\b", wording)):
        return False
    return bool(
        _ACTION.search(wording)
        or _PAST.search(wording)
        or _PAST_WORK.search(wording)
        or _PAST_RESULT.search(wording)
        or _completed_predicate(wording)
        or recorded_outcome(part)
    )


def retry_intent(request) -> bool:
    if (
        explicit_scope(request)
        or not hasattr(request, "model_copy")
        or request.offset
        or not 1 <= request.limit <= 20
        or len(request.query) > 512
    ):
        return False
    raw = request.query.casefold().replace("ё", "е")
    text = " ".join(raw.split())
    # A retrospective modal with a work reference describes an earlier
    # requirement. "What could I do?" remains an operational request.
    if (
        not _BOUNDARY.search(raw.strip().rstrip("?;"))
        and re.search(r"\b(?:could|might)\b[^?;.!]{0,60}\bhave (?:needed|required|done)\b", text)
        and re.search(r"\b(?:after|during|before)\b", text)
        and lookup_keys(text, query=True)
        and not any(p.search(text) for p in (_PRESENT, _FUTURE_REQUEST, _OPERATE, _ACTIVE))
        and not future_date(text)
    ):
        return True
    if not (_EVENT.search(text) or re.match(r"^(?:was|were|did)\b", text)) or any(
        p.search(text)
        for p in (_PRESENT, _FUTURE_REQUEST, _OPERATE, _ACTIVE, _NON_PAST, _INSTRUCTION)
    ):
        return False
    if future_date(text):
        return False
    # A task identifier in one clause cannot opt a different question into
    # history. An ambiguous split is not permission to treat it as one event.
    parts = split_parts(raw)
    if parts:
        return all(_past_clause(part) for part in parts)
    body = question_body(raw.strip().rstrip("?;"))
    if _BOUNDARY.search(body):
        return False
    return _past_clause(" ".join(body.split()))


def _failed(outcome):
    trace = getattr(outcome, "contour_trace", None) or {}
    return any(
        c.get("status") in ("failed", "timed_out") for c in trace.get("contours", [])
    )


def _safe_page(records, project, now):
    return all(
        row.get("project") == project
        and (row.get("metadata") or {}).get("project", project) == project
        and all(
            layer.get("lifecycle") in (None, "active", "validated") and not layer.get("archived_at")
            for layer in (row, row.get("metadata") or {})
        )
        and record_time(row, now=now) not in ("future", "expired", "conflict")
        for row in records
    )


def _part_spans(records, result):
    """Only citations visible in the bounded reader can support a retry."""
    for proof in result["signals"].get("part_evidence", []):
        pos = proof["position"]
        if not 1 <= pos <= min(len(records), _EVIDENCE_LIMIT):
            continue
        row = records[pos - 1]
        if not _flag(row, "reviewed_relevance"):
            yield proof["part"], _source(row)[proof["start"] : proof["end"]]


def _support(query, records, result):
    keys = set(lookup_keys(query, query=True))
    matched, spans, grade = set(), 0, 0
    for row in records[:3]:
        score = _value(row, "llm_rerank_score")
        if (
            _flag(row, "reviewed_relevance")
            or score is not None
            and (type(score) not in (int, float) or not 4 < score <= 10)
        ):
            continue
        body = _passage(row)
        if not body:
            continue
        found = keys.intersection(lookup_keys(body))
        if keys and not found:
            continue
        matched.update(found)
        spans += int(bool(session_passage(query, row)))
        grade = max(grade, score or 0)
    # A longer page can supply missing subjects, but only through the actual
    # clause citations. Never import incidental mentions or grades from its tail.
    if keys - matched:
        for _, span in _part_spans(records, result):
            matched.update(keys.intersection(lookup_keys(span)))
    return matched, spans, grade


def _gained_parts(query, after, first, second):
    """Keep every supported clause and require new information in a cited span."""
    original = first["signals"]["parts"]["positions"]
    previous = {
        i for i, pos in enumerate(original, 1) if pos and pos <= _EVIDENCE_LIMIT
    }
    parts = split_parts(query)
    supported = set()
    for i, span in _part_spans(after, second):
        # A heading such as "Beacon logs" does not answer "where were Beacon
        # logs stored?" even when the ordinary matcher accepts the overlap.
        if _concepts(_words(span)).keys() - _concepts(_words(parts[i - 1])).keys():
            supported.add(i)
    return previous < supported


def _improved(query, baseline, after, first, second):
    if second.get("status") not in ("weak", "confident"):
        return False
    old, spans, _ = baseline
    new, more, score = _support(query, after, second)
    keys = set(lookup_keys(query, query=True))
    if not old <= new or (keys and not new):
        return False
    if first["reason"] == "missing_named_subjects" and not keys <= new:
        return False

    if first["signals"].get("parts"):
        return _gained_parts(query, after, first, second)
    local = second["signals"].get("local_evidence")
    return (
        more > spans
        or bool(local and not first["signals"].get("local_evidence"))
        or (old < new and score >= 7)
    )


async def search_with_history(deps, request, project, kwargs, started):
    primary = await deps.federated_search(request.query, project, **kwargs)
    if not project or project == "*" or _failed(primary):
        return primary, None
    if not retry_intent(request):
        from .retrieval_mixed_history import mixed_history

        return await mixed_history(deps, request, project, kwargs, started, primary)
    hits, _ = primary
    before = [deps.serialize_vector_hit(row) for row in hits]
    now = datetime.now(timezone.utc)
    if not _safe_page(before, project, now):
        return primary, None
    first = evaluate(request, before)
    parts = first["signals"].get("parts")
    if first["status"] == "confident" or (
        parts
        and parts["status"] == "complete"
        and max(parts["positions"]) <= _EVIDENCE_LIMIT
    ):
        return primary, None
    baseline = _support(request.query, before, first)
    keys, spans, grade = baseline
    wanted = set(lookup_keys(request.query, query=True))
    if (
        first["status"] != "none"
        and wanted <= keys
        and (spans or first["signals"].get("local_evidence") or (wanted and grade >= 8))
        and not parts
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
            elif after and _safe_page(after, project, now):
                extended = request.model_copy(
                    update={"history_scope": "all", "include_historical": True}
                )
                if _improved(
                    request.query, baseline, after, first, evaluate(extended, after)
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
