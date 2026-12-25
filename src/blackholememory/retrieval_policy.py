"""Plan a single authorized search and distinguish recall from completeness."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

from .retrieval_admission import clause_allowance, under_pressure
from .retrieval_conditions import mismatched_condition
from .retrieval_scope import resolve_history_scope
from .retrieval_inflection import display_name_query, inflected_pair_query
from .retrieval_clause_retry import (
    bounded_additions,
    extend_batch,
    retry_target,
    supporting_rows,
)
from .retrieval_clause_sources import (
    clause_queries,
    protect_pair,
    reference_candidate,
    same_passage,
    usable,
)
from .retrieval_event_intent import _NAME, dated_predicate, documented_event, event_wording
from .retrieval_structured import structured_evidence
from .retrieval_references import references, revisions
from .retrieval_check_evidence import check_evidence
from .retrieval_paired_counts import paired_counts
from .retrieval_clause_hints import admit_hints
from .retrieval_counters import counter_request
from .retrieval_readings import check_span
from .retrieval_time import assess_time, expand_calendar_years, rank_temporal
from .retrieval_parts import (
    _project,
    assess_parts,
    evidence_window,
    supported_tail,
    verified_refusal,
    rank_parts,
    split_parts,
    release_size,
    _passage,
)
from .retrieval_evidence import strip_questions
from .retrieval_language import _concepts, _words
from .retrieval_history_noise import knowledge_first
from .retrieval_supporting import _valid_grade, supporting_answer
from .retrieval_clauses import (
    clause_candidate,
    local_evidence,
    rank_clause,
    reserve_reading,
    supported_pair,
)

_LOG = logging.getLogger(__name__)
_CLAUSE_BUDGET = 8.0
_CLAUSE_DEADLINE = 9.0


def _clause_budget(elapsed: float, missing: int) -> float:
    """Share one deadline across the queue, parallel lookups and page retry."""
    if not missing:
        return 0.0
    # Leave late requests bounded even when several lookups are queued.
    allowance = 4.0 + min(missing, 4)
    return max(0.0, min(_CLAUSE_BUDGET, allowance, _CLAUSE_DEADLINE - elapsed))


_PAST = re.compile(
    r"\b(?:ранее|раньше|тогда|изначально|прежде|в прошлом|истори(?:я|ю|и) (?:решений|изменений|проекта)|"
    r"как было|что было|до перехода|предыдущ(?:ая|его|ей|ую|ий|ем)|"
    r"previously|formerly|originally|back then|in the past|what was|how did|historical decisions?)\b"
)
_HISTORY_ANCHOR = re.compile(
    r"\b(?:ранее|раньше|тогда|изначально|прежде|в прошлом|истори[июя]|до перехода|"
    r"во время (?:выпуска|аудита|перехода)|в ходе (?:проверки|аудита|миграции)|"
    r"previously|formerly|originally|back then|in the past|historical|"
    r"20\d\d(?:-\d\d-\d\d)?|\d{1,2}\.\d{1,2}\.\d{4})\b"
)
_EVENT = re.compile(
    r"\b(?:почему|зачем|когда|как|чем|чего|чему|что|кто|кого|кому|куда|откуда|како\w+|каки\w+|какая|какую|где|сколько|скольких|скольким|why|when|what|how|which|where|who)\b"
)
_ACTION = re.compile(
    r"\b(?:решили|сделали|вынесли|заменили|добавили|меняли|переименовали|изменил\w*|выбрали|"
    r"отказались|перестал\w*|вернул\w*|перешли|ввели|исправили|объединили|реализовали|закрепили|утвердили|"
    r"был[аои]?|работал[аои]?|использовал\w*|сохранили|потребовал\w*|понадобил\w*|"
    r"проверял\w*|устранили|выпустили|оставили|выяснили|отличал\w*|поменял\w*|"
    r"перенесли|договорились|пришлось|остал\w*|произошл\w*|показал[аои]?|приняли|"
    r"определили|определяли|отнесли|отвели|распорядились|назначили|выделили|завершили|"
    r"проверили|обнаружили|подтвердили|включили|отключили|запретили|разрешили|зафиксировали|"
    r"предложили|отложили|закрыли|признали|нашли|удалили|выявили|настроили|провели|"
    r"установили|получили|выяснилось|привело|помогло|потребовалось|"
    r"называл\w*|назвали|стали|ограничили|насчитали|разрешалось|закрепили|вернулись|охватил[аио]?|"
    r"вызвал[аои]?|обусловил[аои]?|заставил[аои]?|повлиял[аои]?|привел[аои]?|"
    r"добились|достигли|закончился|закончил[аои]сь|завершился|завершил[аои]сь|"
    r"предпочли|отклонили|разделили|обосновали|"
    r"was|were|did|decided|replaced|changed|switched|added|fixed|migrated|introduced|"
    r"removed|edited|launched|sold|returned|reinstated|dropped|"
    r"brought(?:\s+\w+){0,2}\s+back|caused|drove|prompted|motivated|chose|led to|resulted in|triggered|resolved|achieved)\b"
)
_PRESENT = re.compile(
    r"\b(?:сейчас|сегодня|теперь|текущ\w+|актуальн\w+|currently|today|now|current|latest)\b"
)
_IN_MONTH = (
    r"январе|феврале|марте|апреле|мае|июне|июле|августе|сентябре|октябре|ноябре|декабре|"
    r"january|february|march|april|may|june|july|august|september|october|november|december"
)
_MONTH = re.compile(
    rf"\b(?:{_IN_MONTH}|"
    r"января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря|"
    r"(?:январск|февральск|мартовск|апрельск|майск|июньск|июльск|августовск|сентябрьск|октябрьск|ноябрьск|декабрьск)\w+)\b"
)
_MONTH_PHRASE = re.compile(rf"\b(?:в|in)\s+(?:{_IN_MONTH})\b")


# Require both an event frame and a past action. A month in a filename,
# an upcoming deadline or a question about a current release is not enough.
_EVENT_FRAME = re.compile(
    r"\b(?:при (?:выпуске|подготовке|закрытии|обновлении|переходе|разборе)|"
    r"во время|в ходе|после (?:миграции|перехода|выпуска)|на этапе|в рамках|"
    r"в релизе|к выпуску|впервые|на момент|during|upon release)\b"
)
_PAST_VERB = re.compile(
    r"\b(?!(?:модели|детали|панели|недели|каналы|профили|правило|начало)\b)"
    r"(?:[а-я]{3,}(?:ал|ил|ял|ел|нул)(?:[ио](?:сь)?|[аи]сь|ся)|"
    r"(?:реагировал|поддерживал|обрабатывал|менял|показывал|сохранял|разрешал|"
    r"выполнял|переносил|возвращал|фиксировал|включал|занимал|сообщал|проверял|"
    r"содержал|застревал|запускал|отклонял|распространял|восстанавливал)(?:[аои])?(?:ся|сь)?|"
    r"обошлись|разобрались|справились|"
    r"стал[аои]?|удалось|смогли|вошли|нашли|внесли|принесли|ввели|"
    r"задал[аои]?|был[аои]?|пришлось|изменилось|достигли)\b"
)
_FUTURE_REQUEST = re.compile(
    r"\b(?:будущ\w+|предстоящ\w+|завтра|планируется|запланирован\w*|"
    r"следующ\w+ (?:месяц\w*|год\w*|недел\w*)|upcoming|tomorrow|next (?:week|month|year))\b"
)
_PAST_QUESTION = re.compile(r"\b[а-я]{3,}л[аои]?(?:ся|сь)? ли\b")
_DATED_REFERENCE = re.compile(
    r"\b(?:согласно|по итогам|по результатам|по данным)\s+(?:проверки|проверке|аудит[ау]|"
    r"отчет[ау]|обзор[ау]|испытаний|решени[яю])\b|\bпринят(?:ому|ой|ом|ым|ого)\b"
)
_CURRENT_REQUEST = re.compile(
    r"\b(?:будет|будут|собираемся|следует|предстоит|стоит ли|"
    r"will|should|would|how (?:can|do) (?:we|i)|why (?:does|is))\b"
)
_PAST_RESULT = re.compile(
    r"\b(?:занял[аои]?|вернул[аои]?|прош(?:ел|л[аои])|зафиксировал[аои]?|"
    r"подтвердил[аои]?|завершил[аои]?|сочли|выдал[аои]?|получил[аои]?|"
    r"разрешал[аои]?|действовал[аои]?|охватывал[аои]?|применял[аои]сь|имел[аои]?|"
    r"took|returned|reported|recorded|passed|happened|differed|completed)\b"
)
_BARE_OBJECT = re.compile(
    r"(?:какую|какой|какие|сколько)\s+(?:верси[юи]|статус|параметр[ы]?|значени[яе]|"
    r"результат[ы]?|число|количество|объем|размер|время)(?:\s+[\w.-]+){0,3}"
)
_PRESENT_ACTION = re.compile(
    r"\b(?:\w+ть(?:ся)?|можно|надо|нужн\w*|есть|работает|используется|выбрать|подходит|"
    r"показывает|возвращает|can|is|are|does|do|need|please)\b"
)


def _past_event(text: str, parts: list[str], anchored: bool) -> bool:
    """Resolve elliptical event questions without widening an unrelated clause."""
    if _PRESENT.search(text):
        return False
    revision = bool(
        revisions(text, query=True)
        and re.search(r"\b(?:commit|revision|коммит\w*|ревизи\w*)\b", text)
    )
    if revision and not parts and re.fullmatch(r"could\b[^?!.]{1,400}\?", text):
        return not re.search(r"\b(?:we|i|you|please|now|tomorrow)\b", text)
    if (
        not parts
        and _EVENT.search(text)
        and re.search(
            r"\bзапланировали после (?:окончания|завершения|закрытия|проверки|выпуска)\b",
            text,
        )
    ):
        return True
    if not (anchored or revision or references(text)):
        return False
    clauses = parts or [text]
    if not (_EVENT.search(text) or _PAST_QUESTION.search(text)):
        return False

    def past(part: str) -> bool:
        # "What is the reported value?" asks for current state. A past
        # participle by itself cannot change the search scope.
        if re.search(r"\b(?:доступ(?:ны|на|ен|но)|хранятся|лежит|лежат|находятся|работает)\b", part):
            return False
        if re.search(r"\b(?:is|are|does|do|can)\b", part) and not re.search(
            r"\b(?:did|was|were)\b", part
        ):
            return False
        return bool(
            _ACTION.search(part)
            or _PAST_VERB.search(part)
            or (
                len(clauses) > 1
                and _EVENT.search(part)
                and references(part)
                and re.search(r"\b[а-я]{3,}(?:ивал|ывал|ировал)[аои]?(?:ся|сь)?\b", part)
                and not _PRESENT_ACTION.search(part)
            )
            or _PAST_RESULT.search(part)
            or _PAST_QUESTION.search(part)
        )

    if all(past(p) for p in clauses):
        return True
    if len(clauses) != 2 or re.search(r"[?!].*\w", text):
        return False
    left, right = clauses
    if past(left) and right.strip(" ?.") in {"почему", "зачем", "why"}:
        return True
    return bool(
        past(right)
        and _BARE_OBJECT.fullmatch(left)
        and not _PRESENT_ACTION.search(left)
    )


_YEAR_EVENT = re.compile(
    r"\b(?:rode|won|flew|swam|built|sold|wrote|sang|taught|raised|collected|gathered|"
    r"reopened|removed|edited|launched|sold|opened|closed|returned|reinstated|"
    r"dropped|brought back|when did (?:[\w-]+ ){1,8}reopen|who cut|"
    r"(?:при|у|за|до|под)ш(?:ел|л[аои])|"
    r"arrived|departed|attended|joined|relocated|moved (?:in|into|from|to|out)|"
    r"(?:собрал|выиграл|победил|проехал|построил|открыл|заработал|перенесл|переехал|"
    r"посадил|провел|успел|посетил|приехал|уехал|привезл|доставил|принял|выпустил|прожил|"
    r"перевезл|прижил|основал|создал|закрыл|появил|начал|зажгл|стартовал|"
    r"завершил|финишировал|отправил|прибыл|впервые показал)[аио]?(?:ся|сь)?)\b"
)
_CALENDAR_YEAR = re.compile(
    rf"\b(?:(?:(?:in|during|at|on|for)(?: the| its)?|в|на)(?: (?:{_IN_MONTH}))?|осенью|весной|зимой|летом) "
    r"([1-9]\d{3})(?:\s+год[ау]\b|"
    r"(?=$|[?!,;]|\.(?!\w)|\s+))"
)
_NARRATIVE_YEAR = re.compile(
    r"\b(?:in (?:the )?(?:spring|summer|autumn|fall|winter) of "
    r"(?=[1-9]\d{3}(?:$|[?!,;]|\.(?!\w)| ))|"
    r"(?:the |[a-z]+['’]s? )(?=[1-9]\d{3} (?!build|release|version|issue|ticket|model|update)[a-z])|"
    r"(?<![\w.-])(?=[1-9]\d{3} год[ау]?\b))([1-9]\d{3})\b"
)
# Require a subject and an object for English predicates that also occur
# as modifiers in queries such as "which hosted services".
_NARRATIVE_ACTION = re.compile(
    r"\b(?:(?:which|what|how many) (?:[a-z]+ ){1,6}|who )"
    r"(?:(?:hosted|marked) (?:the|an?|this|that)|made it)\b|"
    r"\b(?:проходил[аои]?|(?:во)?ш(?:ел|л[аои]))\b"
)
_RELATIVE_PAST = re.compile(
    r"\b(?:вчера|позавчера|на прошлой неделе|в прошлом (?:месяце|году)|"
    r"прошл(?:ой (?:весной|осенью|зимой)|ым летом)|"
    r"(?:(?:\d{1,3}|один|одну|два|две|три|четыре|пять|несколько) )?"
    r"(?:день|дня|дней|неделю|недели|недель|месяц(?:а|ев)?|год[а]?|лет) назад|"
    r"yesterday|last (?:week|month|year|spring|summer|autumn|fall|winter)|"
    r"(?:\d{1,3}|an?|one|two|three|four|five|several) (?:days?|weeks?|months?|years?) ago)\b"
)
_NON_EVENT = re.compile(
    r"\b(?:if|suppose|scenarios?|hypothetical|simulation|imagine|settings?|configuration|"
    r"how to|where to|must|needs?|requires?|maintains?|manages?|defaults?|"
    r"если|бы|представим|сценари\w*|симуляци\w*|настройк\w*|конфигураци\w*|"
    r"хранится|находится|находятся|использует|требуется|по умолчанию|доступ(?:ны|на|ен|но))\b"
)
_NOT_FINISHED = re.compile(
    r"\b(?:planned|scheduled|expected|proposed|intended|going to|might|could|would|"
    r"next|still|live|owns|leads|uses|runs|holds|stores|keeps|supports|plan(?:s)? to|план\w*|запланир\w*|ожида\w*|долж\w*|буд\w*|"
    r"предстоит|собираются|работает|остается|стоит ли|по-прежнему|хранятся|действует)\b"
)


def _calendar_event(text: str, parts: list[str]) -> bool | None:
    """A past calendar year can date coordinated events, never an unrelated request."""
    expanded = expand_calendar_years(text)
    ordinal = expanded != text
    if ordinal:
        text = expanded
        parts = [expand_calendar_years(part) for part in parts]
    wording = _NAME.sub(" ", text)
    years = _CALENDAR_YEAR.findall(text)
    relative = _RELATIVE_PAST.search(wording)
    has_year = re.search(r"(?<!\d)[1-9]\d{3}(?!\d)", text)
    predicates = [
        bool((has_year or relative) and dated_predicate(_NAME.sub(" ", part)))
        for part in (parts or [text])
    ]
    grammatical = any(predicates)
    narrative = _NARRATIVE_ACTION.search(wording) or grammatical
    if narrative:
        years.extend(_NARRATIVE_YEAR.findall(wording))
    if (ordinal or relative) and re.search(
        r"\b(?:котор[а-я]+|кто отвечает|кто следит|происходит|"
        r"who (?:owns|runs|manages|uses)|whose|that (?:we|they|you))\b", wording
    ):
        return False
    if (grammatical or relative or ordinal) and re.search(
        r"\b(?:release|version|build|issue|ticket|model|update|plans?|hypothesis|"
        r"верси\w*|релиз\w*|сборк\w*|гипотез\w*|предполож\w*)\b", text
    ) and not re.search(r"\b(?:removed|reinstated|returned|dropped|brought back)\b", text):
        return False
    if years and _NOT_FINISHED.search(text):
        return False
    if not (
        relative
        or ordinal
        or _YEAR_EVENT.search(text)
        or (narrative and years)
        or grammatical
        or (years and _ACTION.search(text))
    ):
        return None
    if (years or relative) and _NON_EVENT.search(text):
        return False
    if not years and not relative:
        # A release number or issue suffix cannot serve as a calendar anchor.
        if re.search(
            r"\b(?:january|february|march|april|may|june|july|august|"
            r"september|october|november|december|январ\w*|феврал\w*|март\w*|"
            r"апрел\w*|ма\w*|июн\w*|июл\w*|август\w*|сентябр\w*|октябр\w*|"
            r"ноябр\w*|декабр\w*)\s+\d{1,2}[, ]+\d{4}\b",
            text,
        ):
            return None
        return False if re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", text) else None
    if any(int(year) >= datetime.now(timezone.utc).year for year in years):
        return False
    if any(p.search(text) for p in (
        _PRESENT, _FUTURE_REQUEST, _CURRENT_REQUEST, _NOT_FINISHED,
    )):
        return False
    action_text = re.sub(r'«[^»\n]{1,80}»|"[^"\n]{1,80}"', " ", text)
    if _PRESENT_ACTION.search(re.sub(r"\bуспел[аои]? [а-я]+ть\b", "", action_text)) and not _ACTION.search(text):
        return False
    # Paired interrogatives share a single predicate and date. Keep the
    # split for answer coverage, but assess the scope of the whole question.
    paired = re.match(
        r"^(?:откуда и куда|куда и откуда|где и когда|когда и где|"
        r"when and where|where and when|from where and to where)\b", text
    )
    if paired and len(parts) == 2 and parts[0] in {
        "откуда", "куда", "где", "когда", "when", "where", "from where"
    }:
        parts = []
        predicates = [grammatical]
    clauses = parts or [text]
    for index, clause in enumerate(clauses):
        # A previous question, unlike a conjunction, cannot supply a missing date.
        shares_subject = (
            index == 0 and len(clauses) == 2 and _CALENDAR_YEAR.search(clauses[1])
            and re.fullmatch(r"(?:откуда|где|когда|куда) [а-я]+(?:л|лся|лась|лись|лось|ли|ла|ло)", clause)
        )
        wording = _NAME.sub(" ", clause)
        dated = (
            _CALENDAR_YEAR.search(clause)
            or _RELATIVE_PAST.search(wording)
            or (narrative and _NARRATIVE_YEAR.search(wording))
        )
        if not dated and (
            re.search(r"[?;]\s*\w", text)
            or (not index and not shares_subject)
        ):
            return False
        event_question = _EVENT.search(wording) or re.match(r"^(?:was|were|did)\b", wording)
        if not event_question or not (
            _YEAR_EVENT.search(wording)
            or _ACTION.search(wording)
            or _NARRATIVE_ACTION.search(wording)
            or _PAST_RESULT.search(wording)
            or predicates[index]
        ):
            return False
    return True


def historical_question(query: str) -> bool:
    """A version, a timestamp, or the word 'history' alone is not consent."""
    if not query or len(query) > 1024:
        return False
    text = " ".join(query.casefold().replace("ё", "е").split())
    # A relative clause inside the introduction can describe an old report
    # while the actual question asks about a present setting.
    intro = re.match(
        r"^(?:in|during|at the (?:time|close|end|start) of)\b[^,;?]{1,140}"
        r"\b(?:that|which)\b[^,;?]{1,80},\s*(?=(?:which|where|how|what|who)\b)",
        text,
    )
    if intro and not historical_question(text[intro.end() :]):
        return False
    # A relative clause can identify the object of a present-day lookup.
    # Its past verb must not widen the scope of the main request.
    if re.search(
        r"^(?:где|какие|что|как)\b[^,;?!]{0,90}\b(?:есть|находится|находятся|"
        r"лежат|лежит|хранятся|хранится|доступны)\b[^,;?!]*,\s*котор\w+\b|"
        r"^(?:where|what|which) (?:is|are)\b[^;?!]{1,100}\b(?:that|which|we)\b",
        text,
    ):
        return False
    # A past-tense subordinate clause often describes the setup of a current
    # problem. Do not let it switch every other clause to session history.
    if (
        _FUTURE_REQUEST.search(text) or _CURRENT_REQUEST.search(text)
    ) and not _PAST.search(text):
        return False
    month = bool(_MONTH.search(text))
    frame = bool(_EVENT_FRAME.search(text))
    anchored = bool(_HISTORY_ANCHOR.search(text)) or month or frame
    parts = [part.casefold().replace("ё", "е") for part in split_parts(query)]
    calendar = _calendar_event(text, parts)
    if calendar is not None:
        return calendar
    if parts and any(_PRESENT.search(event_wording(part)) for part in parts):
        # A separate current-state question must not inherit another
        # clause's historical scope, even after an explicit "previously".
        return False
    if parts and all(historical_question(part) for part in parts):
        return True
    if parts and any(
        re.match(r"^(?:(?:what|where|which|how|who) )?(?:is|are|does|do|can)\b", part)
        or _CURRENT_REQUEST.search(part) or _FUTURE_REQUEST.search(part)
        for part in parts
    ):
        return False
    if not _PRESENT.search(event_wording(text)) and documented_event(
        text, parts, dated=month
    ):
        return True
    if _past_event(text, parts, anchored):
        return True
    if parts and not month:
        # A cause, the fix and its outcome can each be a separate question.
        # A single past-tense setup cannot opt the other questions into history.
        return not _PRESENT.search(text) and all(
            _EVENT.search(part) and _ACTION.search(part) for part in parts
        )
    if _PAST.search(text):
        return True
    dated_reference = (
        month
        and _DATED_REFERENCE.search(text)
        and re.search(
            r"\b(?:должен|должна|должны|обязан|обязана|обязаны|требовал[аои]?|достаточно ли)\b",
            text,
        )
    )
    event = _EVENT.search(text) or (month and _PAST_QUESTION.search(text))
    return bool(
        not _PRESENT.search(text)
        and (event or (dated_reference and " ли " in text))
        and (
            _ACTION.search(text)
            or (anchored and _PAST_VERB.search(text))
            or dated_reference
            or _MONTH_PHRASE.search(text)
        )
    )


def explicit_scope(request: Any) -> bool:
    """Keep caller scope, explicit exclusions and structured time filters authoritative."""
    scope = getattr(request, "history_scope", None)
    historical = getattr(request, "include_historical", None)
    days = getattr(request, "freshness_days", None)
    return (
        scope is not None
        or historical is not None
        or days is not None
        or any(
            getattr(request, key, None)
            for key in (
                "as_of",
                "valid_from",
                "valid_to",
                "include_temporal_unknown",
                "include_archived",
                "include_logs",
                "memory_class",
                "event_role",
                "projects",
            )
        )
    )


def _whole_history(query: str) -> bool:
    """A named month may date a single event without dating a second question."""
    if not historical_question(query):
        return False
    parts = split_parts(query)
    if parts and _MONTH.search(query.casefold()):
        normalized = " ".join(query.casefold().replace("ё", "е").split())
        if _calendar_event(normalized, [p.casefold().replace("ё", "е") for p in parts]):
            return True
        return all(historical_question(part) for part in parts)
    return True


def plan_scope(request: Any):
    scope = getattr(request, "history_scope", None)
    historical = getattr(request, "include_historical", None)
    days = getattr(request, "freshness_days", None)
    inferred = (
        not explicit_scope(request)
        and hasattr(request, "model_copy")
        and _whole_history(request.query)
    )
    if inferred:
        # A local copy is also used by the empty-vector fallback. Never change
        # the caller's object or opt into logs, archives or additional projects.
        request = request.model_copy(
            update={"history_scope": "all", "include_historical": True}
        )
        scope = "all"
    return (
        request,
        resolve_history_scope(
            scope, include_historical=bool(historical), freshness_days=days
        ),
        inferred,
    )


def evaluate(request: Any, memories: list[dict], *, inferred_history: bool = False) -> dict:
    result = _evaluate(request, memories, inferred_history=inferred_history)
    if (
        result.get("reason") in {"missing_named_subjects", "low_query_coverage"}
        and result.get("status") == "none"
        and not any(
            (result.get("signals") or {}).get(flag)
            for flag in ("possible_conflict", "open_temporal_conflict")
        )
        and (
            result["reason"] == "missing_named_subjects"
            or (
                not explicit_scope(request)
                and (result.get("signals") or {}).get("time_intent") in (None, "current")
            )
        )
        and not getattr(request, "projects", None)
        and hasattr(request, "model_copy")
    ):
        resolver = (
            display_name_query
            if result["reason"] == "missing_named_subjects"
            else inflected_pair_query
        )
        phrasing = resolver(request.query, memories[:5])
        if phrasing != request.query:
            alternative = _evaluate(request.model_copy(update={"query": phrasing}), memories)
            if alternative["status"] in ("weak", "confident"):
                result = {**alternative, "status": "weak", "reason": "inflected_display_name"}
    if not getattr(request, "projects", None) and supported_tail(
        request.query, result, memories
    ):
        result = {**result, "status": "weak", "reason": "verified_clause_sources"}
    if not explicit_scope(request) and verified_refusal(request.query, result, memories):
        result = {**result, "status": "weak", "reason": "verified_clause_sources"}
    if (result.get("status"), result.get("reason")) in {
        ("none", "low_query_coverage"),
        ("weak", "partial_query_coverage"),
    }:
        from .retrieval_report_evidence import recover_report

        result = recover_report(request, memories, result)
    signals = result.get("signals") or {}
    if (
        result.get("status") in ("weak", "confident")
        and not signals.get("possible_conflict")
        and not signals.get("open_temporal_conflict")
        and (dimension := mismatched_condition(request.query, memories))
    ):
        return {
            "status": "none",
            "reason": "condition_mismatch",
            "signals": {**signals, "mismatched_condition": dimension},
        }
    return evidence_window(result, memories, query=request.query)


def _context_check(request, rows, signals, *, inferred_history=False):
    """A model context vote may contain one independently verifiable test count."""
    from .rerank_parsing import LISTWISE_CONTEXT_SCORE
    from .retrieval_readings import completed_check_span
    from .retrieval_record_time import record_time
    from .retrieval_supporting import _flag, _number

    project = _project(rows[0]) if rows else None
    # The search service may have added both fields itself. Only remove
    # that internal pair from the scope check, never from the actual search.
    scope = request
    if (
        inferred_history
        and getattr(request, "history_scope", None) == "all"
        and getattr(request, "include_historical", None) is True
    ):
        scope = request.model_copy(update={"history_scope": None, "include_historical": None})
    if (
        not project
        or getattr(request, "project", None) not in (None, project)
        or explicit_scope(scope)
        or getattr(request, "offset", 0)
        or signals.get("time_intent") not in (None, "current")
        or signals.get("possible_conflict")
        or signals.get("open_temporal_conflict")
        or not references(request.query)
    ):
        return None
    proof = None
    for pos, row in enumerate(rows, 1):
        if _project(row) != project or any(
            _flag(row, k) for k in (
                "possible_conflict", "open_temporal_conflict", "no_direct_answer",
                "reviewed_relevance", "time_evidence",
            )
        ):
            return None
        body = row.get("content") or row.get("memory") or ""
        span = check_span(request.query, body)
        if not span:
            continue
        if (
            proof
            or pos > 5
            or (row.get("metadata") or {}).get("project", project) != project
            or any(
                layer.get("lifecycle") not in (None, "active") or layer.get("archived_at")
                for layer in (row, row.get("metadata") or {})
            )
            or _number(row, "llm_rerank_score") != LISTWISE_CONTEXT_SCORE
            or completed_check_span(request.query, body) != span
            or record_time(row, now=datetime.now(timezone.utc)) in {"expired", "future", "conflict"}
        ):
            return None
        proof = {"part": 1, "position": pos, "start": span[0], "end": span[1]}
    return proof


def _evaluate(request: Any, memories: list[dict], *, inferred_history: bool = False) -> dict:
    base = assess_time(request, memories)
    base = supporting_answer(request.query, memories, base)
    result = assess_parts(request.query, memories, base, as_of=getattr(request, "as_of", None))
    signals = result.get("signals") or {}
    parts = signals.get("parts") or {}
    if (
        (base.get("status") != "none" or base.get("reason") == "low_query_coverage")
        and signals.get("time_intent") in (None, "current")
        and not signals.get("possible_conflict")
        and not signals.get("open_temporal_conflict")
        and not any(
            getattr(request, name, None)
            for name in (
                "projects",
                "as_of",
                "valid_from",
                "valid_to",
                "include_archived",
                "include_temporal_unknown",
            )
        )
        and (proof := paired_counts(request.query, memories))
    ):
        return {
            "status": "weak",
            "reason": "paired_measurements",
            "signals": {**base["signals"], "local_evidence": proof},
        }
    if not parts and counter_request(request.query):
        # Lexical overlap and a high model grade cannot establish a count.
        # Require one eligible, unambiguous reading on the returned page.
        matches = [
            (i, span)
            for i, row in enumerate(memories[:5], 1)
            if _project(row) == _project(memories[0])
            and _valid_grade(row)
            and _passage(row)
            and (
                span := check_span(
                    request.query, row.get("content") or row.get("memory") or ""
                )
            )
        ]
        if len(matches) != 1:
            if (
                not matches
                and (base.get("status") != "none" or base.get("reason") == "low_query_coverage")
                and (proof := _context_check(
                    request, memories, signals, inferred_history=inferred_history
                ))
            ):
                return {
                    "status": "weak",
                    "reason": "verified_check_count",
                    "signals": {**signals, "local_evidence": [proof]},
                }
            if base.get("status") != "none":
                result.update(status="none", reason="unverified_counter")
            return result
        pos, (start, end) = matches[0]
        if base.get("status") != "none":
            result["signals"] = {
                **signals,
                "local_evidence": [
                    {"part": 1, "position": pos, "start": start, "end": end}
                ],
            }
            return result
    if (
        base.get("status") == "none"
        and base.get("reason") == "low_query_coverage"
        and signals.get("time_intent") in (None, "current")
        and not signals.get("possible_conflict")
        and not signals.get("open_temporal_conflict")
        and not any(
            getattr(request, name, None)
            for name in (
                "projects",
                "as_of",
                "valid_from",
                "valid_to",
                "include_archived",
                "include_temporal_unknown",
            )
        )
        and (
            proof := local_evidence(request.query, memories[:3])
            or structured_evidence(request.query, memories[:3])
            or check_evidence(request.query, memories[:3])
        )
    ):
        result = {
            **result,
            "status": "weak",
            "reason": "local_assertion",
            "signals": {**signals, "local_evidence": proof},
        }
    if (
        parts
        and result.get("status") == "none"
        and base.get("reason") == "low_query_coverage"
        and signals.get("time_intent") in (None, "current")
        and not getattr(request, "projects", None)
        and not signals.get("possible_conflict")
        and not signals.get("open_temporal_conflict")
        and supported_pair(request.query, memories[:3])
    ):
        result.update(status="weak", reason="corroborated_clauses")
    if (
        result.get("reason") == "low_query_coverage"
        and result.get("status") == "none"
        and signals.get("time_intent") == "comparison"
        and signals.get("time_evidence")
        and not signals.get("possible_conflict")
        and not signals.get("open_temporal_conflict")
        and parts.get("status") == "complete"
    ):
        positions = parts["positions"]
        # A local factual measurement for each separate release can justify
        # weak evidence after a model timeout. Broad topical hits cannot.
        if len(set(positions)) == len(positions) and all(
            pos <= 3 and release_size(part, _passage(memories[pos - 1]))
            for part, pos in zip(split_parts(request.query), positions, strict=True)
        ):
            result.update(status="weak", reason="release_measurements")
    return result


def order_results(query, records, *, history=False, hydrated=False):
    if history:
        records = knowledge_first(query, records)
    if hydrated:
        records = reserve_reading(query, records)
    return rank_temporal(query, rank_parts(query, records), hydrated=hydrated)


def _local_candidate(part, row):
    """A second, independent retrieval signal can reserve a context position.

    It is not proof of completeness and cannot upgrade the answerability grade.
    """
    meta = row.get("metadata") or {}
    if any(
        meta.get(k)
        for k in ("open_temporal_conflict", "possible_conflict", "no_direct_answer")
    ):
        return False
    score = meta.get("raw_qdrant_score") or row.get("score")
    sr, lr = meta.get("semantic_rank"), meta.get("lexical_rank")
    if not (
        type(score) in (float, int)
        and 0.5 <= score <= 1
        and type(sr) is int
        and type(lr) is int
        and 1 <= sr <= 3
        and 1 <= lr <= 8
    ):
        return False
    source = strip_questions(str(row.get("content") or row.get("memory") or "")[:10000])
    source = re.split(r"(?im)^[ \t]*(?:синонимы|synonyms):", source, maxsplit=1)[0]
    query_words = _words(part)
    words = _words(source)
    required = {
        word for word in query_words if any(c.isdigit() or c in "_/" for c in word)
    }
    if not required.issubset(words):
        return False
    shared = _concepts(query_words).keys() & _concepts(words).keys()
    specific = shared - {"api", "bhm", "mcp", "project", "memory"}
    return len(specific) >= 2 or (
        sr == lr == 1
        and score >= 0.6
        and any(
            any(c.isalpha() for c in w) and any(c.isdigit() for c in w)
            for w in required
        )
    )


async def complement(query, project, hits, filters, search, started):
    batches = await lookup_parts(query, project, hits, filters, search, started)
    return merge_parts(query, project, hits, batches)


async def lookup_parts(
    query, project, hits, filters, search, started, *, diagnostics=None
):
    """Look up each missing clause, never widening a caller filter.

    The sub-searches are local to the same project and skip optional reranking
    and expansion. Only additions that support a missing clause can enter the
    leading page. Their scores belong to a different query, so are discarded.
    """
    parts = split_parts(query)
    if not parts:
        return {}
    from .retrieval_parts import initial_coverage, resolved_parts

    coverage = initial_coverage(query, hits)
    missing = [
        part
        for part, position in zip(parts, coverage["positions"], strict=True)
        if position is None and len(part.split()) >= 2
    ]
    clock = time.perf_counter()
    elapsed = clock - started
    budget = clause_allowance(_clause_budget(elapsed, len(missing)), elapsed)
    if not missing or budget <= 0:
        if diagnostics is not None:
            diagnostics.extend(
                {"part": parts.index(part) + 1, "status": "skipped"} for part in missing
            )
        return {}

    searches = clause_queries(parts)
    for part, resolved in zip(parts, resolved_parts(parts), strict=True):
        if searches[part] == part:
            searches[part] = resolved

    deadline = clock + budget
    pressure = under_pressure()
    local = {}
    supported = coverage["covered"] > 0
    if pressure and hits and project:
        from .retrieval_clauses import local_clause_pages

        pages = local_clause_pages(parts, project, hits)
        for part in missing:
            # Inherited subjects must not disappear in a local shortcut.
            if searches[part] != part:
                continue
            verified = supporting_rows(parts, part, pages[part], project)
            if verified:
                local[part] = verified
                supported = True
            elif references(part) or revisions(part, query=True):
                # The named source may already be available for full-query
                # review. A nomination is not evidence of a complete answer.
                named = [row for row in pages[part] if reference_candidate(part, row)]
                if named:
                    local[part] = named
    active = asyncio.Semaphore(2 if pressure else 3)

    async def lookup(part, offset):
        try:
            result = await search(
                searches[part],
                project,
                limit=8,
                offset=offset,
                **filters,
                include_graph_expansion=False,
                include_global=False,
                include_rerank=False,
            )
            rows, total = result
            return rank_clause(searches[part], project, rows), "completed", total
        except TimeoutError:
            return [], "timed_out", 0
        except Exception as exc:
            # A nested federated search reports bounded provider capacity and
            # contour deadlines as ResponseTimeout. Keep those failures in the
            # timeout bucket so diagnostics do not confuse backpressure with a
            # provider bug. Import lazily because app_runtime imports this
            # policy module through the authoritative repository reader.
            from .app_runtime import ResponseTimeout

            if isinstance(exc, ResponseTimeout):
                return [], "timed_out", 0
            _LOG.warning("Optional clause search failed (%s)", type(exc).__name__)
            return [], "failed", 0

    async def bounded(part, offset=0):
        if not offset and part in local:
            return local[part], "reused", len(local[part])
        try:
            async with asyncio.timeout(max(0, deadline - time.perf_counter())), active:
                if time.perf_counter() >= deadline:
                    return [], "skipped", 0
                return await lookup(part, offset)
        except TimeoutError:
            return [], "timed_out", 0

    # A slow second clause must not erase the first completed batch.
    # One page per distinct search text within this request. A local page
    # belongs only to its own clause. Never share filters or retries across calls.
    keys = [(part in local, part if part in local else searches[part]) for part in missing]
    unique = dict(zip(keys, missing, strict=True))
    pages = await asyncio.gather(*(bounded(part) for part in unique.values()))
    by_key = dict(zip(unique, pages, strict=True))
    results = [by_key[key] for key in keys]
    batches = {part: rows for part, (rows, _, _) in zip(missing, results, strict=True)}
    if diagnostics is not None:
        seen = set()
        for part, key, (rows, status, _) in zip(missing, keys, results, strict=True):
            if key in seen and status == "completed":
                status = "reused"
            diagnostics.append(
                {"part": parts.index(part) + 1, "status": status, "count": len(rows)}
            )
            seen.add(key)
    target = retry_target(parts, missing, results, project, supported)
    if target and deadline - time.perf_counter() >= 0.1:
        page, status, _ = await bounded(target, 8)
        first = batches[target]
        batches[target] = extend_batch(parts, target, project, first, page, hits)
        if diagnostics is not None:
            diagnostics.append(
                dict(
                    part=parts.index(target) + 1,
                    status=status,
                    count=len(page),
                    offset=8,
                    accepted=batches[target] is not first,
                )
            )
    return batches


def _unscored(hit):
    """Keep the scoped record but never import the shorter query's scores."""
    clean = {**hit, "metadata": dict(hit.get("metadata") or {})}
    for layer in (clean, clean["metadata"]):
        for field in (
            "semantic_rank",
            "lexical_rank",
            "semantic_score",
            "raw_qdrant_score",
            "llm_rerank_score",
            "fusion_channels",
            "rrf_score",
            "fusion_score",
            "time_evidence",
            "reviewed_relevance",
        ):
            layer.pop(field, None)
    clean["score"] = 0.0
    return clean


