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
    r"\b(?:what|why|which|when|where|how|who|что|кто|как\w*|сколько|"
    r"насколько|почему|зачем|когда|где|чем|откуда)\b"
)
_TASK = re.compile(r"[a-z]{2,12}-\d+(?:\.\d+){0,3}[a-z]?")
_NAME = re.compile(r"\b\w+(?:[-.]\w+)+\b|`[^`\n]+`")
_DESTINATION = re.compile(
    r"\b(?:занесли|внесли|записали|перенесли|добавили) в актуальн(?:ые|ую|ый) "
    r"(?=документ\w*|отчет\w*|реестр\w*|таблиц\w*|сводк\w*)"
)
_COMPLETED = re.compile(
    r"\b(?:(?:рекомендовал|посоветовал|предложил|трактовал|интерпретировал|"
    r"обработал|выполнил|потребовал|требовал|упоминал|описывал|приводил|"
    r"перечислил|подтвердил|зафиксировал|записал|выдал|дал|отметил|сообщил|"
    r"отразил|объяснил|сопровождал)[аои]?(?:ся|сь)?|(?:произо|про)ш(?:ел|л[аои])|"
    r"занесли|внесли|привели|вошли|сочли|нашли|принесли|"
    r"passed|failed|fed|accompanied|followed|preceded|happened|"
    r"returned|reported|recorded|completed|ran|gave|took|showed|found)\b"
)
_NON_PAST = re.compile(
    r"\b(?:is|are|does|do|can|must|needs?|requires?|remains?|going to|what to|where to|"
    r"можно|надо|нужн\w*|предстоит|работает|требуется|остается|"
    r"действует|показывает|содержит|возвращает|доступ(?:ен|на|но|ны)|qualif(?:y|ies)|"
    r"как (?:теперь )?[а-я]+ти|где [а-я]+ти)\b"
)
_ATTRIBUTIVE = re.compile(
    r"\b(which|how many|the|of|about|for|all|any) "
    r"(?:[a-z]+ly )?(?:passed|failed|reported|recorded|completed|returned) "
    r"(?!(?:after|before|during|on|in|at|with|under|for|when|by|because|from|without)\b)(?=[a-z])"
)


def event_wording(text: str) -> str:
    """Keep identifier components and destinations out of temporal cues."""
    wording = _NAME.sub(" ", text)
    return _DESTINATION.sub(" ", wording) if _COMPLETED.search(wording) else text


def _completed_question(text: str, parts: list[str]) -> bool:
    # A leading prepositional phrase may be split off as a separate part.
    # Only skip it if it names a work item and contains no question.
    clauses = parts or [text]
    if (
        len(clauses) > 1
        and re.match(r"^(?:with|under|for|in)\b", clauses[0])
        and references(clauses[0])
        and not _ASK.search(clauses[0])
        and text.startswith(clauses[0] + ",")
    ):
        clauses = clauses[1:]
    # "How many failed tests" describes tests. "How many tests failed"
    # asks for an event. Only the latter establishes a past predicate.
    wording = [_ATTRIBUTIVE.sub(r"\1 ", _NAME.sub(" ", clause)) for clause in clauses]
    if _NON_PAST.search(text) or not any(_COMPLETED.search(p) for p in wording):
        return False
    return all(
        _ASK.search(p) and (_COMPLETED.search(p) or _PAST.search(p)) for p in wording
    )


def documented_event(text: str, parts: list[str], *, dated: bool) -> bool:
    """Input is normalized. The caller handles explicit scope and present intent."""
    # "перед тем, как ..." introduces the purpose of a past recommendation.
    prompt = re.sub(r"\bперед тем,? как\b", "перед", text)
    if not _ASK.search(text) or _INSTRUCTION.search(prompt):
        return False
    if _completed_question(text, parts):
        return True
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
