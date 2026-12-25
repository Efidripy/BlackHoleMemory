"""Clause-local retrieval over the authorized pool. Never assign model grades."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, timezone

from .retrieval_binding import assertion_matches
from .retrieval_recall import clause_overlap, clause_terms
from .retrieval_readings import check_request, check_span, inherit_metric
from .retrieval_references import references
from .retrieval_language import (
    _concepts,
    _words,
    _GENERIC,
    has_answer_focus,
    compare_language,
)
from .retrieval_parts import _coverage, _passage, _project, split_parts
from .retrieval_supporting import (
    _WORD,
    _anchors,
    _literal,
    _flag,
    _number,
    _valid_grade,
    _passages,
)

_SKIP = re.compile(
    r"(?im)^\s*(?:next(?: steps?)?|todo|планы?|далее|риски|risks?|"
    r"synonyms|синонимы|keywords|ключевые слова|files_touched)\s*:"
)
_ID = re.compile(r"(?:[a-z][\w.-]*\d|[a-z]\w*_\w+)", re.I)


def _terms(text: str) -> set[str]:
    return _concepts(_words(text)).keys() - _GENERIC


def _facts(row: dict) -> set[str]:
    return _terms(_body(row))


def _body(row: dict) -> str:
    return _SKIP.split(_passage(row)[:4000], maxsplit=1)[0]


def _eligible(row: dict, project: str) -> bool:
    return bool(project and _project(row) == project and _valid_grade(row)) and not any(
        _flag(row, k)
        for k in (
            "open_temporal_conflict",
            "possible_conflict",
            "no_direct_answer",
            "time_evidence",
        )
    )


def reserve_reading(query: str, rows: list[dict]) -> list[dict]:
    """Keep an unambiguous reading visible after the checkpoint diversity cap."""
    head = rows[:8]
    if len(head) < 4 or len(query) > 512 or not check_request(query):
        return rows
    if any(
        _flag(row, "reviewed_relevance") or _flag(row, "no_direct_answer")
        for row in head
    ):
        return rows
    project = _project(head[0])
    if not project or _project(head[2]) != project:
        return rows
    matches = [
        i
        for i, row in enumerate(head)
        if _eligible(row, project) and check_span(query, _passage(row))
    ]
    if len(matches) != 1 or matches[0] < 3:
        return rows
    candidate = head[matches[0]]
    if any(_number(row, "llm_rerank_score") is not None for row in head):
        if (_number(candidate, "llm_rerank_score") or 0) < 5 or (
            _number(head[2], "llm_rerank_score") or 0
        ) >= 5:
            return rows
    elif not local_evidence(query, [candidate]):
        return rows
    ranked = rows.copy()
    ranked[2], ranked[matches[0]] = ranked[matches[0]], ranked[2]
    return ranked


def reference_rank(row: dict) -> bool:
    """An absent channel may be corroborated, an explicitly poor rank may not."""
    meta = row.get("metadata") or {}
    sr, lr = _number(row, "semantic_rank"), _number(row, "lexical_rank")
    direct = meta.get("retrieval_route") == "title_reference"
    score = _number(row, "raw_qdrant_score") or _number(row, "score")
    return (
        (direct or sr is not None or lr is not None)
        and (sr is None or 1 <= sr <= 12)
        and (lr is None or 1 <= lr <= 16)
        and (direct or (score is not None and 0.5 <= score <= 1))
    )


def local_evidence(query: str, rows: list[dict]) -> list[dict]:
    """Find a bounded, independently corroborated substitute for absent grades.

    Require agreement between both ranks or a literal work reference, plus
    a matching assertion in the underlying source.
    No synthetic model score is assigned. An explicit rejection is final.
    """
    parts = inherit_metric(split_parts(query) or [query])
    if (
        not rows
        or len(query) > 512
        or len(parts) > 3
        or any(len(_terms(part)) < 2 for part in parts)
    ):
        return []
    project = _project(rows[0])
    if not project or any(
        _flag(row, "no_direct_answer")
        or not _valid_grade(row)
        or _flag(row, "possible_conflict")
        or _flag(row, "open_temporal_conflict")
        for row in rows
    ):
        return []
    candidates = []
    for pos, row in enumerate(rows[:3], 1):
        if not _eligible(row, project) or _number(row, "llm_rerank_score") is not None:
            continue
        sr = _number(row, "semantic_rank")
        lr = _number(row, "lexical_rank")
        score = _number(row, "raw_qdrant_score") or _number(row, "score")
        # A duplicate found by the vector search has no title_reference
        # marker. The same literal assertion must work on either route.
        if reference_rank(row) and any(
            set(references(part)) & set(references(_passage(row))) for part in parts
        ):
            candidates.append((pos, row))
            continue
        if not sr or not lr or not score or not 0.5 <= score <= 1:
            continue
        if not (1 <= sr <= 6 and 1 <= lr <= 16):
            continue
        candidates.append((pos, row))
    if not candidates:
        return []
    spans = _coverage(parts, [row for _, row in candidates])
    evidence = []
    for i, part in enumerate(parts):
        readings = [
            (pos, span)
            for pos, row in candidates
            if (span := check_span(part, _passage(row)))
        ]
        if len(readings) > 1:
            return []
        for (pos, row), matches in zip(candidates, spans, strict=True):
            if i not in matches:
                continue
            start, end = matches[i]
            source = row.get("content") or row.get("memory")
            body = source[start:end]
            shared = _terms(part) & _terms(body)
            explicit = check_span(part, source)
            sr, lr = _number(row, "semantic_rank"), _number(row, "lexical_rank")
            score = _number(row, "raw_qdrant_score") or _number(row, "score")
            ranked = bool(
                sr
                and lr
                and score
                and 1 <= sr <= 6
                and 1 <= lr <= 16
                and 0.5 <= score <= 1
            )
            ids = set(references(part))
            bound = bool(
                ids
                and set(references(body)) == ids
                and len(shared - ids) >= 2
                and assertion_matches(part, body)
            )
            if explicit == (start, end):
                if not ranked and not ids:
                    continue
            elif not bound and (not ranked or lr > 8 or min(sr, lr) > 2):
                continue
            if explicit != (start, end) and (
                len(shared) < (2 if _subjects(part) else 3)
                or not _terms(body) - _terms(part)
            ):
                continue
            evidence.append(
                {"part": i + 1, "position": pos, "start": start, "end": end}
            )
            break
        else:
            return []
    return evidence


def _subjects(part: str) -> set[str]:
    return {word for word in _words(part) if _ID.search(word)}


def _leaders(parts: list[str], project: str, rows: list[dict]) -> list[list[int]]:
    """One ranking per clause. A common topic alone never distinguishes two parts."""
    terms = [clause_terms(part) for part in parts]
    bodies = {
        i: clause_terms(_body(row))
        for i, row in enumerate(rows[:80])
        if _eligible(row, project) and not _flag(row, "reviewed_relevance")
    }
    frequency = Counter(term for words in bodies.values() for term in words)
    rankings = []
    weights = []
    for pos, part in enumerate(parts):
        wanted = terms[pos]
        specific = wanted - set().union(*terms[:pos], *terms[pos + 1 :])
        anchors = _subjects(part)
        scores = {}
        for i, words in bodies.items():
            shared = clause_overlap(wanted, words)
            if not specific & shared or (
                anchors and not anchors.issubset(_subjects(_body(rows[i])))
            ):
                continue
            sr = _number(rows[i], "semantic_rank") or 1000
            lr = _number(rows[i], "lexical_rank") or 1000
            if not anchors and (
                len(shared) < 2 or (len(shared) < 3 and min(sr, lr) > 5)
            ):
                continue
            weight = sum(
                math.log((len(bodies) + 1) / frequency[w]) for w in sorted(shared)
            )
            scores[i] = weight + 0.5 * len(shared) + 1.5 / max(sr, 1) + 1.0 / max(lr, 1)
        rankings.append(sorted(scores, key=scores.get, reverse=True))
        weights.append(scores)
    if len(parts) == 2 and all(rankings) and rankings[0][0] == rankings[1][0]:
        # A broad overview may lead both lists. A second source is useful
        # only when it contributes a missing concept specific to its clause.
        leader = rankings[0][0]
        options = []
        for k, group in enumerate(rankings):
            missing = terms[k] - terms[1 - k] - bodies[leader]
            for i in group[1:]:
                if missing & bodies[i]:
                    options.append((weights[k][i] / weights[k][leader], k, i))
                    break
        if options:
            _, k, i = max(options)
            rankings[k].remove(i)
            rankings[k].insert(0, i)
    return rankings


def local_clause_pages(parts, project, rows):
    """Re-rank the authorized pool by clause without inventing vector scores."""
    from .retrieval_clause_sources import usable

    now = datetime.now(timezone.utc)
    local = [r for r in rows[:80] if usable(r, project, now)]
    return {
        part: [local[i] for i in group[:8]]
        for part, group in zip(parts, _leaders(parts, project, local), strict=True)
    }


def reserve_candidates(query: str, project: str, rows: list[dict]) -> list[dict]:
    """Give each part a chance to reach the scorer without widening its input."""
    parts = split_parts(query)
    if not parts or len(rows) < 4 or _flag(rows[0], "reviewed_relevance"):
        return rows
    leaders = _leaders(parts, project, rows)
    # Keep the existing lead, interleave up to two options per part.
    picks = [0]
    for depth in (0, 1):
        for group in leaders:
            if len(group) > depth and group[depth] not in picks:
                picks.append(group[depth])
    return _reorder(rows, project, picks)


def _reorder(rows: list[dict], project: str, picks: list[int]) -> list[dict]:
    """No other project's result changes position."""
    if len(picks) <= 1:
        return rows
    slots = [i for i, row in enumerate(rows) if _project(row) == project]
    front = [i for i in picks if i in slots]
    order = iter(front + [i for i in slots if i not in front])
    result = rows.copy()
    for i in slots:
        result[i] = rows[next(order)]
    return result