def prepare_review(query, project, rows, additions, lesson):
    """Reserve distinct eligible candidates before the single scoring call."""
    from .retrieval_clauses import reserve_candidates
    from .retrieval_components import prefer_components
    from .retrieval_decisions import reserve_decisions
    from .retrieval_measurement_hints import admit_measurements
    from .retrieval_recall import reserve_paraphrases
    from .retrieval_references import reserve_references

    if not lesson:
        numeric, other = [], []
        for hit in additions:
            route = (hit.get("metadata") or {}).get("retrieval_route")
            (numeric if route == "measurement" else other).append(hit)
        if numeric and rows:
            rows = rows + admit_measurements(query, project, numeric)
        additions = other
        rows = admit_hints(query, project, rows, additions)
        included = {id(row) for row in rows}
        additions = [row for row in additions if id(row) not in included]
    rows = reserve_candidates(query, project, rows)
    rows = reserve_paraphrases(query, project, rows)
    if lesson:
        return rows + [
            h for h in additions if h["metadata"]["source_id"] == lesson["id"]
        ]
    rows = reserve_decisions(query, project, rows)
    rows = prefer_components(query, project, rows)
    return reserve_references(query, project, rows, additions)


def review_pool(query, project, hits, batches):
    """Offer up to two corroborated results per clause to full-question review."""
    if (
        not hits
        or not project
        or (hits[0].get("metadata") or {}).get("reviewed_relevance")
    ):
        return hits

    def key(row):
        return (row.get("metadata") or {}).get("source_id") or row.get("id")

    positions = {key(row): i for i, row in enumerate(hits)}
    chosen = {}
    priorities = {}
    now = datetime.now(timezone.utc)
    parts = split_parts(query)
    for side, part in enumerate(p for p in parts if p in batches):
        count = 0
        batch = batches[part][:8]
        verified = {id(r) for r in supporting_rows(parts, part, batch, project)}
        for index, row in sorted(
            enumerate(batch), key=lambda pair: id(pair[1]) not in verified
        ):
            identity = key(row)
            if (
                not identity
                or identity in chosen
                or not usable(row, project, now)
                or not (
                    id(row) in verified
                    or clause_candidate(part, row, index, project)
                    or reference_candidate(part, row)
                )
            ):
                continue
            pos = positions.get(identity)
            if pos is not None:
                original = hits[pos]
                if not usable(original, project, now) or not same_passage(
                    original, row
                ):
                    continue
                if pos >= 3:
                    chosen[identity] = original
            else:
                chosen[identity] = _unscored(row)
            if identity in chosen:
                priorities[identity] = (count, side)
            count += 1
            if count >= 2:
                break
    if not chosen:
        return hits
    pool = [chosen[k] for k in sorted(chosen, key=priorities.get)] + [
        row for row in hits[3:] if _project(row) == project and key(row) not in chosen
    ]
    order = iter(pool)
    ranked = hits[:3] + [
        next(order) if _project(row) == project else row for row in hits[3:]
    ]
    return ranked + list(order)


