"""Use distinctive measurements to recover records for review, never as grades."""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime, timezone

from .retrieval_clause_sources import identity, usable
from .retrieval_corroboration import missing_identifiers
from .retrieval_parts import split_parts
from .retrieval_recall import clause_overlap, clause_terms
from .retrieval_references import _current_matches, revisions
from .retrieval_review_slots import _record
from .retrieval_supporting import _number

_LOG = logging.getLogger(__name__)
_NUMBER = re.compile(
    r"(?<![\w.,+-])(?P<number>\d{1,3},\d{3}|\d{1,6}\.\d{1,6}|\d{3,7})"
    r"(?![.,]\d|-\d)(?:[ \t]*(?P<unit>%|(?:ms|мс|s|сек|seconds?|секунд[аыу]?)\b)|\b)",
    re.I,
)
_SENTENCE = re.compile(r"[;!?\r\n]+|(?<!\d)\.(?=\s)|\.(?!\d)")
_COMMON = {"bhm", "api", "http", "test", "pass", "full", "check", "verify"}


def _key(match):
    unit = (match["unit"] or "").casefold()
    if unit in {"мс", "ms"}:
        unit = "ms"
    elif unit and unit != "%":
        unit = "s"
    return match["number"], unit


def _values(text):
    return {
        _key(m)
        for m in _NUMBER.finditer(text)
        if m["unit"] or not re.fullmatch(r"(?:19|20)\d{2}", m["number"])
    }


def _requested(query):
    if not 16 <= len(query) <= 512 or not _NUMBER.search(query):
        return []
    parts = split_parts(query) or [query]
    if len(parts) > 2:
        return []
    result = []
    for part in parts:
        values = _values(part)
        if not values:
            continue
        # In English counts a comma can group thousands. Never silently
        # convert decimal commas in measurements or Russian-language text.
        if not re.search("[а-яё]", part, re.I):
            values |= {(n.replace(",", ""), u) for n, u in values if not u and "," in n}
        result.append((values, clause_terms(_NUMBER.sub(" ", part)), part))
    return result


def measurement_hints(service, project, query):
    """Fetch IDs only. Apply the same active-revision cap and deadline as references."""
    repo = getattr(service, "repository", None)
    if not project or not callable(getattr(repo, "_read_connection", None)):
        return []
    tokens = sorted({v for values, _, _ in _requested(query) for v, _unit in values})
    if not 1 <= len(tokens) <= 4:
        return []
    try:
        ids = _current_matches(repo, project, tokens)
    except sqlite3.OperationalError as exc:
        _LOG.warning("Optional measurement lookup unavailable (%s)", type(exc).__name__)
        return []
    if len(set(ids)) > 48:
        return []
    return [
        dict(
            id=mid,
            score=0.0,
            metadata=dict(
                source_id=mid,
                project=project,
                retrieval_route="measurement",
                context_origin="local",
            ),
        )
        for mid in sorted(set(ids))
    ]


def _choices(query, project, rows):
    requested = _requested(query)
    if not project or not requested:
        return []
    now = datetime.now(timezone.utc)
    best = [None] * len(requested)
    for pos, row in enumerate(rows[:160]):
        if (
            not identity(row)
            or not usable(row, project, now)
            or _number(row, "llm_rerank_score") is not None
        ):
            continue
        _, _, body = _record(row, include_title=False)
        # A nearby topic must corroborate the value in the same fact.
        for line in _SENTENCE.split(body, maxsplit=80)[:80]:
            for match in _NUMBER.finditer(line):
                value = _key(match)
                for j, (values, terms, part) in enumerate(requested):
                    if value not in values:
                        continue
                    window = line[max(0, match.start() - 160) : match.end() + 160]
                    shared = clause_overlap(
                        terms, clause_terms(_NUMBER.sub(" ", window))
                    )
                    if len(shared) < 2 or not shared - _COMMON:
                        continue
                    if missing_identifiers(part, [{"content": body}]) or not set(
                        revisions(part, query=True)
                    ).issubset(revisions(body)):
                        continue
                    score = (len(values & _values(window)), len(shared), -pos)
                    if best[j] is None or score > best[j]:
                        best[j] = score
    return list(dict.fromkeys(-s[-1] for s in best if s is not None))


def admit_measurements(query, project, additions):
    """Validate hydrated rows before allowing any new measurement candidate."""
    return [additions[i] for i in _choices(query, project, additions)]


def reserve_measurements(query, project, rows):
    """Preserve leaders and foreign slots, moving at most one record per part."""
    if len(rows) < 7 or any(
        (r.get("metadata") or {}).get("reviewed_relevance") for r in rows[:3]
    ):
        return rows
    picks = [i for i in _choices(query, project, rows) if i >= 6]
    if not picks:
        return rows
    now = datetime.now(timezone.utc)
    slots = [
        i
        for i, row in enumerate(rows[:160])
        if i >= 6
        and usable(row, project, now)
        and _number(row, "llm_rerank_score") is None
    ]
    order = picks + [i for i in slots if i not in picks]
    result = rows.copy()
    for dest, src in zip(slots, order, strict=True):
        result[dest] = rows[src]
    return result