def restore_complements(
    query: str, project: str, reviewed: list[dict], capped: list[dict]
) -> list[dict]:
    """Protect different direct answers from the single-checkpoint cap."""
    parts = split_parts(query)
    if (
        not parts
        or len(reviewed) < 2
        or not capped
        or _flag(capped[0], "reviewed_relevance")
    ):
        return capped
    direct = [
        row
        for row in reviewed[:12]
        if (_number(row, "llm_rerank_score") or 0) >= 5 and _eligible(row, project)
    ]
    if len(direct) < 2:
        return capped
    # A type prior may replace a direct answer with mere context. Keep the
    # original direct answers ahead of newly inserted context, but do not
    # undo duplicate removal, move the lead or evict another direct answer.
    capped = _protect_direct(reviewed, capped, project)
    groups = _leaders(parts[:2], project, direct)
    if not all(groups) or groups[0][0] == groups[1][0]:
        return capped
    selected = {id(direct[group[0]]) for group in groups}
    picks = [0] + [i for i, row in enumerate(capped) if i and id(row) in selected]
    return _reorder(capped, project, picks)


def _protect_direct(
    reviewed: list[dict], capped: list[dict], project: str
) -> list[dict]:
    prior = {id(row) for row in reviewed[:3]}
    page = {id(row) for row in capped[:3]}
    displaced = [
        row
        for row in reviewed[:3]
        if id(row) not in page
        and _eligible(row, project)
        and (_number(row, "llm_rerank_score") or 0) >= 5
    ]
    if not displaced:
        return capped
    result = capped.copy()
    for row in displaced:
        words = _facts(row)
        if not words:
            continue
        neighbors = [
            _facts(other) for other in result[:3] if _project(other) == project
        ]
        if any(len(words & other) / len(words | other) >= 0.8 for other in neighbors):
            continue
        target = next(
            (
                i
                for i in range(1, min(3, len(result)))
                if id(result[i]) not in prior
                and _project(result[i]) == project
                and not _flag(result[i], "reviewed_relevance")
                and (_number(result[i], "llm_rerank_score") or 0) < 5
            ),
            None,
        )
        origin = next((i for i, other in enumerate(result) if other is row), None)
        if target is not None and origin is not None:
            result[target], result[origin] = result[origin], result[target]
    return result