def merge_parts(query, project, hits, batches):
    """Use only the clauses still missing after full-query scoring."""
    ordered = rank_parts(query, hits)
    if not batches:
        return ordered
    parts = split_parts(query)
    coverage = assess_parts(query, ordered[: len(parts) + 1], {})["signals"]["parts"]
    missing = [
        part
        for part, position in zip(parts, coverage["positions"], strict=True)
        if position is None and batches.get(part)
    ]
    if not missing:
        return protect_pair(query, project, ordered, batches)

    def identity(hit):
        return (hit.get("metadata") or {}).get("source_id") or hit.get("id")

    existing = {identity(hit): hit for hit in ordered}
    seen = set(existing)
    extra = []
    alternatives = []
    now = datetime.now(timezone.utc)
    for part in missing:
        batch = batches[part]
        candidate = None
        for index, hit in enumerate(batch[:8]):
            meta = hit.get("metadata") or {}
            key = identity(hit)
            if (
                not key
                or meta.get("project") != project
                or not usable(hit, project, now)
            ):
                continue
            original = existing.get(key, hit)
            allowed = usable(original, project, now) and same_passage(original, hit)
            if (
                candidate is None
                and allowed
                and key not in alternatives
                and (
                    (index < 4 and _local_candidate(part, hit))
                    or clause_candidate(part, hit, index, project)
                    or reference_candidate(part, hit)
                )
            ):
                candidate = key
            if key in seen:
                continue
            seen.add(key)
            # Reuse the authoritative copy returned by the normal scoped search.
            clean = _unscored(hit)
            extra.append(clean)
            existing[key] = clean
        if candidate is not None:
            alternatives.append(candidate)
    extra = bounded_additions(parts, extra)
    if not ordered:
        # A subquery's first hit is not a full-query leader. With no primary
        # results, admit only independently supported clauses, never raw context.
        proof = assess_parts(query, extra, {})["signals"]["parts"]
        supported = {pos for pos in proof["positions"] if pos}
        return [row for pos, row in enumerate(extra, 1) if pos in supported]
    # Reserve room for the original lead within the 24-row evidence budget.
    prefix = min(12, 24 - len(extra))
    candidates = rank_parts(query, [*ordered[:prefix], *extra])
    confirmed = assess_parts(query, candidates[: len(parts) + 1], {})["signals"][
        "parts"
    ]
    promoted = {id(candidates[pos - 1]) for pos in confirmed["positions"] if pos}
    inserted = [hit for hit in extra if id(hit) in promoted]
    ranked = (
        rank_parts(query, [*ordered[:12], *inserted, *ordered[12:]])
        if inserted
        else ordered
    )
    # Keep the lead and any explicitly confirmed positions. A model's
    # rejection for the full question must not be bypassed by a sub-query.
    locked = {
        0,
        *(
            pos - 1
            for pos in assess_parts(query, ranked[:3], {})["signals"]["parts"][
                "positions"
            ]
            if pos
        ),
    }
    for key in alternatives:
        row = existing[key]
        if row in ranked[:3]:
            locked.add(ranked.index(row))
            continue
        meta = row.get("metadata") or {}
        if any(
            meta.get(k)
            for k in ("open_temporal_conflict", "possible_conflict", "no_direct_answer")
        ):
            continue
        grade = meta.get("llm_rerank_score")
        if grade is not None and (
            type(grade) not in (int, float) or not 4 < grade <= 10
        ):
            continue
        slot = next(
            (
                i
                for i in (2, 1)
                if i not in locked
                and (
                    i >= len(ranked)
                    or ((ranked[i].get("metadata") or {}).get("llm_rerank_score") or 0)
                    < 5
                )
            ),
            None,
        )
        if slot is not None:
            ranked = [r for r in ranked if identity(r) != key]
            # Inserting at two must not push an already reserved third
            # source off the page. Put the displaced candidate after it.
            if slot == 1 and len(ranked) >= 3:
                displaced, ranked[1] = ranked[1], row
                ranked.insert(3, displaced)
            else:
                ranked.insert(slot, row)
            locked.add(min(slot, len(ranked) - 1))
    return protect_pair(query, project, ranked, batches)


def finalize_scope(response: dict, history, inferred: bool) -> dict:
    """Expose the effective scope in full and compact responses, without query text."""
    retry = (response.get("retrieval") or {}).get("history_retry") or {}
    if retry.get("status") == "selected_parts":
        response["retrieval"]["history"] = {
            "scope": "current",
            "inferred": True,
            "historical_parts": retry["historical_parts"],
        }
    elif inferred or history.include_historical:
        response.setdefault("retrieval", {})["history"] = {
            "scope": history.scope,
            "inferred": bool(inferred),
        }
    return response
