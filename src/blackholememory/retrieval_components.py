"""Reserve one clause-local component match in the existing model input."""

from __future__ import annotations

import re

from .retrieval_binding import _BREAK
from .retrieval_language import _GENERIC, _NEGATIVE, _TOKEN, _concepts
from .retrieval_parts import _passage, _project, _sentences, split_parts
from .retrieval_supporting import _flag, _value

# Retrieval vocabulary only. Do not teach the evidence layer that a setup,
# for example, proves that an installation actually succeeded.
_FAMILIES = (
    "standalone stand-alone independent separate автономная автономной автономную автономный автономного автономное "
    "отдельное отдельный отдельная отдельной отдельную отдельного самостоятельная самостоятельной",
    "module модуля модулю модулем модуле",
    "panel panels панель панели панелью панелей",
    "control управление управления управлением",
    "author authors authored автор автора автором авторы авторство авторства",
    "commit commits committed коммит коммита коммите коммиту коммитом коммитов",
    "change content contents diff changes содержимое содержание содержимого вошло включено внесли",
    "install setup installer installs installing установщик установщика установке установлены",
    "configuration настраивается настроили настроен",
    "test tested тестировали протестировали",
)
_ALIAS = {w: family.split()[0] for family in _FAMILIES for w in family.split()}
# A role and its subject must be present together. A service name, project
# label or number on its own cannot trigger a reorder.
_ROLES = {
    "standalone",
    "control",
    "author",
    "change",
    "install",
    "configuration",
    "test",
}
_FILLER = set(
    """done fact сделано факт сделал сделала сделали made doing
    делает делала делал работает какую каковы такой works work""".split()
)
_PROTECTED = (
    "reviewed_relevance",
    "no_direct_answer",
    "possible_conflict",
    "open_temporal_conflict",
    "time_evidence",
)
_UNCERTAIN = re.compile(
    r"\b(?:unknown|missing|unclear|unconfirmed|unavailable|if|unless|maybe|or|"
    r"неизвест\w*|отсутств\w*|возможно|если|либо|или)\b",
    re.I,
)
_BY = re.compile(r"\bcommit(?:\s+[\da-f]{6,40})?\s+by\s+\w+", re.I)


def _terms(text: str, *, question: bool = False) -> set[str]:
    words = _TOKEN.findall(text.casefold().replace("ё", "е"))
    if _NEGATIVE.intersection(words) or re.search(r"n[’']t\b", text, re.I):
        return set()
    terms = {_ALIAS.get(w, w) for w in _concepts(words)} - _FILLER
    if "commit" in terms and (
        (question and {"who", "кто"}.intersection(words)) or _BY.search(text)
    ):
        terms.add("author")
        if question:
            terms -= {"создал", "создала", "creation"}
    return terms


def _matches(row: dict, wanted: set[str]) -> bool:
    body = _passage(row)
    for start, end in _sentences(body[:4097]):
        if end > 4096:
            break
        for clause in _BREAK.split(body[start:end]):
            if len(clause) > 512 or _UNCERTAIN.search(clause):
                continue
            terms = _terms(clause)
            if not wanted < terms:
                continue
            # A test report can repeat the entire feature name. A mention
            # of the name in that context does not describe the feature.
            if "test" in terms - wanted:
                continue
            if (
                "author" in wanted
                and "change" in terms - wanted
                and not _BY.search(clause)
            ):
                continue
            return True
    return False


def prefer_components(query: str, project: str, rows: list[dict]) -> list[dict]:
    """Move one unambiguous local candidate, leaving other project slots intact."""
    if not project or len(rows) < 2 or not 1 <= len(query) <= 512 or split_parts(query):
        return rows
    wanted = _terms(query, question=True)
    subjects = wanted - _ROLES - _GENERIC - {"passed", "failed", "result"}
    if (
        not wanted & _ROLES
        or not any(any(c.isalpha() for c in w) for w in subjects)
        or len(wanted) > 12
    ):
        return rows
    slots = [i for i, row in enumerate(rows[:80]) if _project(row) == project]
    if len(slots) < 2 or any(
        _value(rows[i], "llm_rerank_score") is not None
        or any(_flag(rows[i], key) for key in _PROTECTED)
        for i in slots
    ):
        return rows
    match = None
    for i in slots:
        if _matches(rows[i], wanted):
            if i == slots[0] or match is not None:
                return rows
            match = i
    if match is None:
        return rows
    result = rows.copy()
    result[slots[0]] = rows[match]
    for previous, pos in zip(slots, slots[1:]):
        result[pos] = rows[previous]
        if pos == match:
            break
    return result