def clause_candidate(part: str, row: dict, index: int, project: str) -> bool:
    """A reserved context slot is not evidence that the question is answered."""
    if index >= 3 or not _eligible(row, project) or _flag(row, "reviewed_relevance"):
        return False
    body = _body(row)
    anchors = _subjects(part)
    if anchors and not anchors.issubset(_subjects(body)):
        return False
    shared = clause_overlap(clause_terms(part), clause_terms(body))
    sr, lr = _number(row, "semantic_rank"), _number(row, "lexical_rank")
    if not sr or not lr or not (1 <= sr <= 10 and 1 <= lr <= 10):
        return False
    if anchors and len(shared) >= 2:
        return True
    return min(sr, lr) <= 2 and len(shared) >= 3


def rank_clause(part: str, project: str, rows: list[dict]) -> list[dict]:
    """Compare the returned page against just this clause, without changing its scores."""
    local = [row for row in rows[:8] if _project(row) == project]
    if len(local) < 2:
        return local
    order = _leaders([part], project, local)[0]
    return [local[i] for i in order] + [
        row for i, row in enumerate(local) if i not in order
    ]


def supported_pair(query: str, rows: list[dict]) -> bool:
    """Require independent local assertions before revisiting a soft refusal."""
    parts = split_parts(query)
    if len(parts) != 2 or len(rows) < 2:
        return False
    project = _project(rows[0])
    if any(_flag(row, "no_direct_answer") for row in rows):
        return False
    matched = []
    for i, part in enumerate(parts):
        wanted = _terms(part)
        distinct = wanted - _terms(parts[1 - i])
        ids = _subjects(part)
        required, phrases = _anchors(part, _WORD.findall(part))
        found = set()
        for row in rows:
            if not _eligible(row, project):
                continue
            key = (row.get("metadata") or {}).get("source_id") or row.get("id")
            if not key:
                continue
            body = _SKIP.split(_passage(row)[:4000], maxsplit=1)[0]
            for sentence in _passages(body):
                words = tuple(map(_literal, _WORD.findall(sentence)))
                if not required.issubset(words) or any(
                    not any(
                        words[n : n + len(phrase)] == phrase for n in range(len(words))
                    )
                    for phrase in phrases
                ):
                    continue
                actual = _terms(sentence)
                if not distinct & actual or not ids.issubset(actual):
                    continue
                if len(wanted & actual) < (2 if ids else 3) or len(actual - wanted) < 2:
                    continue
                match = compare_language(part, sentence)
                if (
                    match.safe
                    and (match.supported or (ids and match.coverage >= 0.4))
                    and has_answer_focus(part, sentence)
                    and assertion_matches(part, sentence)
                ):
                    found.add(key)
                    break
        if not found:
            return False
        matched.append(found)
    return len(matched[0] | matched[1]) > 1
