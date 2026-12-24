"""Bind two focused-test counts independently to their original receipts."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from .retrieval_check_evidence import _CHECKS
from .retrieval_clauses import reference_rank
from .retrieval_counters import _SUITES, _TEST_COUNT, _UNSAFE
from .retrieval_language import _FORMS
from .retrieval_readings import _UNSAFE as _UNVERIFIED
from .retrieval_references import _REF, references
from .retrieval_structured import _BLOCK, _FLAGS, _RECORD
from .retrieval_supporting import _APPENDIX, _number, _valid_grade
from .temporal_contract import temporal_timestamp

_QUESTION = re.compile(
    r"(?i)^(?:how many (?:focused|targeted) tests (?:passed|were passed)|"
    r"сколько (?:целевых|точечных) тестов (?:прошло|прошли|было пройдено))\s+"
)
_JOIN = re.compile(r"(?i),?\s+(?:and|и|а)\s+")
_FILLER = set(
    "for in on at the of during task work upgrading updating "
    "при в на для по над задаче доработке работе".split()
)
_ALIASES = {
    word: group.split()[0]
    for group in (
        "write writer writers запись записи",
        "benchmark benchmarks бенчмарк бенчмарка бенчмарков",
    )
    for word in group.split()
}
_FOCUS = re.compile(rf"\b(?:{_SUITES['focused']})\b", re.I)
_RESULT = re.compile(
    rf"({_TEST_COUNT['focused'].pattern}"
    r"(?:,? (?:with )?(?:0|[1-9][0-9]{0,7}) (?:existing )?"
    r"(?:warnings?|предупреждени[еяй]))?)\.?",
    re.I,
)
_DUPLICATE = re.compile(r"(?im)^[ \t]*(?:title|done|сделано|проверки|checks)\s*:")


def _topics(text: str) -> set[str]:
    words = re.findall(r"\w+", text.casefold().replace("ё", "е"))
    return {_ALIASES.get(w, _FORMS.get(w, w)) for w in words if w not in _FILLER}


def _subjects(query: str) -> dict[str, set[str]]:
    text = query.strip().removesuffix("?")
    if not _QUESTION.match(text) or _BLOCK.search(text) or _UNSAFE.search(text):
        return {}
    parts = _JOIN.split(_QUESTION.sub("", text))
    if len(parts) != 2:
        return {}
    subjects = {}
    for part in parts:
        part = _QUESTION.sub("", part)
        keys = _REF.findall(part)
        rest = _REF.sub(" ", part)
        if (
            len(keys) != 1
            or not re.fullmatch(r"[\w\s-]*", rest)
            or re.search(r"\d", rest)
        ):
            return {}
        subjects[keys[0].lower()] = _topics(rest)
    # A qualifier on one side only may have been intended for both.
    if len(subjects) != 2 or (any(subjects.values()) and not all(subjects.values())):
        return {}
    return subjects


def _current(layer: dict, now: datetime) -> bool:
    if (
        not _valid_grade(layer)
        or any(
            layer.get(k) is not None and _number(layer, k) is None
            for k in ("lexical_rank", "semantic_rank", "raw_qdrant_score", "score")
        )
        or layer.get("lifecycle") not in (None, "active", "validated")
        or any(
            layer.get(k)
            for k in ("archived_at", "tombstoned_at", "superseded_by_revision_id")
        )
    ):
        return False
    try:
        for field in ("observed_at", "valid_from"):
            if (start := temporal_timestamp(layer.get(field))) and start > now:
                return False
        end = temporal_timestamp(layer.get("valid_to"))
        return end is None or end > now
    except (ValueError, OverflowError):
        return False


def _span(body: str, record: re.Match, topics: set[str]) -> tuple[int, int] | None:
    header = (record["title"] or "") + "\n" + record["done"]
    checks = _CHECKS.search(body)
    if not checks:
        return None
    assertion = header + "\n" + checks[1]
    if (
        len(checks[1]) > 1600
        or len(_DUPLICATE.findall(body[record.end() :])) != 1
        or references(checks[1])
        or not topics <= _topics(_REF.sub(" ", header))
        or _BLOCK.search(assertion)
        or _UNVERIFIED.search(assertion)
        or _UNSAFE.search(re.sub(r"(?i)\bread-only\b", "readonly", assertion))
        or len(_FOCUS.findall(body)) != 1
    ):
        return None
    for field in re.finditer(r"[^;]+", checks[1]):
        if match := _RESULT.fullmatch(field[0].strip()):
            start = (
                checks.start(1) + field.start() + len(field[0]) - len(field[0].lstrip())
            )
            return start, start + len(match[1])
    return None


def paired_counts(query: str, memories: list[dict]) -> list[dict]:
    """Check the visible top five. Return both one-based citations or neither."""
    if not query or len(query) > 512 or not (subjects := _subjects(query)):
        return []
    now = datetime.now(UTC)
    project = None
    seen = set()
    proof = {}
    for pos, row in enumerate(memories[:5], 1):
        if not isinstance(row, dict):
            return []
        meta = row.get("metadata") or {}
        if not isinstance(meta, dict):
            return []
        owner = row.get("project") or meta.get("project")
        if (
            not isinstance(owner, str)
            or not owner.strip()
            or meta.get("project") not in (None, owner)
            or project not in (None, owner)
            or any(layer.get(k) for layer in (row, meta) for k in _FLAGS)
        ):
            return []
        project = owner
        body = row.get("content") or row.get("memory")
        if not isinstance(body, str) or len(body) > 12288:
            return []
        original = body
        body = _APPENDIX.split(original, maxsplit=1)[0]
        record = _RECORD.match(body)
        if not record:
            if subjects.keys() & set(references(body)):
                return []
            continue
        keys = references(record[0])
        if not subjects.keys() & set(keys):
            continue
        # A projection id can differ from its source id. Neither may be reused.
        ids = [
            layer[k]
            for layer in (row, meta)
            for k in ("source_id", "memory_id", "id")
            if layer.get(k) is not None
        ]
        if (
            len(keys) != 1
            or _DUPLICATE.search(original[len(body) :])
            or keys[0] in proof
            or any(not isinstance(key, str) or not key or key in seen for key in ids)
            or not reference_rank(row)
            or not all(_current(layer, now) for layer in (row, meta))
            or not (span := _span(body, record, subjects[keys[0]]))
        ):
            return []
        seen.update(ids)
        proof[keys[0]] = dict(position=pos, start=span[0], end=span[1])
    if len(proof) != 2:
        return []
    return [dict(part=i, **proof[key]) for i, key in enumerate(subjects, 1)]
