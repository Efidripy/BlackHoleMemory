"""Read-only temporal intent and ranking inside an already authorized candidate pool.

Language is a ranking hint, never permission to widen scope or bypass as_of.
Only explicit observation dates, validity bounds and quoted dates or versions
can attest to a time. Editing a record never dates the event it describes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Mapping

from .retrieval_evidence import _tokens, strip_questions
from .retrieval_references import references, release_labels
from .temporal_contract import temporal_timestamp
from .retrieval_language import _concepts, _words, _GENERIC, _PART

_DATE = re.compile(r"(?<![\w.])(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})(?!\w|\.\d)")
_MONTHS = (
    "января january",
    "февраля february",
    "марта march",
    "апреля april",
    "мая may",
    "июня june",
    "июля july",
    "августа august",
    "сентября september",
    "октября october",
    "ноября november",
    "декабря december",
)
_MONTH_NUMBERS = {
    name: i for i, words in enumerate(_MONTHS, 1) for name in words.split()
}
_MONTH = "|".join(_MONTH_NUMBERS)
_IN_MONTH = "январе феврале марте апреле мае июне июле августе сентябре октябре ноябре декабре".split()
_PERIOD = rf"осенью|весной|зимой|летом|начале|конце|середине|{'|'.join(_IN_MONTH)}"
_PERIOD_YEAR = re.compile(rf"\b({_PERIOD}) (?:19|20)\d{{2}}\b")
_RU_YEAR = re.compile(
    r"\b(?:в (?P<year>[1-9]\d{3})[‑-]м(?! (?:доме|разделе|выпуске|релизе|пункте|номере)\b)|"
    rf"(?P<period>{_PERIOD}) "
    r"(?P<period_year>[1-9]\d{3})[‑-]го)(?![\w/‑-]|\.\w)"
)


def expand_calendar_years(text: str) -> str:
    """Expand Russian ordinal endings only in calendar phrases, never IDs."""
    return _RU_YEAR.sub(
        lambda m: f"в {m['year']} году" if m["year"] else f"{m['period']} {m['period_year']} года",
        text,
    )


def report_months(title: str) -> set[str]:
    """Month labels from dates explicitly mentioned in a record title."""
    return {
        token
        for day in _dates(title[:400])
        for token in (*_MONTHS[day.month - 1].split(), _IN_MONTH[day.month - 1])
    }


_NAMED_DAY = re.compile(
    rf"\b(?:(?P<day>\d{{1,2}}) (?P<month>{_MONTH})|(?P<month_us>{_MONTH}) (?P<day_us>\d{{1,2}}),?) (?P<year>\d{{4}})\b"
)


_MONTH_DAY = re.compile(
    rf"\b(?P<month>{_MONTH}) (?P<day>\d{{1,2}})\b(?:,? (?P<year>\d{{4}})\b)?"
)


def calendar_month_spans(query: str) -> set[tuple[int, int]]:
    """Recognize month names in dates without inferring an observation year."""
    spans = set()
    for match in _MONTH_DAY.finditer(query.lower()):
        try:
            # A leap year permits February 29 when the year is unspecified.
            date(
                int(match["year"] or 2000),
                _MONTH_NUMBERS[match["month"]],
                int(match["day"]),
            )
        except ValueError:
            continue
        spans.add(match.span("month"))
    return spans


def _normalize_day(match: re.Match) -> str:
    month = _MONTH_NUMBERS[match["month"] or match["month_us"]]
    day = int(match["day"] or match["day_us"])
    return f"{match['year']}-{month:02d}-{day:02d}"


_VERSION = re.compile(
    r"(?<![\w.])(?:(?:верси[ияюей]+|релиз[аеу]?|version|release)\s+|v(?=\d)|(?=\d+\.\d+\.\d+))"
    r"v?(\d{1,5}\.\d{1,5}(?:\.\d{1,5})?(?:-[a-z][a-z0-9]{0,31}){0,4})(?![\w+-]|\.\w)",
    re.I,
)
_CURRENT = re.compile(
    r"\b(?:сейчас|теперь|сегодня|актуальн\w*|текущ\w*|стало|на данный момент|now|currently|current|latest|today)\b"
)
_PAST = re.compile(
    r"\b(?:раньше|ранее|прежн\w*|предыдущ\w*|изначально|до перехода|в прошлом|как было|что было|what was|previously|previous|formerly|originally|used to|in the past|before)\b"
)
_CHANGE = re.compile(
    r"\b(?:изменил\w*|изменен[аоы]?|поменял\w*|заменил\w*|перешл\w*|перенес\w*|мигрирова\w*|отказал\w*|менял\w*|changed|switched|migrated|replaced|moved|changes?)\b"
)
_WHY = re.compile(r"\b(?:почему|зачем|по какой причине|причин\w*|why|reason)\b")
_CAUSE = re.compile(
    r"\b(?:из-за|потому что|так как|причина|чтобы|ради|because|due to|reason|in order to)\b"
)
_COMPARE = re.compile(
    r"\b(?:сравн\w*|отлич\w*|разниц\w*|было и стало|как было.+как стало|compare|versus|vs|difference|before and after)\b"
)
_ASOF = re.compile(r"\b(?:по состоянию на|на дату|на момент|as of|as at)\b")
_BOUND = re.compile(r"\b(?:был[аои]?|were|was)\b")
_SKIP = set(
    "какой какая какие что как когда почему зачем на для был было были была стал стала стали действовал действует использовали работал через данные версия версии версию версий релиз релиза новый старый последняя нового год года году нововведения new introduced this has did does do had are state data was were which version release used use at as for is on the and changed after from".split()
)
_INTENTS = {
    "current",
    "past",
    "transition",
    "reason",
    "version",
    "date",
    "as_of",
    "comparison",
}
_BASES = {
    "observed_at",
    "valid_from",
    "valid_to",
    "date_mention",
    "version_mention",
    "explanation",
    "historical_statement",
    "transition",
}
_MAX_HEAD = 200
_CASE_ENDING = re.compile(
    r"(?<=[а-я]{5})(?:ами|ями|ому|ему|ого|его|ах|ях|ов|ев|ей|ом|ем|ой|ая|ия|ию|ие|а|у|е|ы|и|я)$"
)


def _topic_overlap(topics: frozenset[str], text: str) -> int:
    """A case ending must not hide an otherwise exact date or release."""
    if not topics:
        return 0
    terms = _tokens(text)
    missing = topics - terms
    if not missing:
        return len(topics)
    stems = {_CASE_ENDING.sub("", t) for t in terms if t.isalpha() and not t.isascii()}
    return (
        len(topics)
        - len(missing)
        + sum(
            _CASE_ENDING.sub("", t) in stems
            for t in missing
            if t.isalpha() and not t.isascii()
        )
    )


@dataclass(frozen=True)
class TimeIntent:
    intent: str
    dates: tuple[date, ...]
    versions: tuple[str, ...]
    topics: frozenset[str]
    comparison: bool
    why: bool
    as_of: bool
    benchmark: tuple[str, str, str, tuple[str, ...]] | None = None
    event_year: int | None = None
    needs_day: bool = False
    prior_subject: frozenset[str] = frozenset()
    event_period: str | None = None


def _dates(text: str) -> tuple[date, ...]:
    found = {}
    for value in _DATE.findall(text):
        try:
            if "-" in value:
                parsed = date.fromisoformat(value)
            else:
                day, month, year = map(int, value.split("."))
                parsed = date(year, month, day)
            found[parsed] = None
        except ValueError:
            continue
    return tuple(found)


def _versions(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_VERSION.findall(_DATE.sub(" ", text))))


_ORDER_CHOICE = re.compile(
    r"\bчто\b[^?!;]{0,80}\b[а-я]{2,}(?:ют|ут|ят|ат|ется|ются|ится|ятся) раньше\b"
    r"[^?!;]{0,60}[,:—-]\s*[^?!;,]{1,60}\bили\s+\w"
)
_YEAR = re.compile(r"(?<![\w.-])(?:19|20)\d{2}(?![\w/‑-]|\.\w)")
_YEAR_CONTEXT = re.compile(
    rf"\b(?:(?:in|during|at|for|of)(?: the| its)?|[a-z]+['’]s?|в|на|{_PERIOD}) ((?:19|20)\d{{2}})\b"
)
_NON_EVENT = re.compile(
    r"\b(?:planned|scheduled|proposed|expected|will|would|future|tomorrow|next year|"
    r"not|never|планиру\w*|запланирова\w*|будет|будут|завтра|не)\b"
)
_DAY_REQUEST = re.compile(r"\b(?:date|when|which day|what day|когда|дат[ауые]|какого числа)\b")
_PRIOR_ROLE = re.compile(
    r"\b(?:кем (?:работал|был)[аои]?|какую должность занимал[аои]?|"
    r"what (?:was|role did|position did)|where did) "
    r"(?P<subject>[\w-]+(?: [\w-]+){0,3}?)"
    r"(?: до перехода|(?:['’]s (?:role|job|position)| (?:work|serve|hold))"
    r" before (?:joining|moving|transferring))\b"
)
_PRIOR_BOUNDARY = re.compile(
    r"\b(?:до (?:прихода|перехода|переезда|перевода|вступления)|"
    r"before (?:joining|moving|transferring|[\w-]+ (?:joined|moved|transferred)))\b"
)
_ROLE_STATEMENT = re.compile(
    r"\b(?:(?:работал|занимал|был|служил)[аои]?|was|were|worked|served|held)\b"
)


def _event_year(text: str, prior_subject: frozenset[str]) -> int | None:
    """Only a standalone calendar reference can qualify a past-tense question."""
    years = _YEAR.findall(text)
    if (
        len(years) != 1
        or _YEAR_CONTEXT.findall(text) != years
        or (not prior_subject and _PAST.findall(text) not in (["what was"], ["что было"]))
        or _ASOF.search(text)
        or _CHANGE.search(text)
        or _NON_EVENT.search(text)
        or re.search(r"\b(?:how long|how old|ago|age|since|until|version|release|settings?|configuration|defaults?|"
                     r"настройк\w*|конфигураци\w*|давно|давност\w*|возраст\w*|верси\w*|релиз\w*)\b", text)
    ):
        return None
    return int(years[0])


def _prior_subject(text: str) -> frozenset[str]:
    match = _PRIOR_ROLE.search(text)
    if match and _PAST.findall(text) in (["до перехода"], ["before"], ["what was", "before"]):
        return frozenset(_tokens(match["subject"]))
    return frozenset()


def _quoted_event(intent: TimeIntent, content: str, now: datetime) -> bool:
    """Bind the subject and year in one statement, never via record timestamps."""
    year = intent.event_year
    if not year or year >= now.year:
        return False
    period = intent.event_period
    topics = intent.topics - {str(year), period, "date", "day", "many", "дата", "дату"}
    for sentence in _PART.split(expand_calendar_years(content.casefold().replace("ё", "е"))):
        if any(pattern.search(sentence) for pattern in (_NON_EVENT, _CURRENT, _CHANGE)):
            continue
        if intent.prior_subject and not (
            _PRIOR_BOUNDARY.search(sentence)
            and _ROLE_STATEMENT.search(sentence)
            and intent.prior_subject <= _tokens(sentence)
        ):
            continue
        if _topic_overlap(topics, sentence) < 2:
            continue
        normalized = _NAMED_DAY.sub(_normalize_day, sentence)
        days = _dates(normalized)
        years = set(_YEAR.findall(_DATE.sub(" ", normalized)))
        if any(day.year != year for day in days) or years - {str(year)}:
            continue
        # A match on the year cannot certify a different month or season.
        if period and (
            (not days and period not in _PERIOD_YEAR.findall(normalized))
            or any(_IN_MONTH[day.month - 1] != period for day in days)
        ):
            continue
        if days or (
            not intent.needs_day and years and str(year) in _YEAR_CONTEXT.findall(sentence)
        ):
            return True
    return False


def parse_time(query: str) -> TimeIntent | None:
    if not query or len(query) > 1024:
        return None
    text = _NAMED_DAY.sub(_normalize_day, expand_calendar_years(query.casefold().replace("ё", "е")))
    dates, versions = _dates(text), _versions(text)
    if dates:
        versions += tuple(sorted(release_labels(text)))
    # "Before doing X" can order the steps of a current procedure. Preserve
    # independent history cues and explicit dates, versions and comparisons.
    temporal = text
    if re.search(r"\b(?:must|should|need to|have to|required to)\b", text):
        temporal = re.sub(r"\bbefore (?=[a-z]{3,}ing\b)", "", text)
    if (
        "before" in text
        and re.match(r"^(?:how (?:many|much|long|far|early|late|can|do|does|should)|what|which|when|where)\b", text)
        and re.search(r"\b(?:do|does|can|must|should|comes?|goes?)\b", text.partition("before")[0])
        and not _YEAR.search(text)
        and not re.search(
            r"\b(?:was|were|had|did|ago|yesterday|previously|originally|last (?:week|month|year)|"
            r"before [^,;?!]{0,60}[a-z]{3,}ed)\b", text
        )
    ):
        # A present-tense schedule or ordering question has no prior state.
        temporal = re.sub(r"\bbefore\b(?! and after\b)", "", temporal)
    if re.match(r"^(?:how (?:many|much|long|far|high|low|strong|fast)|what (?:limit|threshold))\b", text) and not re.search(
        r"\b(?:was|were|had|did|[a-z]{3,}ed)\b", text.partition("before")[0]
    ):
        # A threshold for an action does not ask for a historical state.
        temporal = re.sub(
            r"\bbefore (?=[^,;?!]{0,80}\b(?:must|can|has to|have to|needs? to)\b)",
            "", temporal,
        )
    if re.search(r"\b(?:sorted|sort|ordered|order|listed|list|placed|place)\b", text):
        temporal = temporal.replace("before or after", "")
    if _ORDER_CHOICE.search(text) and _PAST.findall(text) == ["раньше"] and not (
        dates or versions or _CURRENT.search(text) or _CHANGE.search(text)
        or _COMPARE.search(text) or _ASOF.search(text) or _YEAR.search(text)
        or re.search(r"\b(?:давно|назад|прежде|тогда|вчера|был[аои]?)\b", text)
    ):
        temporal = temporal.replace(" раньше", "", 1)
    past, current = bool(_PAST.search(temporal)), bool(_CURRENT.search(text))
    change = bool(_CHANGE.search(text))
    why = bool(_WHY.search(text) and change)
    comparison = bool(
        (past and current)
        or _COMPARE.search(text)
        or len(versions) > 1
        or len(dates) > 1
    )
    as_of = bool(dates and _ASOF.search(text))
    if not (dates or versions or current or past or change):
        return None
    if len(versions) + len(dates) > 4:
        return None
    intent = (
        "comparison"
        if comparison
        else "as_of"
        if as_of
        else "reason"
        if why
        else "version"
        if versions
        else "date"
        if dates
        else "current"
        if current
        else "past"
        if past
        else "transition"
    )
    stripped = _VERSION.sub(" ", _DATE.sub(" ", text))
    if versions:
        stripped = re.sub(
            r"\bкодово(?:е имя|го имени|му имени|м именем)\b", "codename", stripped
        )
    for pattern in (_CURRENT, _PAST, _WHY, _CHANGE, _COMPARE, _ASOF, _BOUND):
        stripped = pattern.sub(" ", stripped)
    topics = frozenset(t for t in _tokens(stripped) if t not in _SKIP and len(t) >= 3)
    benchmark = None
    if intent == "past" and re.search(r"\bwhat was\b", text):
        counts = re.findall(r"\b(\d{1,3}(?:,\d{3})+|\d+) (calls|requests)\b", text)
        metrics = re.findall(r"\bp\d{2,3}\b", text)
        if len(counts) == len(metrics) == 1:
            benchmark = (counts[0][0].replace(",", ""), counts[0][1], metrics[0], references(text))
    prior_subject = _prior_subject(text) if intent == "past" else frozenset()
    year = _event_year(text, prior_subject) if intent == "past" else None
    period = _PERIOD_YEAR.search(text) if year else None
    return TimeIntent(
        intent, dates, versions, topics, comparison, why, as_of, benchmark,
        year, bool(year and _DAY_REQUEST.search(text)), prior_subject,
        period[1] if period else None,
    )


def _recorded_benchmark(intent: TimeIntent, content: str) -> bool:
    if not intent.benchmark:
        return False
    count, unit, metric, requested = intent.benchmark
    if len(re.findall(r"\bbenchmark\b", content, re.I)) != 1:
        return False
    pattern = re.compile(
        rf"\bbenchmark[: ]+{count} {unit}\b"
        rf"(?:[ ,\t]+p\d{{2,3}}\s*[:=]?\s*\d+(?:[.,]\d+)?\s*(?:ms|s|us|µs)){{0,5}}"
        rf"[ ,\t]+{metric}\s*[:=]?\s*\d+(?:[.,]\d+)?\s*(?:ms|s|us|µs)\b",
        re.I,
    )
    match = pattern.search(content)
    if not match:
        return False
    sentence = re.split(r"[.!?;\n]\s+", content[:match.start()])[-1].casefold()
    if re.search(r"\b(?:planned|future|example|sample|target|expected|proposed|mock|not|failed)\b", sentence):
        return False
    subjects = intent.topics - {metric, unit, "latency", "across", "benchmark", "requests", "calls"}
    subjects = {s for s in subjects if not s.isdecimal()}
    if not requested and subjects and subjects <= _tokens(sentence):
        return True
    # A single work-item receipt can report a completed run after its title.
    # Require the task number, subject and explicit completion in that receipt.
    lead = content[:match.start()].casefold()
    tasks = references(re.sub(r"\bsha-(?:1|224|256|384|512)\b", " ", lead))
    return bool(
        len(tasks) == 1 and lead.startswith(tasks[0] + " ")
        and tasks == requested
        and len(subjects & _tokens(_PART.split(lead, maxsplit=1)[0])) >= 2
        and re.search(r"\b(?:passed|pass)[, :\t]+$", sentence)
    )


def compact_time_evidence(metadata: Mapping[str, Any]) -> dict | None:
    raw = metadata.get("time_evidence")
    if not isinstance(raw, Mapping):
        return None
    intent, basis = raw.get("intent"), raw.get("basis")
    if (
        not isinstance(intent, str)
        or not isinstance(basis, str)
        or intent not in _INTENTS
        or basis not in _BASES
    ):
        return None
    result = {"intent": intent, "basis": basis}
    if raw.get("at") is not None:
        try:
            stamp = temporal_timestamp(raw["at"])
        except (ValueError, TypeError, OverflowError):
            return None
        if stamp is None:
            return None
        result["at"] = stamp.isoformat()
    return result


@dataclass(frozen=True)
class _Match:
    position: int
    basis: str
    stamp: datetime | None
    markers: frozenset
    cause: bool
    transition: bool
    both_states: bool
    overlap: int
    project: str


def dated_subject(query: str, titles: list[str]) -> str | None:
    """Remove a single day/month only when the leading dated report attests it."""
    day = re.search(rf"\b(\d{{1,2}}) ({_MONTH})\b", query, re.I)
    if not day or len(re.findall(r"\d+", query)) != 1 or not titles:
        return None
    month = _MONTH_NUMBERS[day[2].casefold()]
    dates = [
        stamp
        for title in titles
        for stamp in _dates(title[:400])
        if (stamp.month, stamp.day) == (month, int(day[1]))
    ]
    if len(set(dates)) != 1 or _dates(titles[0][:400]) != (dates[0],):
        return None
    return query[: day.start()] + query[day.end() :]


def _translated_release(intent: TimeIntent, content: str) -> str | None:
    """Bind translated topics only to the release named in the lead sentence."""
    if not intent.versions or intent.dates:
        return None
    lead = _PART.split(content[:400], maxsplit=1)[0].casefold()
    versions = _versions(lead)
    if len(versions) != 1 or versions[0] not in intent.versions:
        return None
    # Incidental mentions of other releases must not complete a comparison.
    topics = _concepts(list(intent.topics)).keys() - _GENERIC
    for sentence in _PART.split(content[:1400])[:4]:
        present = _concepts(_words(sentence)).keys()
        if len(present & topics) >= 2 and not (
            set(_versions(sentence)) - set(versions)
        ):
            return versions[0]
    return None


def _match(
    intent: TimeIntent, record: dict, index: int, hydrated: bool, now: datetime
) -> _Match | None:
    meta = record.get("metadata") or {}

    def field(name):
        return meta.get(name) if hydrated else record.get(name) or meta.get(name)

    if any(
        str(layer.get("lifecycle") or "active")
        in {"draft", "archived", "deleted", "tombstoned", "deprecated"}
        or layer.get("archived_at")
        for layer in ((meta,) if hydrated else (record, meta))
    ):
        return None
    content = str(record.get("content") or record.get("memory") or "")
    if len(content) > 16384:
        content = content[:16384]
        content = content[: max(0, content.rfind(" "), content.rfind("\n"))]
    content = strip_questions(content)
    title = meta.get("raw_title") or (None if hydrated else record.get("title")) or ""
    text = (str(title)[:400] + " " + content).casefold().replace("ё", "е")
    release_name = bool(intent.versions and "codename" in intent.topics)
    overlap = _topic_overlap(
        intent.topics - {"codename"} if release_name else intent.topics, text
    )
    dated_lead = False
    if release_name:
        # A translated release attribute must belong to the requested
        # version, not an unrelated line in a change log.
        lead = _PART.split(content[:400], maxsplit=1)[0].casefold()
        if _versions(lead) == intent.versions and re.search(
            r"\b(?:codename|кодовое имя)\b", lead
        ):
            overlap += 1
            # Later change-log entries can name older releases. Only the
            # release sentence itself may bind a codename to a specific day.
            dated_lead = bool(
                not intent.as_of
                and not intent.comparison
                and len(intent.dates) == 1
                and _dates(_NAMED_DAY.sub(_normalize_day, lead)) == intent.dates
                and re.search(r"\b(?:released|вышел|выпущен[ао]?)\b", lead)
            )
    translated = None
    if intent.topics and not overlap:
        translated = _translated_release(intent, content)
        if not translated:
            return None
    try:
        start = temporal_timestamp(field("valid_from"))
        end = temporal_timestamp(field("valid_to"))
        observed = (
            temporal_timestamp(field("observed_at"))
            if field("observed_at_source") in ("explicit", "imported")
            else None
        )
    except (ValueError, TypeError, OverflowError):
        return None
    if (
        (start and end and start >= end)
        or (observed and observed > now)
        or (start and start > now)
    ):
        return None
    stamp = start or observed
    basis = "valid_from" if start else "observed_at"
    dates = set(_dates(_NAMED_DAY.sub(_normalize_day, text))) if intent.dates else set()
    tokens = set(_versions(text)) if intent.versions else set()
    if intent.dates and intent.versions:
        tokens.update(release_labels(text))
    markers = {translated} if translated else set(intent.versions) & tokens
    for target in intent.dates:
        if intent.as_of:
            # A date without a time means end of that UTC day.
            if (
                not observed
                or observed.date() > target
                or (start and start.date() > target)
                or (end and end.date() <= target)
            ):
                continue
            markers.add(target)
        elif (
            target in dates
            or (stamp and stamp.date() == target)
            or (observed and observed.date() == target)
        ):
            markers.add(target)
            if target in dates:
                basis, stamp = "date_mention", None
            elif observed and observed.date() == target:
                basis, stamp = "observed_at", observed
    if intent.dates or intent.versions:
        if not markers:
            return None
        if len(intent.dates) == len(intent.versions) == 1 and not intent.comparison:
            # A release at a particular date is one fact. Do not combine a
            # date from one event and a version from a different event.
            if not {intent.dates[0], intent.versions[0]} <= markers:
                return None
            if not dated_lead and (len(tokens) > 1 or (not intent.as_of and len(dates) > 1)):
                return None
        if markers & tokens and not markers & set(intent.dates):
            basis, stamp = "version_mention", None
    past = bool(_PAST.search(text))
    both_states = bool((past or _BOUND.search(text)) and _CURRENT.search(text))
    transition = bool(_CHANGE.search(text) or both_states)
    cause = bool(transition and _CAUSE.search(text))
    if intent.intent == "current":
        if (
            not stamp
            or stamp > now
            or (end and end <= now)
            or (past and not both_states)
        ):
            return None
    elif intent.event_year:
        if not _quoted_event(intent, content, now):
            return None
        basis, stamp = "date_mention", None
    elif intent.intent == "past" and end and end <= now:
        basis, stamp = "valid_to", end
    elif intent.intent == "past" and (past or (overlap >= 3 and _recorded_benchmark(intent, content))):
        basis = "historical_statement"
    elif (
        intent.intent == "past"
        and overlap >= 3
        and intent.topics & report_months(str(title))
        and re.search(r"(?im)^(?:done|решение|decision|итог):\s*\S", content)
    ):
        basis, stamp = "date_mention", None
    elif (
        intent.intent in {"reason", "transition", "comparison"}
        and transition
        and not markers
    ):
        basis = "explanation" if cause else "transition"
    elif not stamp and not markers:
        return None
    return _Match(
        index,
        basis,
        stamp,
        frozenset(markers),
        cause,
        transition,
        both_states,
        overlap,
        str(field("project") or ""),
    )


def _choose(intent: TimeIntent, matches: list[_Match]) -> list[_Match]:
    if not matches:
        return []
    floor = datetime.min.replace(tzinfo=timezone.utc)

    def score(m):
        return (
            len(m.markers),
            intent.why and m.cause,
            m.overlap,
            m.stamp or floor,
            -m.position,
        )

    required = set(intent.dates) | set(intent.versions)
    if required:
        # Never construct an answer from partial markers across different projects.
        for seed in sorted(matches, key=score, reverse=True):
            group = [m for m in matches if m.project == seed.project]
            if not required <= set().union(*(m.markers for m in group)):
                continue
            chosen = [seed]
            missing = required - seed.markers
            while missing:
                best = max(group, key=lambda m: (len(m.markers & missing), score(m)))
                chosen.append(best)
                missing -= best.markers
            # For two independently attested sources keep the requested order.
            order = (*intent.dates, *intent.versions)
            return sorted(
                chosen, key=lambda m: min(order.index(marker) for marker in m.markers)
            )
        return []
    if intent.intent == "current":
        return [max(matches, key=score)]
    if intent.intent == "past":
        explicit = [
            m
            for m in matches
            if m.basis in {"valid_to", "historical_statement", "date_mention"}
        ]
        if explicit:
            return [max(explicit, key=score)]
    if intent.intent in {"reason", "transition", "comparison"}:
        explanatory = [
            m for m in matches if (m.both_states if intent.comparison else m.transition)
        ]
        if explanatory:
            return [max(explanatory, key=score)]
    # For implicit past and comparisons require distinct events in the same project.
    for latest in sorted(matches, key=score, reverse=True):
        if not latest.stamp:
            continue
        earlier = [
            m
            for m in matches
            if m.project == latest.project
            and m.stamp
            and m.stamp < latest.stamp
            and m.overlap >= latest.overlap
        ]
        if earlier:
            previous = max(earlier, key=score)
            return [previous] if intent.intent == "past" else [previous, latest]
    return []


def rank_temporal(
    query: str,
    records: list[dict],
    *,
    hydrated: bool = False,
    now: datetime | None = None,
) -> list[dict]:
    """Promote time evidence before pagination. Keep order of other candidates intact."""
    intent = parse_time(query)
    if not intent or not records:
        return records
    now = now or datetime.now(timezone.utc)
    matches = [
        m
        for idx, r in enumerate(records[:_MAX_HEAD])
        if (m := _match(intent, r, idx, hydrated, now))
    ]
    selected = _choose(intent, matches)
    if not selected:
        return records
    head = []
    positions = {m.position for m in selected}
    for match in selected:
        item = records[match.position]
        info = {"intent": intent.intent, "basis": match.basis}
        if match.stamp is not None:
            info["at"] = match.stamp.isoformat()
        head.append(
            {
                **item,
                "metadata": {**(item.get("metadata") or {}), "time_evidence": info},
            }
        )
    return head + [row for idx, row in enumerate(records) if idx not in positions]


def time_query(request: Any) -> str:
    """Explicit temporal filters take precedence over natural-language ordering."""
    if any(
        getattr(request, k, None)
        for k in ("as_of", "valid_from", "valid_to", "include_temporal_unknown")
    ):
        return ""
    return request.query


def assess_time(request: Any, memories: list[dict], *, thresholds=None) -> dict:
    """Ordinary confidence can be reduced by missing evidence, never manufactured by a date."""
    from .retrieval_confidence import assess_answerability

    base = assess_answerability(request.query, memories, thresholds=thresholds)
    intent = parse_time(time_query(request))
    if not intent or not memories:
        return base
    if base["reason"] in {"revision_not_found", "unreadable_query"}:
        return base
    now = datetime.now(timezone.utc)
    matches = [
        m
        for i, row in enumerate(memories[:_MAX_HEAD])
        if (m := _match(intent, row, i, False, now))
    ]
    selected = _choose(intent, matches)
    signals = {
        **base["signals"],
        "time_intent": intent.intent,
        "time_evidence": bool(selected),
    }
    if (
        not selected
        and intent.intent == "past"
        and (compact_time_evidence(memories[0].get("metadata") or {}) or {}).get(
            "intent"
        )
        == "past"
    ):
        # The second, current record may be just outside a one-item page.
        selected = [m for m in matches if m.position == 0]
        signals["time_evidence"] = bool(selected)
    if not selected and (
        intent.dates or intent.versions or intent.comparison or intent.intent == "past"
    ):
        # A temporal rank miss must not erase an independently detected
        # contradiction.  Both conflicting claims are useful evidence even
        # when neither carries trusted observation metadata for this query.
        # Preserve the conflict route so callers can surface both records and
        # let the reader resolve the disagreement.
        if signals.get("open_temporal_conflict"):
            return {"status": "weak", "reason": "open_temporal_conflict", "signals": signals}
        if signals.get("possible_conflict"):
            return {"status": "weak", "reason": "possible_conflict", "signals": signals}
        reason = (
            "incomplete_comparison"
            if intent.comparison
            else "version_not_found"
            if intent.versions
            else "date_not_found"
            if intent.dates
            else "history_not_found"
        )
        return {"status": "none", "reason": reason, "signals": signals}
    if (
        base["status"] == "none"
        and base["reason"] == "low_query_coverage"
        and selected
        and selected[0].position == 0
        and intent.topics
        and selected[0].overlap == len(intent.topics)
        and len(intent.topics) >= 2
        and (intent.dates or intent.versions)
        and not signals.get("open_temporal_conflict")
        and not signals.get("possible_conflict")
        and not (memories[0].get("metadata") or {}).get("no_direct_answer")
        and not any(any(c.isdigit() for c in topic) for topic in intent.topics)
    ):
        return {"status": "weak", "reason": "dated_topic_match", "signals": signals}
    if base["status"] == "confident" and (
        not selected
        or selected[0].position != 0
        or intent.comparison
        or not intent.topics
        or (intent.why and not selected[0].cause)
    ):
        return {
            "status": "weak",
            "reason": "insufficient_time_evidence",
            "signals": signals,
        }
    return {**base, "signals": signals}
