"""Find explicit work references in bounded, project-local title metadata.

These are candidates only. Authoritative hydration, filters, and evidence
checks apply independently. Nothing here assigns semantic or model scores.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from contextlib import closing

_LOG = logging.getLogger(__name__)
_REF = re.compile(
    r"(?<![\w.-])(?:[a-z][a-z0-9]{1,14}(?:-[a-z]{2,14}){0,2}-\d{1,8}(?:\.\d{1,6}){0,3}"
    r"|[a-z]{1,8}\d{1,6}(?:\.\d{1,6}){1,3})(?![\w-]|\.\w)",
    re.I,
)
_APPENDIX = re.compile(
    r"(?im)^[ \t]*(?:questions|вопросы|синонимы|synonyms|keywords|ключевые слова|aliases|tags|теги)\s*:"
)


def references(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(m[0].lower() for m in _REF.finditer(text)))


class ReferenceReader:
    """Optional read capability of the SQLite repository."""

    def find_title_references(self, project: str, wanted: tuple[str, ...]) -> list[str]:
        if not project or not 1 <= len(wanted) <= 4:
            return []
        # Bound the inner query before applying substring tests. No revision
        # bodies, projected payloads, unindexed fallback, or schema changes.
        predicates = " OR ".join("instr(lower(title), ?) > 0" for _ in wanted)
        sql = (
            "SELECT memory_id, title FROM ("
            "SELECT memory_id, substr(title,1,400) AS title FROM memories "
            "INDEXED BY idx_memories_project_lifecycle_time "
            "WHERE project=? AND lifecycle='active' "
            "ORDER BY updated_at DESC, memory_id LIMIT 4096"
            f") WHERE {predicates} LIMIT 128"
        )
        matches = {key: [] for key in wanted}
        try:
            with closing(self._read_connection()) as db:
                for mid, title in db.execute(sql, (project, *wanted)):
                    for key in references(title):
                        if key in matches and len(matches[key]) < 4:
                            matches[key].append(mid)
        except sqlite3.OperationalError as exc:
            _LOG.warning("Optional title lookup unavailable (%s)", type(exc).__name__)
            return []
        return list(dict.fromkeys(mid for group in matches.values() for mid in group))


def title_candidates(service, project, wanted, present):
    lookup = getattr(
        getattr(service, "repository", None), "find_title_references", None
    )
    if not callable(lookup):
        return []
    return [
        {
            "id": mid,
            "score": 0.0,
            "metadata": {
                "source_id": mid,
                "project": project,
                "retrieval_route": "title_reference",
                "context_origin": "local",
            },
        }
        for mid in lookup(project, wanted)
        if mid not in present
    ]


def reserve_references(query, project, rows, additions):
    """Expose each distinct subject to the same full-query scoring call."""
    wanted = references(query) if len(query) <= 512 else ()
    if not 1 <= len(wanted) <= 4:
        return rows
    from .retrieval_recall import concepts
    from .retrieval_counters import counter_request
    from .retrieval_parts import split_parts
    from .retrieval_readings import check_span

    slots, pools = [], {key: [] for key in wanted}
    topics = concepts(query) - set(wanted)
    numeric = counter_request(query) and not split_parts(query)
    combined = rows + additions
    for i, row in enumerate(combined):
        meta = row.get("metadata") or {}
        if (row.get("project") or meta.get("project")) != project:
            continue
        if (
            any(
                meta.get(k) or row.get(k)
                for k in (
                    "reviewed_relevance",
                    "no_direct_answer",
                    "possible_conflict",
                    "open_temporal_conflict",
                )
            )
            or meta.get("llm_rerank_score") is not None
        ):
            continue
        slots.append(i)
        text = str(row.get("content") or row.get("memory") or "")[:6000]
        body = _APPENDIX.split(text, maxsplit=1)[0]
        found = set(references(body)) & set(wanted)
        if not found:
            continue
        lead = set(references(body[:260]))
        reading = numeric and check_span(query, text) is not None
        if numeric and not reading and i >= len(rows):
            continue
        common = len(topics & concepts(body))
        for key in found:
            pools[key].append((reading, key in lead, len(found), common, -i))
    picks = []
    ordered = [sorted(group, reverse=True) for group in pools.values()]
    for depth in (0, 1):
        for group in ordered:
            if len(group) > depth and -group[depth][-1] not in picks:
                picks.append(-group[depth][-1])
    if not picks:
        return rows
    # Do not keep title-only suggestions or move a foreign project's slots.
    slots = [i for i in slots if i < len(rows) or i in picks]
    original = [i for i in slots if i < len(rows) and i not in picks]
    order = iter(
        picks[: len(wanted)] + original[:2] + picks[len(wanted) :] + original[2:]
    )
    result = rows.copy()
    for i in slots:
        row = combined[next(order)]
        if i < len(rows):
            result[i] = row
        else:
            result.append(row)
    return result
