"""Bounded title hints for complementary clauses, never a source of proof."""

from __future__ import annotations

import logging
import math
import sqlite3
from collections import Counter
from contextlib import closing

from .retrieval_clauses import _body, _eligible
from .retrieval_parts import split_parts
from .retrieval_recall import clause_overlap, clause_terms
from .retrieval_references import lookup_keys, title_candidates

_LOG = logging.getLogger(__name__)
_COMMON = {
    "api",
    "bhm",
    "memory",
    "blackholememory",
    "project",
    "test",
    "работы",
    "года",
    "http",
}


def _specific(query):
    if not query or len(query) > 512:
        return []
    parts = split_parts(query)
    if len(parts) != 2:
        return []
    left, right = (clause_terms(part) for part in parts)
    return [left - right, right - left]


def clause_hints(service, project, query):
    """Read only active project metadata. Hydration rechecks every candidate."""
    parts = _specific(query)
    repo = getattr(service, "repository", None)
    if (
        not parts
        or not project
        or not callable(getattr(repo, "_read_connection", None))
    ):
        return []
    wanted = set.union(*parts)
    if not 2 <= len(wanted) <= 60:
        return []
    # The cheap substring filter avoids normalizing thousands of unrelated rows.
    needles = tuple(t for t in sorted(wanted - _COMMON) if len(t) >= 4 and t.isascii())
    if not needles:
        return []
    hits = {}
    try:
        with closing(repo._read_connection()) as db:
            for mid, title, slug in db.execute(
                "SELECT memory_id, substr(title,1,400), substr(upsert_key,1,256) "
                "FROM memories INDEXED BY idx_memories_project_lifecycle_time "
                "WHERE project=? AND lifecycle='active' "
                "ORDER BY updated_at DESC,memory_id LIMIT 4096",
                (project,),
            ):
                label = f"{title or ''} {(slug or '').split(':')[-1]}".casefold()
                if any(w in label for w in needles):
                    hits[mid] = clause_terms(label) & wanted
    except sqlite3.OperationalError as exc:
        _LOG.warning(
            "Optional clause-title lookup unavailable (%s)", type(exc).__name__
        )
        return []
    freq = Counter(w for words in hits.values() for w in words)
    selected = {}
    for part in parts:
        scores = {}
        for mid, terms in hits.items():
            shared = clause_overlap(part, terms)
            if (
                len(shared) < 2
                or not (shared - _COMMON)
                or min(freq[w] for w in shared - _COMMON) > max(3, len(hits) // 4)
            ):
                continue
            scores[mid] = sum(
                math.log((len(hits) + 1) / freq[w]) for w in sorted(shared)
            )
        for mid in sorted(scores, key=scores.get, reverse=True)[:2]:
            selected[mid] = None
    return [
        dict(
            id=mid,
            score=0.0,
            metadata=dict(
                source_id=mid,
                project=project,
                retrieval_route="clause_title",
                context_origin="local",
            ),
        )
        for mid in selected
    ]


def find_suggestions(service, project, query):
    """Combine exact and complementary candidates in one bounded read."""
    from .retrieval_measurement_hints import measurement_hints

    wanted = lookup_keys(query, query=True)
    suggested = title_candidates(service, project, wanted, set()) if wanted else []
    known = {hit["id"] for hit in suggested}
    extra = clause_hints(service, project, query)
    suggested.extend(hit for hit in extra if hit["id"] not in known)
    known.update(hit["id"] for hit in extra)
    return suggested + [
        hit for hit in measurement_hints(service, project, query) if hit["id"] not in known
    ]


def admit_hints(query, project, rows, additions):
    """Check the authoritative passage before a title hint can enter review."""
    if not additions or not (parts := _specific(query)):
        return rows
    admitted = []
    for row in additions:
        if not _eligible(row, project) or (row.get("metadata") or {}).get(
            "reviewed_relevance"
        ):
            continue
        words = clause_terms(_body(row))
        if any(
            len(shared := clause_overlap(part, words)) >= 2 and shared - _COMMON
            for part in parts
        ):
            admitted.append(row)
    return rows + admitted[:4]
