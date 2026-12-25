"""Use independent clause results as context, never as full-query scores."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .retrieval_clauses import _body, _eligible, clause_candidate
from .retrieval_corroboration import missing_identifiers
from .retrieval_parts import _project, assess_parts, split_parts
from .retrieval_readings import inherit_metric
from .retrieval_recall import clause_overlap, clause_terms
from .retrieval_record_time import record_time
from .retrieval_references import lookup_keys
from .retrieval_supporting import _flag, _number

_FOLLOWUP = re.compile(
    r"(?i)\b(?:there|that (?:run|task|release|change)|in it|for it|"
    r"там|тогда же|в (?:н[её]м|ней|этой задаче|том же выпуске)|для (?:него|не[её]))\b"
)


def clause_queries(parts: list[str]) -> dict[str, str]:
    """Keep the original part as the evidence key, even for an elliptical query."""
    searches = dict(zip(parts, inherit_metric(parts), strict=True))
    if len(parts) != 2:
        return searches
    first, second = parts
    keys = lookup_keys(first, query=True)
    if (
        len(keys) == 1
        and _FOLLOWUP.search(second)
        and not lookup_keys(second, query=True)
        and not missing_identifiers(second, [])
    ):
        searches[second] = f"{keys[0]} {searches[second]}"
    return searches


def identity(row):
    return (row.get("metadata") or {}).get("source_id") or row.get("id")


def same_passage(row, hit):
    """A shared source ID alone does not establish that the passages match."""
    return row is hit or bool(_body(row) and _body(row) == _body(hit))


def usable(row, project, now):
    return (
        _eligible(row, project)
        and (row.get("metadata") or {}).get("project", project) == project
        and not _flag(row, "reviewed_relevance")
        and record_time(row, now=now) not in {"future", "expired", "conflict"}
    )


def reference_candidate(part, row):
    """Require the full reference plus corroboration in the actual work text."""
    keys = set(lookup_keys(part, query=True))
    if not keys:
        return False
    body = _body(row)
    if len(body) == 4000:
        body = re.sub(r"\S+$", "", body)
    if not keys <= set(lookup_keys(body)) or missing_identifiers(
        part, [{"content": body}]
    ):
        return False
    shared = clause_overlap(clause_terms(part), clause_terms(body)) - keys
    return len(shared) >= 2 and (
        keys
        <= set(
            lookup_keys(re.sub(r"\S+$", "", body[:300]) if len(body) > 300 else body)
        )
        or any(
            1 <= (_number(row, k) or 0) <= 3 for k in ("lexical_rank", "semantic_rank")
        )
    )


def protect_pair(query, project, rows, batches):
    """Recover a complementary direct answer displaced by same-topic results."""
    parts = split_parts(query)
    if len(parts) != 2 or not batches or len(rows) < 4 or _project(rows[0]) != project:
        return rows
    now = datetime.now(timezone.utc)
    head = rows[:3]
    if any(_flag(row, "reviewed_relevance") for row in head):
        return rows
    coverage = assess_parts(query, head, {})["signals"]["parts"]["positions"]
    locked = {0, *(pos - 1 for pos in coverage if pos)}
    if all(coverage):
        return rows
    pool = {identity(r): i for i, r in enumerate(rows[:12]) if identity(r)}
    nominees = []
    for part, position in zip(parts, coverage, strict=True):
        if position:
            nominees.append(position - 1)
            continue
        options = []
        for rank, hit in enumerate(batches.get(part, [])[:8]):
            i = pool.get(identity(hit))
            if (
                i is None
                or not usable(hit, project, now)
                or not usable(rows[i], project, now)
            ):
                continue
            grade = _number(rows[i], "llm_rerank_score")
            if grade is None or not 5 <= grade <= 10:
                continue
            specific = reference_candidate(part, rows[i])
            if specific or (
                same_passage(rows[i], hit)
                and clause_candidate(part, hit, rank, project)
            ):
                options.append((specific, rank < 2, grade, -rank, -i))
        if not options:
            return rows
        nominees.append(-max(options)[-1])
    if len(set(nominees)) < 2:
        return rows
    locked.update(i for i in nominees if i < 3)
    result = rows.copy()
    for side, candidate in enumerate(nominees):
        if candidate < 3:
            continue
        # A missing answer may replace context or a redundant answer from
        # the same clause, but never a verified position or another project.
        for slot in (2, 1):
            if slot in locked or _project(rows[slot]) != project:
                continue
            grade = _number(rows[slot], "llm_rerank_score")
            if grade is not None and grade >= 5:
                other = parts[1 - side]
                if not reference_candidate(other, rows[slot]) or reference_candidate(
                    parts[side], rows[slot]
                ):
                    continue
            result[slot], result[candidate] = result[candidate], result[slot]
            locked.add(slot)
            break
    return result
