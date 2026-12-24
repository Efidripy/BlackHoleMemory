"""Expose one past decision or outcome to the scorer, without grading it."""

from __future__ import annotations

import re

from .retrieval_clauses import _eligible
from .retrieval_parts import _passage, _sentences
from .retrieval_policy import historical_question
from .retrieval_recall import concepts
from .retrieval_supporting import _WORD, _anchors, _flag, _literal, _value

# The question and the account use different language for the same relation.
# These are ranking hints only. A matching topic does not establish a cause.
_RELATIONS = (
    (
        r"why|what (?:caused|led to|prompted|drove|triggered|motivated)|reason|rationale|"
        r"почему|зачем|из-за чего|что (?:привело|вызвало|заставило)|причин\w*|обосновани\w*",
        r"because|due to|caused|led to|triggered|reason|rationale|to avoid|so that|"
        r"из-за|потому что|так как|поскольку|чтобы|причин[аыу]|обуслов\w*|вызва\w*|привел[аои]?",
    ),
    (
        r"decision\w*|chose|choose|chosen|selected|rejected|architecture|"
        r"решени\w*|решили|выбрали|отказались|заменили|предпочли|архитектур\w*",
        r"decided|decision|chose|chosen|selected|adopted|rejected|instead of|"
        r"решили|решение|выбрали|выбран[аыо]?|отказались|заменили|вместо|утвердили",
    ),
    (
        r"fixed|resolved|fix|исправили|устранили|починили",
        r"fixed|resolved|fix|исправил\w*|исправлен\w*|устрани\w*|устранен\w*|починили",
    ),
    (
        r"outcome|results?|achieved|experiment|ended|результат\w*|добились|"
        r"завершил\w*|законч\w*|эксперимент\w*|итог\w*",
        r"outcome|result|passed|failed|improved|decreased|rolled back|"
        r"итог|результат|вырос\w*|снизил\w*|откатили|прошл[аои]|\d+\s*/\s*\d+|\d+(?=\s*%)",
    ),
)
_CUES = tuple(
    (re.compile(rf"\b(?:{question})\b", re.I), re.compile(rf"\b(?:{answer})\b", re.I))
    for question, answer in _RELATIONS
)
_UNCERTAIN = re.compile(
    r"\b(?:unknown|unclear|unconfirmed|not known|if|maybe|"
    r"неизвест\w*|неяс\w*|не установлен\w*|возможно|если)\b",
    re.I,
)
_FOLLOWUP = re.compile(
    r"^(?:reason|rationale|root cause|fix|result|причина|обоснование|исправление|итог|результат)\s*:",
    re.I,
)
_OTHER_CLAUSE = re.compile(
    r",\s+(?:and|и)\s+|\s+(?:but|whereas|while|а|но|зато)\s+", re.I
)
_FAMILIES = (
    "regression regressions регрессия регрессии регрессию",
    "experiment experiments эксперимент эксперимента эксперименте",
    "hybrid гибридный гибридного гибридным гибридном",
    "ranking переранжирование переранжирования переранжированием переранжировании",
    "vector векторно векторным векторном",
    "drift дрейф дрейфа смещение смещения",
)
_ALIAS = {w: group.split()[0] for group in _FAMILIES for w in group.split()}
_FILLER = set(
    "decision repair decided chose choose chosen selected caused prompted drove "
    "вызвало привело отказались устранили выбрали решили почему зачем".split()
)


def _topics(text: str) -> set[str]:
    return {_ALIAS.get(w, w) for w in concepts(text)} - _FILLER


def _accounts(row: dict):
    body = _passage(row)[:4096]
    previous = ""
    end = 0
    for start, stop in _sentences(body):
        if body[end:start].strip(" \r\n\t.;"):
            previous = ""
        for clause in _OTHER_CLAUSE.split(body[start:stop]):
            if _UNCERTAIN.search(clause):
                previous = ""
                continue
            if previous and _FOLLOWUP.match(clause):
                yield previous + " " + clause
            else:
                yield clause
            previous = clause
        end = stop


def reserve_decisions(query: str, project: str, rows: list[dict]) -> list[dict]:
    """Keep the original leader and protected slots in the authorized pool."""
    if not project or len(rows) < 3 or not 1 <= len(query) <= 512:
        return rows
    cues = [answer for question, answer in _CUES if question.search(query)]
    if (
        not cues
        or not historical_question(query)
        or _flag(rows[0], "reviewed_relevance")
    ):
        return rows
    wanted = _topics(query)
    required, quoted = _anchors(query, _WORD.findall(query))
    required.update(word for phrase in quoted for word in phrase)
    minimum = 1 if required and len(wanted) == 1 else 2
    needs_reason = _CUES[0][1] in cues
    if len(wanted) < minimum:
        return rows
    slots = []
    best = (0, 0)
    winner = 0
    for i, row in enumerate(rows[:80]):
        if (
            not _eligible(row, project)
            or _value(row, "llm_rerank_score") is not None
            or _flag(row, "reviewed_relevance")
        ):
            continue
        if i:
            slots.append(i)
        for account in _accounts(row):
            if needs_reason and not _CUES[0][1].search(account):
                continue
            matches = sum(bool(pattern.search(account)) for pattern in cues)
            if not matches or not required.issubset(
                map(_literal, _WORD.findall(account))
            ):
                continue
            shared = len(wanted & _topics(account))
            if shared >= minimum and (matches, shared) > best:
                winner, best = i, (matches, shared)
    if not winner or winner == slots[0]:
        return rows
    result = rows.copy()
    result[slots[0]] = rows[winner]
    for previous, pos in zip(slots, slots[1:]):
        result[pos] = rows[previous]
        if pos == winner:
            break
    return result
