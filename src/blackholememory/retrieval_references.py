"""Find explicit work references in bounded, project-local metadata.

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
    r"|[a-z]{1,8}\d{1,6}(?:-[a-z]{1,8})?(?:\.\d{1,6}){1,3})"
    r"[a-z]{0,2}(?:-[a-z][a-z0-9]{0,31}){0,4}(?![\w+-]|\.\w)",
    re.I,
)
_APPENDIX = re.compile(
    r"(?im)^[ \t]*(?:questions|вопросы|синонимы|synonyms|keywords|ключевые слова|aliases|tags|теги)\s*:"
)
_TASK_TITLE = re.compile(
    r"(?im)^[ \t]*(?:title|(?:conversation_notes:[ \t]+)?task_id):[ \t]+(?:task[ \t]+)?"
    r"([a-z]{2,12}-\d{1,8}(?:\.\d{1,6}){0,3}[a-z]?)"
    r"(?:-[a-z]{3,32}){2,10}(?:-\d{8})?[ \t]*\r?$"
)
_ENDPOINTS = re.compile(
    r"(?<![\w.-])(?P<prefix>[a-z]{2,12}-)(?P<first>\d{1,8})-(?P=prefix)(?P<last>\d{1,8})(?![\w+-]|\.\w)",
    re.I,
)
_ENUMERATION = re.compile(
    r"(?<![\w.-])([a-z]{2,12}-)(\d{1,8}(?:/\d{1,8}){1,7})(?![\w+/-]|\.\w)", re.I
)
_PHASE_TITLE = re.compile(
    r"(?im)^title:[ \t]+([a-z]{1,6}\d{1,6}(?:\.\d{1,6}){1,3})-"
    r"([a-z]{2,8})(\d{1,8})(?:-[a-z]{2,32}){2,10}[ \t]*\r?$"
)
_PRODUCT_VERSION = re.compile(
    r"(?<![\w.-])([a-z][a-z0-9]{1,24}-v\d{1,5})(?![\w+-]|\.\w)", re.I
)
_DATED_RELEASE_TITLE = re.compile(
    r"(?im)^title:[ \t]+([a-z][a-z0-9]{1,24}-v\d{1,5})(?:-[a-z]{2,32}){2,10}-(\d{8})(?=\s|$)"
)


def release_labels(text: str) -> set[str]:
    """Keep product and major version together, including dated task titles."""
    labels = {s.lower() for s in _PRODUCT_VERSION.findall(text)}
    if "hybrid session record:" in text[:512].lower():
        labels.update(label.lower() for label, _ in _DATED_RELEASE_TITLE.findall(text))
    return labels


def references(text: str) -> tuple[str, ...]:
    keys = dict.fromkeys(m[0].lower() for m in _REF.finditer(text))
    # Machine-generated task titles use a trailing descriptive slug.
    # Never strip suffixes from free text or ordinary named release tags.
    if "hybrid session record:" in text[:512].lower():
        keys.update(dict.fromkeys(name.lower() for name in _TASK_TITLE.findall(text)))
        # A generated phase prefix is credible only with the full work
        # reference repeated separately in the record.
        for phase, prefix, number in _PHASE_TITLE.findall(text):
            if f"{prefix.lower()}-{number}" in keys:
                keys[phase.lower()] = None
    # A range supplies its explicit endpoints only. Do not invent the
    # intermediate items, expand dates or interpret a bare ratio as a task.
    for pair in _ENDPOINTS.finditer(text):
        prefix = pair["prefix"].lower()
        keys[prefix + pair["first"]] = keys[prefix + pair["last"]] = None
    for prefix, suffixes in _ENUMERATION.findall(text):
        keys.update(dict.fromkeys(prefix.lower() + n for n in suffixes.split("/")))
    return tuple(keys)


_REVISION = re.compile(r"(?<!\w)[a-f0-9]{7,40}(?!\w)", re.I)
_REVISION_CONTEXT = re.compile(
    r"\b(?:commit|revision|sha|коммит\w*|ревизи\w*|изменени\w*|х[эе]ш\w*)\b|\bв\s+(?=[a-f]{7,40}\b)",
    re.I,
)


def revisions(text: str, *, query: bool = False) -> tuple[str, ...]:
    """An all-letter abbreviation needs explicit Git context in a query."""
    contextual = not query or _REVISION_CONTEXT.search(text)
    return tuple(
        dict.fromkeys(
            word.lower()
            for word in _REVISION.findall(text)
            if not word.isdecimal() and (contextual or not word.isalpha())
        )
    )


def lookup_keys(text: str, *, query: bool = False) -> tuple[str, ...]:
    keys = references(text) + revisions(text, query=query)
    if "-v" in text.lower():
        keys += tuple(sorted(release_labels(text)))
    if re.search(r"\b\d{4}\b", text):
        from .retrieval_time import _dates, _NAMED_DAY, _normalize_day

        days = _dates(_NAMED_DAY.sub(_normalize_day, text.casefold()))
        keys += tuple(day.isoformat() for day in days)
    if "hybrid session record:" in text[:512].lower():
        from .retrieval_time import _dates

        for _, day in _DATED_RELEASE_TITLE.findall(text):
            keys += tuple(
                d.isoformat() for d in _dates(f"{day[:4]}-{day[4:6]}-{day[6:]}")
            )
    return tuple(dict.fromkeys(keys))


def _slug_forms(key: str) -> tuple[str, ...]:
    """Some generated metadata omits the separator before the issue number."""
    alternate = re.sub(
        r"^([a-z]{2,12})-(?=\d)|^([a-z]+\d+-[a-z]+)\.(?=\d)", r"\1\2", key
    )
    return (key,) if alternate == key else (key, alternate)


class ReferenceReader:
    """Optional read capability of the SQLite repository."""

    def find_title_references(self, project: str, wanted: tuple[str, ...]) -> list[str]:
        if not project or not 1 <= len(wanted) <= 4:
            return []
        # Bound the inner query before applying substring tests. No revision
        # bodies, projected payloads, unindexed fallback, or schema changes.
        forms = {key: _slug_forms(key) for key in wanted}
        needles = tuple(
            dict.fromkeys(v for variants in forms.values() for v in variants)
        )
        patterns = {
            key: re.compile(
                r"(?<![\w.])(?:" + "|".join(map(re.escape, variants)) + r")(?![\w.])"
            )
            for key, variants in forms.items()
        }
        predicates = " OR ".join(
            "instr(lower(title || ' ' || slug), ?) > 0" for _ in needles
        )
        sql = (
            "SELECT memory_id, title, slug FROM ("
            "SELECT memory_id, substr(coalesce(title,''),1,400) AS title, {slug} AS slug FROM memories "
            "INDEXED BY idx_memories_project_lifecycle_time "
            "WHERE project=? AND lifecycle='active' "
            "ORDER BY updated_at DESC, memory_id LIMIT 4096"
            f") WHERE {predicates} LIMIT 128"
        )
        matches = {key: [] for key in wanted}
        try:
            with closing(self._read_connection()) as db:
                slug = "''"
                if any(
                    c[1] == "upsert_key"
                    for c in db.execute("PRAGMA table_info(memories)")
                ):
                    slug = "substr(coalesce(upsert_key,''),1,256)"
                for mid, title, key_text in db.execute(
                    sql.format(slug=slug), (project, *needles)
                ):
                    exact = lookup_keys(title)
                    for key in wanted:
                        # A key may have a trailing slug. Only the hydrated
                        # body can establish the actual token boundary.
                        if (
                            key in exact or patterns[key].search(key_text.lower())
                        ) and len(matches[key]) < 12:
                            matches[key].append(mid)
        except sqlite3.OperationalError as exc:
            _LOG.warning("Optional title lookup unavailable (%s)", type(exc).__name__)
            return []
        return list(dict.fromkeys(mid for group in matches.values() for mid in group))


def title_candidates(service, project, wanted, present):
    repo = getattr(service, "repository", None)
    lookup = getattr(repo, "find_title_references", None)
    if not callable(lookup) or not project or not 1 <= len(wanted) <= 4:
        return []
    ids = list(lookup(project, wanted))
    commits = [key for key in wanted if _REVISION.fullmatch(key)]
    # A decision number may occur only in the body of the current revision.
    # Reuse the same bounded lookup as Git references, never older revisions.
    token = commits[0] if len(commits) == 1 else None
    if not ids and len(wanted) == 1 and _REF.fullmatch(wanted[0]):
        token = wanted[0]
    if token and callable(getattr(repo, "_read_connection", None)):
        from .sqlite_exact_search import _lookup_ids

        try:
            ids.extend(_lookup_ids(repo, project, token))
        except sqlite3.OperationalError as exc:
            _LOG.warning(
                "Optional revision lookup unavailable (%s)", type(exc).__name__
            )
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
        for mid in dict.fromkeys(ids)
        if mid not in present
    ]


def reserve_references(query, project, rows, additions):
    """Expose each distinct subject to the same full-query scoring call."""
    wanted = lookup_keys(query, query=True) if len(query) <= 512 else ()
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
            or row.get("llm_rerank_score") is not None
        ):
            continue
        slots.append(i)
        text = str(row.get("content") or row.get("memory") or "")[:6000]
        body = _APPENDIX.split(text, maxsplit=1)[0]
        found = set(lookup_keys(body)) & set(wanted)
        if not found:
            continue
        lead = set(lookup_keys(body[:260])) & found
        reading = numeric and check_span(query, text) is not None
        if numeric and not reading and i >= len(rows):
            continue
        common = len(topics & concepts(body))
        for key in found:
            if key[0].isdigit() and common < 1:
                # The date alone says nothing about the subject.
                continue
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
