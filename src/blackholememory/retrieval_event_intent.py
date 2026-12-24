"""Recognize retrospective questions without treating a task ID as consent."""

from __future__ import annotations

import re

from .retrieval_references import references, revisions

# These are requests about a documented decision, not an instruction to
# operate on today's installation. Keep the two vocabularies independent.
_DOCUMENT = re.compile(
    r"\b(?:decision|workflow|policy|contract|specification|receipt|report|"
    r"решени[еяию]|регламент\w*|контракт\w*|политик[аиуе]|спецификаци\w*|отчет[аеу]?)\b"
)
_RULE = re.compile(
    r"\b(?:предписыва\w+|регламентиру\w+|разреша\w+|допуска\w+|определя\w+|"
    r"предусмотр\w+|требу\w+|согласно|по условиям|в рамках|"
    r"under|according to|defines?|prescribes?|specifies|permits?|requires?|allows?|"
    r"marks?|lists?|mandates?|can .{0,80}report)\b"
)
_INSTRUCTION = re.compile(
    r"\b(?:что делать|мне|нам|нужно|следует|стоит ли|как (?:можно |правильно )?"
    r"[а-я]+ть(?:ся)?|где [а-я]+ть|выбрать|настроить|установить|исправить|"
    r"how to|can (?:we|i|you)|could (?:we|i|you)|should|would|will|please|"
    r"what (?:is|are) (?:the )?(?:state|status|completed tasks)|"
    r"(?:is|are) (?:now )?(?:required|allowed|held|included|applied))\b"
)
_CONTEXT = re.compile(
    r"\b(?:after|during|upon|before|in the course of|после|до начала|"
    r"при (?:сверке|проверке|разборе|переходе)|на этапе|в ходе)\b"
)
_PAST = re.compile(
    r"\b(?:had|did|was|were|went|kept|applied|held|came|included|meant|took|"
    r"required|became|allowed|showed|found|remained|led|"
    r"предусмотрели|разошлись|произошли|мог(?:ла|ли|ло)?|"
    r"(?:отправил|означал|определял|задавал|советовал|изменил|применял|"
    r"зафиксировал|требовал|подтвердил|разрешал|составил|сохранил|"
    r"входил|включал|поддержал|появил|показал|предусматривал)[аои]?(?:ся|сь)?)\b"
)
_ASK = re.compile(
    r"\b(?:what|why|which|when|where|how|who|что|как\w*|сколько|"
    r"насколько|почему|зачем|когда|где|чем|откуда)\b"
)
_TASK = re.compile(r"[a-z]{2,12}-\d+(?:\.\d+){0,3}[a-z]?")


def documented_event(text: str, parts: list[str], *, dated: bool) -> bool:
    """Input is normalized. The caller handles explicit scope and present intent."""
    if not _ASK.search(text) or _INSTRUCTION.search(text):
        return False
    refs = references(text)
    tasks = [ref for ref in refs if _TASK.fullmatch(ref)]
    if (
        tasks
        and _RULE.search(text)
        and (
            _DOCUMENT.search(text)
            or any(key.startswith("adr-") for key in tasks)
            or _CONTEXT.search(text)
        )
    ):
        return len(parts) < 2 or all(
            _PAST.search(p)
            or _RULE.search(p)
            or _DOCUMENT.search(p)
            or re.search(r"\b(?:what happens|what must|при каких условиях)\b", p)
            for p in parts
        )
    if not (_CONTEXT.search(text) or dated or refs or revisions(text, query=True)):
        return False
    clauses = parts or [text]
    return all(_PAST.search(part) for part in clauses)
