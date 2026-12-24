"""Use scoped test and benchmark receipts only when every requested value is bound."""

from __future__ import annotations

import re

from .retrieval_clauses import reference_rank
from .retrieval_evidence import strip_questions
from .retrieval_parts import split_parts
from .retrieval_references import _REF, references
from .retrieval_structured import _BLOCK, _FLAGS, _RECORD

_CHECKS = re.compile(r"(?im)^checks:[ \t]*([^\r\n]+)")
_BAD = re.compile(
    r"(?i)\b(?:without|unless|except|after|before|instead|during|prior|or|"
    r"после|до|кроме|ранее|вместо|или|либо|затем|ожидается|предположительно)\b"
)
_NUM = r"(?:0|[1-9]\d{0,7})"
_TOTAL = re.compile(rf"\bfull ({_NUM})[- ]tests? suite (?:green|passed)\b", re.I)
_SPLIT = re.compile(
    rf"(?:^|;[ \t]*)(unit ({_NUM});[ \t]*integration ({_NUM}))(?=;|\.?$)", re.I
)
_FOCUSED = re.compile(
    rf"(?:^|;[ \t]*)((?:({_NUM}) focused tests|focused tests[ :=]+({_NUM})) passed "
    rf"with ({_NUM}) (?:existing )?warnings?)(?=;|\.?$)",
    re.I,
)
_PAIR = re.compile(
    rf"(?:^|[,;][ \t]*)((\w+) p95 {_NUM}(?:\.\d+)?( ms| s)?,[ \t]*"
    rf"(\w+) p95 {_NUM}(?:\.\d+)?( ms| s)? rejected)(?=;|\.?$)",
    re.I,
)
_COMMON = set(
    "how what which many were did was the of for in and on a by with at "
    "как какие какой в во при для на и с по сколько было".split()
)
_COUNTS = set(
    "tests test full suite split distributed between breakdown unit integration "
    "распределились распределили тесты тестов полного набора между модульными "
    "интеграционными модульных интеграционных".split()
)
_WARNINGS = set(
    "focused tests passed warnings reported recorded noted existing "
    "профильных тестов прошло прошли предупреждения предупреждений отметили выявили".split()
)
_BENCH = set(
    "p95 values compared options option variant rejected comparison joint review "
    "значения сравнили совместном подведении итогов вариант отклонили".split()
)
_CONTEXT = (
    "broker брокера брокер",
    "wait waits ожиданий ожидания",
    "centralized centralization централизации",
    "startup запуска запуске",
    "migration миграции",
    "service службы сервиса",
)
_ALIAS = {w: group.split()[0] for group in _CONTEXT for w in group.split()}


def _words(text):
    return {_ALIAS.get(w, w) for w in re.findall(r"\w+", text.casefold())}


def _measurement(words, done, checks):
    if words <= _COUNTS:
        if not (
            words & {"unit", "модульными", "модульных"}
            and words & {"integration", "интеграционными", "интеграционных"}
            and words & {"tests", "test", "тесты", "тестов"}
        ):
            return None
        totals = _TOTAL.findall(done)
        match = _SPLIT.search(checks)
        if (
            len(totals) == 1
            and match
            and len(re.findall(r"(?i)\b(?:unit|integration)\b", checks)) == 2
            and int(totals[0]) == int(match[2]) + int(match[3])
        ):
            return match.span(1)
    elif words <= _BENCH:
        match = _PAIR.search(checks)
        if (
            "p95" in words
            and "p95" in _words(done)
            and words & {"compared", "comparison", "сравнили"}
            and words & {"rejected", "отклонили"}
            and len(re.findall(r"(?i)\bp95\b", checks)) == 2
            and match
            and match[2][0].isalpha()
            and match[4][0].isalpha()
            and match[2].casefold() != match[4].casefold()
            and match[3] == match[5]
        ):
            return match.span(1)
    elif (
        words & {"focused", "профильных"}
        and words & {"passed", "прошло", "прошли"}
        and words & {"warnings", "предупреждения", "предупреждений"}
        and words & {"tests", "тестов"}
        and words - _WARNINGS <= _words(done)
        and len(re.findall(r"(?i)\b(?:focused|warnings?)\b", checks)) == 2
        and (match := _FOCUSED.search(checks))
    ):
        return match.span(1)
    return None


def check_evidence(query: str, rows: list[dict]) -> list[dict]:
    """Return one unique check span, shared only by clauses of the same request."""
    if (
        not rows
        or not query
        or len(query) > 512
        or _BLOCK.search(query)
        or _BAD.search(query)
    ):
        return []
    keys = set(references(query))
    if not 1 <= len(keys) <= 2 or len(_REF.findall(query)) != len(keys):
        return []
    words = _words(_REF.sub(" ", query)) - _COMMON
    if len(keys) == 2 and not words <= _BENCH:
        return []
    parts = split_parts(query) or [query]
    if len(parts) > 2:
        return []
    metric = (
        r"unit|integration"
        if words <= _COUNTS
        else r"p95"
        if words <= _BENCH
        else r"focused"
    )
    project = None
    proof = []
    for pos, row in enumerate(rows[:3], 1):
        meta = row.get("metadata") or {}
        owner = row.get("project") or meta.get("project")
        if (
            not owner
            or meta.get("project") not in (None, owner)
            or (project and owner != project)
            or any(
                layer.get("llm_rerank_score") is not None
                or any(layer.get(k) for k in _FLAGS)
                for layer in (row, meta)
            )
        ):
            return []
        project = owner
        body = row.get("content") or row.get("memory")
        if not isinstance(body, str) or len(body) > 12288:
            continue
        record = _RECORD.match(body)
        if not record:
            continue
        done = record["done"]
        header = (record["title"] or "") + "\n" + done
        if set(references(header)) != keys:
            continue
        entries = list(_CHECKS.finditer(strip_questions(body)))
        if len(entries) != 1 or re.search(
            r"(?im)^(?:title|done):", body[record.end() :]
        ):
            return []
        checks = entries[0][1]
        if len(checks) > 1600 or references(checks) or "?" in checks:
            return []
        span = _measurement(words, done, checks)
        if not span:
            # A second receipt for the same metric may be incomplete
            # or contradictory. Do not select only the convenient one.
            if re.search(rf"(?i)\b(?:{metric})\b", checks):
                return []
            continue
        if (
            proof
            or not reference_rank(row)
            or _BLOCK.search(header + "\n" + checks)
            or _BAD.search(header + "\n" + checks)
            or "?" in header
        ):
            return []
        start, end = (entries[0].start(1) + offset for offset in span)
        proof = [
            dict(position=pos, part=i + 1, start=start, end=end)
            for i in range(len(parts))
        ]
    return proof
