"""Recognize retrospective questions without treating a task ID as consent."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .retrieval_references import references, revisions
from .retrieval_time import parse_time

# These are requests about a documented decision, not an instruction to
# operate on today's installation. Keep the two vocabularies independent.
_DOCUMENT = re.compile(
    r"\b(?:decision|workflow|policy|contract|specification|receipt|report|"
    r"решени[еяию]|регламент\w*|контракт\w*|политик[аиуе]|спецификаци\w*|отчет[аеу]?)\b"
)
_RULE = re.compile(
    r"\b(?:предписыва\w+|регламентиру\w+|разреша\w+|допуска\w+|определя\w+|"
    r"предусмотр\w+|требу\w+|назначает|согласно|по условиям|в рамках|"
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
    r"предусмотрели|разошлись|произошли|мог(?:ла|ли|ло)?|оставал(?:ся|[аои]сь)|"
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
_RECORDED_IN = re.compile(
    r"\b((?:was|were) (?:recorded|reported|documented) in (?:the )?[a-z]+\d+ )"
    r"current (?=(?:[a-z]+ ){0,2}(?:checkpoint|report|record)\b)"
)
_RECORD = re.compile(r"\b(?:в (?:записи|отчете|протоколе|сводке|журнале)|по итогам)\b")
_REPORTED = re.compile(r"\b(?:отмечен|указан|зафиксирован|записан|перечислен)[аоы]?\b")
_CLOSED_SESSION = re.compile(
    r"\b(?:closure|completed|closed|past|previous) (?:session|run|review)\b"
)
_INABILITY = re.compile(r"\bcould(?:n't| not| [^,;?!]{1,80} not)\b")
_COMPLETED = re.compile(
    r"\b(?:(?:рекомендовал|посоветовал|предложил|трактовал|интерпретировал|"
    r"обработал|выполнил|потребовал|требовал|упоминал|описывал|приводил|"
    r"перечислил|подтвердил|зафиксировал|записал|выдал|дал|отметил|сообщил|"
    r"отразил|объяснил|сопровождал|передал|построил|добавил|закрыл|отправил|"
    r"проверил|опубликовал|просмотрел|измерил|доставил|восстановил)[аои]?(?:ся|сь)?|(?:произо|про)ш(?:ел|л[аои])|"
    r"занесли|внесли|привели|вошли|сочли|нашли|принесли|"
    r"выш(?:ел|л[аои])|запустил(?:ся|[аои]сь)|оказал(?:ся|[аои]сь)|"
    r"распределил(?:ся|[аои]сь)|насчитал[аои]?|ограничил[аои]?|разрешил[аои]?|"
    r"избежали|выставляли|вырос(?:л[аои])?|завершил(?:ся|[аои]сь)|"
    r"passed|failed|fed|accompanied|followed|preceded|happened|"
    r"returned|reported|recorded|completed|ran|gave|took|showed|found|"
    r"produced|counted|reached|grew|shipped|received|delivered|purged|finished|covered(?! by\b))\b"
)
_NON_PAST = re.compile(
    r"\b(?:is|are|does|do|can|must|needs?|requires?|remains?|going to|what to|where to|"
    r"можно|надо|нужн\w*|предстоит|работает|требуется|остается|"
    r"действует|показывает|содержит|возвращает|доступ(?:ен|на|но|ны)|qualif(?:y|ies)|"
    r"как (?:теперь )?[а-я]+ти|где [а-я]+ти)\b"
)
_ATTRIBUTIVE = re.compile(
    r"\b(which|how many|the|of|about|for|all|any) "
    r"(?:[a-z]+ly )?(?:passed|failed|reported|recorded|completed|returned|covered|produced|counted|shipped|received|delivered|purged|finished) "
    r"(?!(?:after|before|during|on|in|at|with|under|for|when|by|because|from|without)\b)(?=[a-z])"
)
_PAST_RECOMMENDATION = re.compile(
    r"^(?:где|что|как|куда|когда) предлагалось (?:[а-я]+ ){0,2}[а-я]+ть(?:ся)?\b"
)
_WORK_OUTCOME = re.compile(
    r"^(?:(?:which|what) (?:[\w-]+ ){1,4}marked (?:the|an?|this|that) |"
    r"how many (?:[\w-]+ ){1,6}qualified for )\w"
)
_OPENING = re.compile(
    r"^(?:who (?:first )?(?:opened|closed|founded|launched|established)|"
    r"(?:где|когда|почему) (?:впервые )?(?:открыл|закрыл)(?:ся|ась|ось|ись))\b"
)


# Only a grammatical subject can license an English simple past here.
# A determiner or pronoun after the verb excludes prenominal adjectives
# ("which painted doors") and most reduced relatives ("doors painted red").
_SUBJECT_PAST = re.compile(
    r"^(?:who |what |(?:which|what|how many) (?:(?!(?:who|that|which)\b)[a-z]+ ){1,5})"
    r"(?:[a-z]+ly )?(?:[a-z]{3,}ed|made|held|found|brought|took|kept|paid|became|"
    r"led|drew|won|gave|saw|sold|wrote|built|lost|broke|left|ran|sang|sent|chose) "
    r"(?:(?:(?:in |out )?(?:for |of ))?(?:the|an?|this|that|its|their|our|it|them)|"
    r"over)\b"
)
# A small set of unambiguous event predicates covers common intransitive
# forms used with a calendar year. Keep this allowlist narrow because a bare
# past participle can be an attributive modifier ("which files uploaded in
# 2002"), and that wording must not widen an otherwise current search.
_DATED_EVENT_PAST = re.compile(
    r"^(?:who|what|which|how many) "
    r"(?:(?!(?:who|that|which)\b)[a-z]+ ){0,5}"
    r"(?:succeeded|failed|passed|arrived|departed|opened|closed|completed|finished|"
    r"changed|moved|joined|returned|reported|recorded|ran|won|built|sold|wrote|"
    r"used|applied|selected|approved|protected|restored|migrated|switched|"
    r"decided|replaced|added|fixed|tested|deployed|recovered)\b"
)
# Without a following object, a past participle can modify the subject
# ("files uploaded in ..."). Require an intransitive event in that form.
_INTRANSITIVE = re.compile(
    r"^(?:which|what) (?:[a-z]+ ){1,4}"
    r"(?:failed|stopped|broke|halted|landed|arrived|departed|vanished|fell) "
    r"(?:at|on|during|in)\b"
)
# The Russian past marker follows the stem vowel and takes gender, number
# and reflexive endings. Do not treat a noun in a prepositional phrase or
# an interrogative noun group as the predicate.
_RUSSIAN_PAST = re.compile(
    r"\b(?:[а-я]{3,}(?:ал|ил|ял|нул)(?:ся|[аои](?:сь)?)?|наш(?:ел|л[аои])|"
    r"(?:от|при|у|вы|пере|про|до)?вез(?:ли|ла|ло)|начал(?:ся|ась|ось|ись)|"
    r"звали|случил(?:ся|ась|ось|ись)|произош(?:ел|ла|ло|ли))\b"
)
_NOUN_CONTEXT = re.compile(
    r"\b(?:где|как|что|за|в|на|от|из|для|у|с|по|о|без|до|про|через|како[йе]|какие|какая|какую|"
    r"чей|чья|сколько|этот|эта|это|эти|[а-я]+(?:ый|ой|ая|ые|ое|ую|ого|ых)) $"
)
_NON_PREDICATE = re.compile(
    r"\b(?:котор[а-я]+|если|бы|(?:кто|что) угодно|"
    r"[а-я]{3,}(?:ет|ют|ит|ят|ут|ат)(?:ся)?|[а-я]+ть(?:ся)?|"
    r"about|whose|that (?:we|they|you)|whether|supposing|assuming)\b"
)


def dated_predicate(clause: str) -> bool:
    """Recognize a past predicate only inside a separately dated question."""
    # Keep a noun boundary before a predicate. Removing a quoted name
    # entirely can put a preceding adjective next to the verb.
    wording = " ".join(re.sub(r'«[^»]+»|"[^"]+"', " subject ", clause).split())
    if _NON_PREDICATE.search(wording):
        return False
    if (
        _SUBJECT_PAST.match(wording)
        or _DATED_EVENT_PAST.match(wording)
        or _INTRANSITIVE.match(wording)
        or re.match(
            r"^(?:what|when|who|why|where|how|which) did \w", wording
        )
    ):
        return True
    if not re.match(
        r"^(?:(?:по|с|в|на|из|из-за|к) )?(?:кто|что|чего|где|когда|почему|зачем|"
        r"куда|откуда|как[а-я]*|сколько|чем|кому|кого)\b",
        wording,
    ):
        return False
    return any(
        (not _NOUN_CONTEXT.search(wording[:match.start()])
         or (wording.startswith("как ") and match[0] == "звали")
         or (wording.startswith("что ") and match[0] in {"случилось", "произошло"}))
        for match in _RUSSIAN_PAST.finditer(wording)
    )


def recorded_outcome(part: str) -> bool:
    """Distinguish a reported recommendation or result from a noun modifier."""
    wording = _NAME.sub(" ", part)
    if _PAST_RECOMMENDATION.match(wording):
        return bool(_CONTEXT.search(wording))
    return bool(_WORK_OUTCOME.match(wording) and references(part))


def future_date(text: str) -> bool:
    intent = parse_time(text)
    return bool(intent and any(day > datetime.now(timezone.utc).date() for day in intent.dates))


def event_wording(text: str) -> str:
    """Keep identifier components and destinations out of temporal cues."""
    wording = _NAME.sub(" ", text)
    if _COMPLETED.search(wording):
        return _RECORDED_IN.sub(r"\1", _DESTINATION.sub(" ", wording))
    return text


def _completed_predicate(clause: str) -> bool:
    # "How many failed tests" describes tests. "How many tests failed"
    # asks for an event. Only the latter establishes a past predicate.
    predicate = _ATTRIBUTIVE.sub(r"\1 ", clause)
    # Short participles can describe a setting. Require a report in that
    # same clause. Modal inability likewise needs a finished event.
    return bool(
        _COMPLETED.search(predicate)
        or (_RECORD.search(clause) and _REPORTED.search(clause))
        or (_CLOSED_SESSION.search(clause) and _INABILITY.search(clause))
    )


def _completed_question(text: str, parts: list[str]) -> bool:
    # Keep a finished session attached to its question. Its modal verb
    # alone would be ambiguous between a past limitation and a proposal.
    clauses = parts or [text]
    if (
        len(clauses) > 1
        and not _ASK.search(clauses[0])
        and text.startswith(clauses[0] + ",")
    ):
        header = clauses[0]
        if re.match(r"^(?:during|in|after)\b", header) and _CLOSED_SESSION.search(
            header
        ):
            clauses = [", ".join(clauses[:2]), *clauses[2:]]
        elif re.match(r"^(?:with|under|for|in)\b", header) and references(header):
            clauses = clauses[1:]
    if _NON_PAST.search(text):
        return False
    completed = False
    for clause in clauses:
        wording = _NAME.sub(" ", clause)
        if not (
            _ASK.search(wording)
            or wording.startswith("did ")
            or (completed and re.match(r"^[а-я]{3,}л[аои]?(?:ся|сь)? ли\b", wording))
        ):
            return False
        if _completed_predicate(wording):
            completed = True
        elif _OPENING.match(wording):
            year = datetime.now(timezone.utc).year
            if future_date(text) or any(
                int(value) > year for value in re.findall(r"\b[12]\d{3}\b", text)
            ):
                return False
            completed = True
        elif recorded_outcome(clause):
            # A reference in one question cannot date an unrelated question.
            if len(clauses) > 1 and not all(references(p) for p in clauses):
                return False
            if future_date(text):
                return False
            completed = True
        elif not (_PAST.search(wording) or re.search(r"\bбыл[аои]?\b", wording)):
            return False
    return completed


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
            or (_DOCUMENT.search(p) and not _NON_PAST.search(p))
            or re.search(r"\b(?:what happens|what must|при каких условиях)\b", p)
            for p in parts
        )
    if not (_CONTEXT.search(text) or dated or refs or revisions(text, query=True)):
        return False
    clauses = parts or [text]
    return all(_PAST.search(part) for part in clauses)
