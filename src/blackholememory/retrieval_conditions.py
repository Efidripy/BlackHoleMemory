"""Abstain when a near match substitutes a different subject or condition.

These are vetoes, never positive evidence. Neither a large rank gap nor
another record mentioning a missing word proves a condition on this fact.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timezone

from .retrieval_evidence import strip_questions
from .retrieval_supporting import _APPENDIX, _flag

_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
_YEAR = re.compile(r"(?<![\w.-])(?:19|20)\d{2}(?!\w|[.]\d|-\d)")
_CALENDAR = re.compile(
    r"(?i)\b(?:in|of|during|from|at|since|after|before|year|в|за|летом|зимой|осенью|весной)"
    r"\s+(?:the\s+)?(?:19|20)\d{2}\b|\b(?:19|20)\d{2}[- ](?:го|м|год\w*)\b"
)
_NAME = re.compile(r"(?<![\w.-])[A-Z][a-z]{2,}(?:[ \t]+[A-Z][a-z]{2,}){1,5}(?![\w-])")
_MODEL = re.compile(
    r"(?<![\w.-])([A-Z][a-z]{2,})[ \t]+([A-Z]{1,4}\d{0,4}[A-Z]?)(?![\w-]|\.\w)"
)
_FAMILY_PREFIX = re.compile(
    r"(?<![\w.-])(?:the\s+)?"
    r"(?P<name>[A-Z][a-z]{2,}(?:[ \t]+[A-Z][a-z]{2,}){0,3})\s+family\b"
)
_FAMILY_OF = re.compile(
    r"\bfamily\s+of\s+(?P<name>[A-Z][a-z]{2,}(?:[ \t]+[A-Z][a-z]{2,}){0,3})\b"
)
_FAMILY_RU = re.compile(
    r"(?<![\w-])(?:сем(?:ья|ейств\w*)\s+(?P<prefix>[А-ЯЁ][а-яё]{2,}(?:\s+[А-ЯЁ][а-яё]{2,}){0,3})"
    r"|(?P<suffix>[А-ЯЁ][а-яё]{2,}(?:\s+[А-ЯЁ][а-яё]{2,}){0,3})\s+сем(?:ья|ейств\w*))\b"
)
_HOUSE_RU = re.compile(
    r"\bдом(?:а|у|ом|е)?\s+(?P<name>[А-ЯЁ][а-яё]{2,})\b"
)
_HOUSE_OF_EN = re.compile(
    r"\b(?:house|House)\s+of\s+(?P<name>[A-Z][a-z]{2,}(?:[ \t]+[A-Z][a-z]{2,}){0,2})\b"
)
_PLACE = re.compile(
    r"\b(?:порт|станци[яию]|пристан[ьи]|деревн[яюе]|город[а-е]?|аэропорт[ае]?|"
    r"пос[её]л(?:ок|ке)|маяк[ае]?|озер[оае]|рек[аеу]|остров[ае]?|"
    r"port|lake|mount|station|island|river)\s+([А-ЯЁA-Z][а-яёa-z]{2,})\b"
)
_ROUTE = re.compile(
    r"(?i)\b(?:through|via|using|через|посредством)\s+(?:the\s+)?"
    r"([^\W\d_][\w-]*(?:\s+[\w-]+){1,4})\s*\?$"
)
# A model family often spans several distinct products. Only test an
# explicit noun phrase immediately following a model, not prose verbs.
_PRODUCT = re.compile(
    r"\b([A-Z][a-z]{2,}\s+[A-Z]+\d+[A-Za-z]*)\s+"
    r"([a-z]{3,}\s+[a-z]{3,})\s*\?$"
)
_SKIP = frozenset(
    "the what which where when whose have does how can will would did was were should is are "
    "and after before through with from its their his her for that this why who "
    "сколько какая какой какие этот эту для при через где как".split()
)
# Each row represents mutually distinguishing alternatives, one column per
# value. Match complete words including ordinary case endings.
_AXES = (
    (
        r"summer|летн\w*|летом",
        r"winter|зимн\w*|зимой",
        r"spring|весенн\w*|весной",
        r"autumn|fall|осенн\w*|осенью",
    ),
    (
        r"daytime|day(?= (?:bus|train|tram|ferry|tour|route|service)\b)|midday|noon|дневн\w*|днем|полуденн\w*",
        r"night(?:time|ly)?|ночн\w*|ночью",
        r"morning|утренн\w*|утром",
        r"evening|вечерн\w*|вечером",
    ),
    (r"upper|верхн\w*", r"lower|нижн\w*"),
    (
        r"inner|inside|interior|internal|внутренн\w*|внутри",
        r"outer|outside|exterior|external|внешн\w*|снаружи",
    ),
    (r"youth|junior|children['’]?s?|детск\w*|юношеск\w*", r"adult[s]?|взросл\w*"),
    (r"public|публичн\w*", r"private|приватн\w*|частн\w*", r"shared|общедоступн\w*"),
    (
        r"north(?:ern)?|северн\w*",
        r"south(?:ern)?|южн\w*",
        r"east(?:ern)?|восточн\w*",
        r"west(?:ern)?|западн\w*",
    ),
    (r"single|solo|одноместн\w*", r"tandem|double|two-person|двухместн\w*|тандем\w*"),
    (
        r"scooters?|самокат\w*",
        r"bicycles?|bikes?|велосипед\w*|тандем\w*|tandems?",
        r"skateboards?|скейтборд\w*",
        r"skis|лыж\w*",
        r"skates|коньки|коньков",
    ),
    (
        r"ceramic\w*|керамическ\w*",
        r"steel|стальн\w*",
        r"wooden|wood|деревянн\w*",
        r"glass|стеклянн\w*",
        r"plastic|пластиков\w*",
        r"alumini?um|алюминиев\w*",
        r"silk|шелков\w*",
        r"cotton|хлопков\w*",
    ),
    (r"electric|электрическ\w*", r"manual|ручн\w*", r"diesel|дизельн\w*"),
    (r"weekdays?|будн\w*", r"weekends?|выходн\w*"),
    (
        r"mondays?|понедельник\w*",
        r"tuesdays?|вторник\w*",
        r"wednesdays?|сред[ауые]|средам",
        r"thursdays?|четверг\w*",
        r"fridays?|пятниц\w*",
        r"saturdays?|суббот\w*",
        r"sundays?|воскресен\w*",
    ),
)
_PATTERNS = tuple(
    tuple(re.compile(rf"(?<![\w-])(?:{value})(?![\w-])") for value in axis)
    for axis in _AXES
)
_ALTERNATIVE = re.compile(
    r"(?i)\b(?:versus|vs|compare|between|instead of|rather than|or|или|сравн\w*|между|вместо)\b"
)

_TECH = re.compile(
    r"(?im)^(?:hybrid session record|done|checks|сделано|проверки|task id):"
)
_BOUNDARY = re.compile(
    r"(?i)\b(?P<side>до|после|перед|before|after)\s+(?:the\s+)?"
    r"(?:официальн\w+\s+|official\s+)?"
    r"(?P<event>открыти\w*|закрыти\w*|начал[ао]|окончани\w*|регистраци\w*|"
    r"opening|closing|registration|departure|arrival)\b"
)


def _normal(text):
    return text.casefold().replace("ё", "е")


def _names(text):
    for match in _NAME.finditer(text):
        names = match[0].lower().split()
        while names and names[0] in _SKIP:
            names = names[1:]
        if len(names) >= 2:
            yield names


def _words(text):
    return {_normal(m[0]) for m in _TOKEN.finditer(text) if len(m[0]) >= 3} - _SKIP


def _word_match(word, words):
    if word in words:
        return True
    if word.isascii():
        return word + "s" in words or (word.endswith("s") and word[:-1] in words)
    from .retrieval_inflection import _case_pair

    return any(w[:3] == word[:3] and _case_pair(word, w) for w in words)


def _families(text):
    """Return explicit family labels so evidence cannot cross product families."""
    for pattern in (_FAMILY_PREFIX, _FAMILY_OF):
        for match in pattern.finditer(text):
            yield _normal(match.group("name"))
    for match in _FAMILY_RU.finditer(text):
        yield _normal(match.group("prefix") or match.group("suffix"))
    for pattern in (_HOUSE_RU, _HOUSE_OF_EN):
        for match in pattern.finditer(text):
            yield _normal(match.group("name"))


def _identity(query, body, text):
    for name in _names(query):
        if " ".join(name) in text:
            continue
        for other in _names(body):
            if len(name) == len(other) and name[0] == other[0] and name != other:
                return "name"
    for family, code in _MODEL.findall(query):
        variants = {v for f, v in _MODEL.findall(body) if f == family}
        if variants and code not in variants:
            return "model"
    asked_families = set(_families(query))
    observed_families = set(_families(body))
    if asked_families and observed_families and asked_families.isdisjoint(
        observed_families
    ):
        return "family"
    places = _PLACE.findall(body)
    for name in _PLACE.findall(query):
        if any(other[:2] == name[:2] for other in places) and not _word_match(
            _normal(name), _words(body)
        ):
            return "place"
    return None


_MEASURE = re.compile(
    r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(mm|cm|km|mg|kg|ml|ms|mmol|mb|gb|"
    r"мм|см|км|мг|кг|мл|мс|мб|гб|seconds?|minutes?|hours?|days?|"
    r"минут[ыау]?|секунд[ыау]?|час(?:а|ов)?|дн(?:я|ей))\b"
)


_UNIT = {
    spelling: unit
    for unit, names in {
        "mm": "мм mm",
        "cm": "см cm",
        "km": "км km",
        "mg": "мг mg",
        "kg": "кг kg",
        "ml": "мл ml",
        "ms": "мс ms",
        "mb": "мб mb",
        "gb": "гб gb",
        "second": "second seconds секунд секунда секунды секунду",
        "minute": "minute minutes минут минута минуты минуту",
        "hour": "hour hours час часа часов",
        "day": "day days дня дней",
    }.items()
    for spelling in names.split()
}


def _measurements(text):
    return {(n.replace(",", "."), _UNIT.get(u, u)) for n, u in _MEASURE.findall(text)}


def _mismatch(query, body):
    """Check a single factual record. Do not mix qualifiers across sources."""
    text = _normal(body)
    asked = _normal(query)
    if reason := _identity(query, body, text):
        return reason
    if _CALENDAR.search(asked):
        years, observed = set(_YEAR.findall(asked)), set(_YEAR.findall(text))
        if len(years) == 1 and observed and not years & observed:
            return "year"
    if _TECH.search(body):
        return None
    boundary = _BOUNDARY.search(asked)
    if boundary:
        before = {"до", "перед", "before"}
        sides = {
            m["side"] in before
            for m in _BOUNDARY.finditer(text)
            if _word_match(boundary["event"], {m["event"]})
        }
        if sides and (boundary["side"] in before) not in sides:
            return "boundary"
        if (
            not sides
            and not _word_match(boundary["event"], _words(text))
            and re.search(r"\b(?:только|исключительно|only|exclusively)\b", text)
        ):
            return "boundary"
    units = _measurements(asked)
    if len(units) == 1:
        number, unit = next(iter(units))
        observed_units = {u for n, u in _measurements(text) if n == number}
        if observed_units and unit not in observed_units:
            return "unit"
    for axis in _PATTERNS:
        requested = [p for p in axis if p.search(asked)]
        if (
            len(requested) == 1
            and not requested[0].search(text)
            and any(p.search(text) for p in axis)
        ):
            return "condition"
    for pattern in (_ROUTE, _PRODUCT):
        found = pattern.search(query)
        if not found:
            continue
        words = _words(text)
        phrase = _words(found[found.lastindex])
        if len(phrase) >= 2 and sum(not _word_match(w, words) for w in phrase) >= 2:
            if pattern is _ROUTE and not phrase & words:
                continue
            if pattern is _PRODUCT and _normal(found[1]) not in text:
                continue
            return "object"
    return None


def _body(row):
    raw = row.get("content") or row.get("memory") or ""
    if not isinstance(raw, str) or not raw or len(raw) > 2400:
        return ""
    return _APPENDIX.split(strip_questions(raw), maxsplit=1)[0]


def _boundary_candidate(asked, text):
    """A closed service can describe the interval preceding opening."""
    boundary = _BOUNDARY.search(asked)
    if not boundary:
        return False
    if any(
        _word_match(boundary["event"], {m["event"]}) for m in _BOUNDARY.finditer(text)
    ):
        return True
    return bool(
        boundary["side"] in {"перед", "до", "before"}
        and boundary["event"].startswith(("открыти", "opening"))
        and re.search(
            r"\b(?:пока|когда|while|when)\b[^.!?;\n]{0,80}\b"
            r"(?:закрыт[аоы]?|closed|еще не открыт[аоы]?)\b",
            text,
        )
    )


def _alternative(query, first, others, reason):
    """A competing reading must carry the missing condition and subject together."""
    from .retrieval_parts import _project, split_parts
    from .retrieval_record_time import record_time

    asked = _normal(query)
    project = _project(first)
    if not project:
        return False
    wanted = _words(asked)
    lead = _normal(_body(first))
    shared = wanted & _words(lead)
    # Keep the discriminating nouns in the same record as the correction.
    # A different object sold at the same store is not corroboration.
    multipart = bool(split_parts(query))
    now = datetime.now(timezone.utc)
    for row in others:
        if _project(row) != project or any(
            _flag(row, k)
            for k in (
                "open_temporal_conflict",
                "possible_conflict",
                "archived_at",
                "no_direct_answer",
            )
        ):
            continue
        if any(
            layer.get("lifecycle") not in (None, "active")
            for layer in (row, row.get("metadata") or {})
        ):
            continue
        body = _body(row)
        text = _normal(body)
        words = _words(text)
        if not text or len(wanted & words) < 2:
            continue
        if reason == "boundary":
            # Match the subject independently from its paraphrased state.
            topic = shared - _words(_BOUNDARY.search(asked)[0])
            if not _boundary_candidate(asked, text) or sum(
                _word_match(w, words) for w in topic
            ) < max(2, len(topic) * 0.75):
                continue
        elif (
            not multipart
            and shared
            and sum(_word_match(w, words) for w in shared) * 4 <= len(shared) * 3
        ):
            continue
        if record_time(row, now=now) in (
            "expired",
            "future",
            "conflict",
        ):
            continue
        if any(" ".join(name) not in text for name in _names(query)):
            continue
        if reason == "year" and not set(_YEAR.findall(asked)) <= set(
            _YEAR.findall(text)
        ):
            continue
        if reason == "unit" and not _measurements(asked) <= _measurements(text):
            continue
        if reason == "condition" and any(
            p.search(asked) and not p.search(lead) and not p.search(text)
            for axis in _PATTERNS
            for p in axis
        ):
            continue
        if reason == "model" and not set(_MODEL.findall(query)) <= set(
            _MODEL.findall(body)
        ):
            continue
        if reason == "place" and not all(
            _word_match(_normal(w), _words(text)) for w in _PLACE.findall(query)
        ):
            continue
        if reason == "object" and any(
            not all(_word_match(w, _words(text)) for w in _words(m[m.lastindex]))
            for pattern in (_ROUTE, _PRODUCT)
            if (m := pattern.search(query))
        ):
            continue
        if not _mismatch(query, body):
            return True
    return False


def mismatched_condition(
    query: str, rows: list[Mapping], *, review=False
) -> str | None:
    if not rows or len(query) > 512 or "?" not in query or _ALTERNATIVE.search(query):
        return None
    row = rows[0]
    if _flag(row, "possible_conflict") or _flag(row, "open_temporal_conflict"):
        return None
    body = _body(row)
    if not body:
        return None
    reason = _mismatch(query, body)
    if reason and _alternative(query, row, rows[1:5], reason):
        return "competing_evidence" if review else None
    return reason


def _fact_question(query, hits):
    """Short prose often has high topic overlap even for a missing attribute."""
    if not hits or not 12 <= len(query) <= 512 or "?" not in query:
        return False
    body = _body(hits[0])
    return bool(
        body
        and len(body) <= 600
        and len(_TOKEN.findall(query)) >= 4
        and not _TECH.search(body)
        and not _flag(hits[0], "open_temporal_conflict")
        and not _flag(hits[0], "possible_conflict")
    )


def evidence_prompt(base, query, hits):
    if not _fact_question(query, hits):
        return base
    return (
        "Проверь, можно ли строго вывести ответ из текста. Для каждой части вопроса "
        "проверь одновременно объект, запрошенное свойство и все ограничения. "
        "В direct_answers допустимы только записи, доказывающие ответ на эту часть. "
        "Если пришлось бы изменить одно слово в вопросе, чтобы факт подошёл, "
        "оставь запись в useful_context. Отсутствие сведений не доказывает отрицание. "
        "Не переноси свойства между вариантами объекта, периодами или группами. "
        "Сохраняй прямые перефразировки, разные падежи и доказанные части составного ответа. "
        "При отсутствии ответа у всех кандидатов верни пустой direct_answers. " + base
    )


def consensus_skip(query, hits):
    """Revisit competing readings. An unsupported condition needs no model vote."""
    reason = mismatched_condition(query, hits, review=True)
    if reason == "competing_evidence" or (not reason and _fact_question(query, hits)):
        return None
    return "condition_mismatch" if reason else "confident_head"
