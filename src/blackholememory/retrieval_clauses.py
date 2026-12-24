"""Clause-local retrieval over the authorized pool. Never assign model grades."""

from __future__ import annotations

import math
import re
from collections import Counter

from .retrieval_language import (
    _concepts,
    _words,
    _GENERIC,
    has_answer_focus,
    compare_language,
)
from .retrieval_parts import _passage, _project, split_parts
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
    return _terms(_SKIP.split(_passage(row)[:4000], maxsplit=1)[0])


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


def _subjects(part: str) -> set[str]:
    return {word for word in _words(part) if _ID.search(word)}


def _leaders(parts: list[str], project: str, rows: list[dict]) -> list[list[int]]:
    """One ranking per clause. A common topic alone never distinguishes two parts."""
    terms = [_terms(part) for part in parts]
    bodies = {
        i: _facts(row) for i, row in enumerate(rows[:80]) if _eligible(row, project)
    }
    frequency = Counter(term for words in bodies.values() for term in words)
    rankings = []
    for pos, part in enumerate(parts):
        wanted = terms[pos]
        specific = wanted - set().union(*terms[:pos], *terms[pos + 1 :])
        anchors = _subjects(part)
        scores = {}
        for i, words in bodies.items():
            shared = wanted & words
            if not (specific & shared) or not anchors.issubset(words):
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
            scores[i] = weight + 1.5 / max(sr, 1) + 1.0 / max(lr, 1)
        rankings.append(sorted(scores, key=scores.get, reverse=True))
    return rankings


def reserve_candidates(query: str, project: str, rows: list[dict]) -> list[dict]:
    """Give each part a chance to reach the scorer without widening its input."""
    parts = split_parts(query)
    if not parts or len(rows) < 4 or _flag(rows[0], "reviewed_relevance"):
        return rows
    leaders = _leaders(parts[:2], project, rows)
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
    groups = _leaders(parts[:2], project, direct)
    if not all(groups) or groups[0][0] == groups[1][0]:
        return capped
    selected = {id(direct[group[0]]) for group in groups}
    picks = [0] + [i for i, row in enumerate(capped) if i and id(row) in selected]
    return _reorder(capped, project, picks)


def clause_candidate(part: str, row: dict, index: int, project: str) -> bool:
    """A reserved context slot is not evidence that the question is answered."""
    if index >= 3 or not _eligible(row, project):
        return False
    facts = _facts(row)
    anchors = _subjects(part)
    if not anchors.issubset(facts):
        return False
    shared = _terms(part) & facts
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
                ):
                    found.add(key)
                    break
        if not found:
            return False
        matched.append(found)
    return len(matched[0] | matched[1]) > 1
