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
        groups = self._title_matches(project, wanted)
        return list(dict.fromkeys(mid for group in groups.values() for mid in group))

    def _title_matches(self, project, wanted):
        if not project or not 1 <= len(wanted) <= 4:
            return {}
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
            return {}
        return matches


def _current_matches(repo, project, tokens):
    """Share one bounded current-revision scan across missing subjects."""
    from .sqlite_exact_search import (
        _MAX_ACTIVE,
        _MAX_MATCHES,
        _lookup_deadline,
        _lookup_ids,
    )

    if len(tokens) == 1:
        return _lookup_ids(repo, project, tokens[0])
    with closing(repo._read_connection()) as db:
        db.set_progress_handler(_lookup_deadline(), 1000)
        db.execute("PRAGMA busy_timeout=100")
        count = db.execute(
            "SELECT count(*) FROM (SELECT 1 FROM memories "
            "WHERE project=? AND lifecycle='active' LIMIT ?)",
            (project, _MAX_ACTIVE + 1),
        ).fetchone()[0]
        if count > _MAX_ACTIVE:
            return []
        # Return only IDs and per-key match flags. One common reference
        # cannot consume the allowance of its rarer counterpart.
        flags = ", ".join("instr(lower(substr(r.content,1,6000)),?)" for _ in tokens)
        rows = db.execute(
            f"SELECT m.memory_id, {flags} FROM memories m JOIN memory_revisions r "
            "ON r.revision_id=m.current_revision_id AND r.memory_id=m.memory_id "
            "WHERE m.project=? AND m.lifecycle='active'",
            (*tokens, project),
        )
        groups = [[] for _ in tokens]
        for mid, *matches in rows:
            for group, matched in zip(groups, matches, strict=True):
                if matched and len(group) <= _MAX_MATCHES:
                    group.append(mid)
        return [mid for group in groups if len(group) <= _MAX_MATCHES for mid in group]


def _reference_candidates(repo, project, tokens):
    """Keep one explicit revision discoverable if the combined scan times out."""
    try:
        return _current_matches(repo, project, tokens)
    except sqlite3.OperationalError as exc:
        commits = [key for key in tokens if _REVISION.fullmatch(key) and not key.isdecimal()]
        if (
            getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT
            or len(tokens) < 2
            or len(commits) != 1
        ):
            raise
        # A separate, bounded single-token read on a new connection. No
        # partial results from the interrupted statement reach hydration.
        from .sqlite_exact_search import _lookup_ids

        _LOG.info("Combined reference lookup interrupted, retrying one revision")
        return _lookup_ids(repo, project, commits[0])


def title_candidates(service, project, wanted, present):
    repo = getattr(service, "repository", None)
    lookup = getattr(repo, "find_title_references", None)
    if not callable(lookup) or not project or not 1 <= len(wanted) <= 4:
        return []
    if isinstance(repo, ReferenceReader):
        groups = repo._title_matches(project, wanted)
        ids = [mid for group in groups.values() for mid in group]
    else:
        ids = list(lookup(project, wanted))
        groups = {wanted[0]: ids} if len(wanted) == 1 else {}
    tokens = [
        key
        for key in wanted
        if _REVISION.fullmatch(key)
        or (_REF.fullmatch(key) and (len(wanted) > 1 or not groups.get(key)))
    ]
    if tokens and callable(getattr(repo, "_read_connection", None)):
        try:
            ids.extend(_reference_candidates(repo, project, tokens))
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


def _multiple_references(wanted):
    return sum(bool(_REF.fullmatch(k) or _REVISION.fullmatch(k)) for k in wanted) >= 2


def reserve_reference_pairs(query, project, rows):
    """Reconsider exact subjects after unscored clause candidates arrive."""
    wanted = lookup_keys(query, query=True) if len(query) <= 512 else ()
    if not _multiple_references(wanted):
        return rows
    return _reserve(query, project, rows, [], wanted)


def reserve_references(query, project, rows, additions):
    """Expose each distinct subject to the same full-query scoring call."""
    wanted = lookup_keys(query, query=True) if len(query) <= 512 else ()
    return _reserve(query, project, rows, additions, wanted)


def _reserve(query, project, rows, additions, wanted):
    if not project or not 1 <= len(wanted) <= 4:
        return rows
    from .retrieval_recall import clause_terms, concepts
    from .retrieval_counters import counter_request
    from .retrieval_parts import _passage, split_parts
    from .retrieval_readings import check_span

    slots, pools = [], {key: [] for key in wanted}
    topics = concepts(query) - set(wanted)
    parts = split_parts(query)
    numeric = counter_request(query) and not parts
    focus = {key: set() for key in wanted}
    paired = _multiple_references(wanted)
    if paired:
        for part in parts:
            for key in set(lookup_keys(part, query=True)) & pools.keys():
                focus[key].update(clause_terms(part) - pools.keys())
    combined = rows + additions
    seen = set()
    for i, row in enumerate(combined):
        meta = row.get("metadata") or {}
        identity = meta.get("source_id") or row.get("id")
        if identity:
            if identity in seen:
                continue
            seen.add(identity)
        if (row.get("project") or meta.get("project")) != project or (
            meta.get("project") and meta["project"] != project
        ):
            continue
        if (
            any(
                meta.get(k) or row.get(k)
                for k in (
                    "reviewed_relevance",
                    "no_direct_answer",
                    "possible_conflict",
                    "open_temporal_conflict",
                    "time_evidence",
                )
            )
            or meta.get("llm_rerank_score") is not None
            or row.get("llm_rerank_score") is not None
        ):
            continue
        slots.append(i)
        body = _passage(row)
        if len(body) > 6000:
            # A clipped token must not turn a longer suffix into a match.
            body = re.sub(r"(?<!\S)\S+\Z", "", body[:6000])
        found = set(lookup_keys(body)) & pools.keys()
        if not found:
            continue
        lead = set(lookup_keys(body[:260])) & found
        # A session's own subject is more informative than a cross-reference
        # buried in the checklist or the next steps of a different task.
        subject = set()
        if paired and (
            title := re.search(r"(?im)^title:[ \t]*([^\r\n]{1,240})", body[:512])
        ):
            subject = set(lookup_keys(title[1])) & found
        reading = numeric and check_span(query, body) is not None
        if numeric and not reading and i >= len(rows):
            continue
        common = len(topics & concepts(body))
        terms = clause_terms(body) if any(focus[key] for key in found) else set()
        # A release and its date belong together. Distinct work references
        # can instead have dedicated passages with independent results.
        specificity = -len(found) if paired else len(found)
        for key in found:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", key) and common < 1:
                # The date alone says nothing about the subject.
                continue
            relevance = len(focus[key] & terms) + 2 * (key in subject)
            pools[key].append(
                (reading, relevance, key in lead, specificity, common, -i)
            )
    picks = []
    ordered = [sorted(group, reverse=True) for group in pools.values()]
    for _ in range(2):
        for group in ordered:
            # A summary can mention both subjects. Keep looking for a
            # distinct source instead of spending two slots on that summary.
            for entry in group:
                position = entry[-1]
                if -position not in picks:
                    picks.append(-position)
                    break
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
