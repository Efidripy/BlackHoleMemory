"""Small, field-specific readings for offline report verification.

These readers return verbatim offsets only. A requirement, an outstanding
problem and an explicit negative observation are different kinds of evidence.
None of them establish completion of a requested action.
"""

from __future__ import annotations

import re
from datetime import date

from .retrieval_references import references
from .retrieval_time import _MONTH_DAY, _MONTH_NUMBERS

# Keep vocabulary local to these readers. These aliases must not widen
# retrieval or transform a question about a requirement into an action.
_TERMS = {
    word: words[0]
    for words in (
        ("require", "потребовали", "требовали"),
        ("explicit", "явно", "explicitly"),
        ("specify", "указывать", "указать"),
        ("per", "каждого", "отдельных"),
        ("remained", "осталось"),
        ("unresolved", "нерешенным", "незакрытым"),
        ("external", "реальный", "внешний"),
        ("sent", "отправляли", "выполняли"),
    )
    for word in words[1:]
}

_UNSAFE = re.compile(
    r"(?i)\?|\b(?:before|previously|prior|example|sample|pending|if|unless|expected|"
    r"(?<!read )(?<!-)only|except|instead|maybe|unknown|unverified|proposed|mock|cancelled|planned|"
    r"plan|retracted|invalid|should|would|must|might|could|may|never|not|failed|risk|possible|will|todo|draft|"
    r"without|future|hypothetical|uncertain|or|deferred|unconfirmed|canceled|unavailable|"
    r"до|ранее|без|кроме|если|не|нет|пример|цель|будет|нужно|план\w*|ожида\w*|"
    r"отмен\w*|возможно|услови\w*|предлож\w*|неверн\w*|исключ\w*)\b"
)
_DONE = re.compile(
    r"(?i)\b(?:closed|completed|verified|hardened|implemented|restarted|validated|"
    r"закрыт\w*|завершен\w*|проверен\w*|реализован\w*|перезапущен\w*)\b"
)
_REGISTRY = re.compile(
    r"(?i)\bреестре лимитов(?: ресурсов)? \((?:resource )?registry, "
    r"\d{1,9} (?:записей|записи|запись|records?|entries)\)"
)
_SUITE_QUERY = re.compile(
    r"(?i)^(?:сколько (?P<metric>(?:профильных|целевых) тестов прошло )?"
    r"при (?:закрытии|проверке) |how many (?P<english>focused tests passed )?"
    r"(?:at|in|during) (?:the (?:closure|review) of )?)"
    r"(?P<owner>[a-z]{2,12}-\d{1,8}(?:\.\d+)*) (?:для|for) "
    r"(?P<topic>отч[её]тов|серии|reports?|series) (?P<series>[a-z]{1,6}\d{1,6})$"
)
_SUITE_VALUE = re.compile(
    r"(?i)focused (?:tests? )?\d{1,8} passed(?:/\d{1,8} warnings?)?\.?"
)


def parallel_suites(parts):
    """Only inherit an omitted metric between two explicitly scoped counts."""
    if len(parts) != 2:
        return None
    left, right = (_SUITE_QUERY.fullmatch(part) for part in parts)
    if (
        not left
        or not right
        or not (left["metric"] or left["english"])
        or left["owner"].casefold() == right["owner"].casefold()
    ):
        return None
    return left, right


def suite_reading(spec, text, fields):
    """Bind the suite to its closed work item, excluding totals and other series."""
    owner, series = spec["owner"].casefold(), spec["series"].casefold()
    if fields:
        offset, scope = fields.get("done", fields.get("сделано", (0, "")))
        start, checks = fields.get("checks", fields.get("проверки", (0, "")))
        title = fields.get("title", fields.get("заголовок", (0, "")))[1]
        if (
            not checks
            or start <= offset
            or references(checks)
            or set(references(title)) - {owner}
            or _UNSAFE.search(title)
        ):
            return None
    else:
        # A compact closeout can put the reading directly after the work
        # sentence. Never reinterpret a malformed multi-line report this way.
        if len(text) > 1600 or len(text.strip().splitlines()) != 1:
            return None
        boundary = re.search(r"(?i)(?<=\. )focused ", text)
        if not boundary:
            return None
        start = boundary.start()
        scope, checks = text[:start], text[start:]
        if re.search(r"(?i)\b(?:tests?|тест\w*|pytest|suite|focused|passed)\b", scope):
            return None
    subject = scope.partition(";")[0]
    if (
        not re.match(
            rf"(?i)^{re.escape(owner)} (?:closed|completed|заверш[её]н|закрыт)\b",
            subject,
        )
        or _UNSAFE.search(subject)
        or _UNSAFE.search(checks)
        or re.search(r"(?i)\b(?:retract\w*|invalid\w*|отозван\w*|неверн\w*)\b", scope)
        or len(re.findall(r"(?i)\bfocused\b", scope + " " + checks)) != 1
        or any(
            key != owner and not key.startswith(series + ".")
            for key in references(scope)
        )
        or set(re.findall(r"(?i)\b[a-z]{1,6}\d{1,6}\b", subject.casefold())) != {series}
        or (
            spec["topic"].casefold().startswith(("отч", "report"))
            and not re.search(r"(?i)\b(?:reports?|отч[её]т\w*)\b", subject)
        )
    ):
        return None
    value = checks.partition(";")[0]
    if _SUITE_VALUE.fullmatch(value):
        return start, start + len(value)
    return None


def registry_reading(text: str, keys: set[str], terms: set[str]):
    """Accept an inline count in a short, separately verified decision note."""
    if len(keys) != 1 or terms != {"limit", "record", "registry"} or len(text) > 1600:
        return None
    if set(references(text)) != keys or len(re.findall(r"(?i)\bregistry\b", text)) != 1:
        return None
    # The citation and the decision must both precede any appendix. Never
    # scan a report with failed field validation as an unstructured note.
    lines = text.rstrip().splitlines()
    if len(lines) != 2 or ":" in lines[0]:
        return None
    label = re.match(r"(?i)^решение ([\w.-]+) проверено[.:]", lines[1])
    if (
        not label
        or label[1].casefold() not in keys
        or _UNSAFE.search(re.sub(r"(?i)\bбез потерь\b", "", lines[1]))
        or re.search(
            r"(?i)\b(?:если|услови\w*|отмен\w*|неверн\w*|ошибочн\w*)\b", lines[1]
        )
    ):
        return None
    match = _REGISTRY.search(lines[0])
    if not match:
        return None
    sentence = re.split(r"(?<=[.!?])\s+", lines[0][: match.start()])[-1]
    if (
        _UNSAFE.search(lines[0][: match.end()])
        or re.search(
            r"(?i)\b(?:исправлен\w*|устарел\w*|неверн\w*|ошибочн\w*|план\w*|реестр\w*)\b",
            lines[0][match.end() :],
        )
        or not re.search(
            r"(?i)\b(?:задан[аоы]?|указан[аоы]?|определен[аоы]?|содержится) в $",
            sentence,
        )
        or not lines[0][match.end() :].startswith(".")
    ):
        return None
    return match.span()


def _reading(field, pattern):
    """Match one complete assertion, retaining its polarity and qualifiers."""
    start, line = field
    matches = [
        m
        for m in re.finditer(r"[^;]+", line)
        if re.fullmatch(pattern, m[0].strip(), re.I)
    ]
    if len(matches) == 1:
        match = matches[0]
        return start + match.start() + len(match[0]) - len(
            match[0].lstrip()
        ), start + match.end()
    return None


def _dated_suite(part, terms, header, done, checks):
    """The test label owns its count. A date in the question binds the heading."""
    day = _MONTH_DAY.search(part.casefold())
    if (
        not day
        or len(_MONTH_DAY.findall(part.casefold())) != 1
        or not {"integration", "test", "passed"} <= terms
    ):
        return None
    try:
        stamp = date.fromisoformat(header[:10])
    except ValueError:
        return None
    if stamp.month != _MONTH_NUMBERS[day["month"]] or stamp.day != int(day["day"]):
        return None
    if day["year"] and stamp.year != int(day["year"]):
        return None
    line = checks[1]
    if _UNSAFE.search(line) or len(re.findall(r"(?i)\bintegration\b", line)) != 1:
        return None
    suite = re.search(r"(?i)\b([\w]+?)(?:-related)? integration\b", line)
    if not suite or suite[1].casefold() not in terms:
        return None
    if "refresh" in terms and not re.search(r"(?i)\brefreshed\b", line):
        return None
    names = terms - {"integration", "test", "passed", "refresh"}
    if not names or not names <= set(re.findall(r"\w+", done.casefold())):
        return None
    return _reading(
        checks, r"[\w]+(?:-related)? integration (?:selection|tests?): \d+ passed\.?"
    )


def observation(part, terms, keys, header, fields):
    """Read an observed state, explicit rule or measurement in its own scope."""
    terms = {_TERMS.get(word, word) for word in terms}
    done = fields.get("done", (0, ""))[1]
    title = fields.get("title", (0, ""))[1]
    checks = fields.get("checks", (0, ""))
    notes = fields.get("risks/notes", (0, ""))
    decision = fields.get("decisions", fields.get("decision", (0, "")))
    if (
        not done
        or _UNSAFE.search(part.rstrip("?"))
        or _UNSAFE.search(done)
        or _UNSAFE.search(title)
        or re.search(r"(?i)\bno(?!-)\b", done + " " + title)
        or re.search(r"(?i)\b(?:no|или|либо)\b", part)
    ):
        return None
    if _MONTH_DAY.search(part.casefold()):
        if not keys or keys == {header[:10]}:
            return _dated_suite(part, terms, header, done, checks)
        return None
    if not keys:
        if not {"need", "view", "live", "data"} <= terms:
            return None
        # A requirement stated at installation is not evidence that an
        # operator actually accessed anything.
        names = terms - {"need", "view", "live", "data", "operator", "first"}
        if (
            len(names) >= 2
            and names <= set(re.findall(r"\w+", title.casefold()))
            and re.search(r"(?i)\binstalled and validated\b", done)
            and re.search(r"(?i)\bvalidated\b", part)
            and names & set(re.findall(r"\w+", done.casefold()))
            and not _UNSAFE.search(checks[1])
            and re.fullmatch(
                r"(?i)live data view requires (?:[\w-]+ ){1,6}(?:session|token|key)\.?",
                notes[1],
            )
            and not _UNSAFE.search(notes[1])
        ):
            return notes[0], notes[0] + len(notes[1])
        return None

    if not _DONE.search(done):
        return None
    owners = set(references(title + "\n" + done))
    primary = owners & keys
    if len(primary) != 1:
        return None
    owner = next(iter(primary))
    if any(not key.startswith(owner + "-") for key in owners - primary):
        return None
    if re.search(r"(?i)\b(?:после|after)\b", part) and "restart" not in terms:
        if not re.search(
            rf"(?i)\b(?:после|after) {re.escape(owner)}(?![\w.-])", part.rstrip(".?")
        ):
            return None
    # A wider audit may be named alongside the snapshot in the same note.
    context = keys - primary
    if context and not (context == set(references(notes[1])) and "audit" in terms):
        return None
    if (
        _UNSAFE.search(checks[1])
        or re.search(r"(?i)\bno\b", checks[1])
        or not re.search(
            r"(?i)\b(?:pass(?:ed)?|verified|ready|healthy|restart)\b", checks[1]
        )
    ):
        return None
    if {"range", "latency", "restart"} <= terms:
        topics = terms - {"range", "latency", "restart"}
        if len(topics) != 1 or not re.search(
            r"(?i)\b(?:after|после) (?:restart|перезапуска)\b", part
        ):
            return None
        name = re.escape(next(iter(topics)))
        pattern = rf"{name} latency (\d+(?:\.\d+)?)[–-](\d+(?:\.\d+)?) ?(?:ms|мс)\.?"
        match = re.search(rf"(?i)(?:^|;\s*)restart;\s*{pattern}(?=;|$)", checks[1])
        if (
            match
            and float(match[1]) <= float(match[2])
            and re.search(r"(?i)\brestarted\b", done)
            and len(re.findall(r"(?i)\blatency\b", checks[1])) == 1
        ):
            return _reading(checks, pattern)
        return None
    if {"resource", "explicit", "require", "per"} <= terms:
        if terms - {
            "resource",
            "explicit",
            "require",
            "specify",
            "per",
            "per-resource",
            "route",
        }:
            return None
        rule = decision[1].partition(";")[0]
        if (
            not _UNSAFE.search(rule)
            and re.search(r"(?i)\bper-resource\b", done)
            and re.match(r"(?i)^per-resource ", rule)
            and ("route" not in terms or " routes " in rule.casefold())
            and not re.search(
                r"(?i)\b(?:if|unless|except|only|pending|invalid|retracted|per-resource|conditional|proposed|rejected)\b",
                decision[1][len(rule) :],
            )
        ):
            return _reading(
                decision,
                r"per-resource (?:routes|requests|operations) require explicit [\w-]+\.?",
            )
        return None
    if _UNSAFE.search(notes[1]) or set(references(notes[1])) - keys:
        return None
    if {"status", "session"} <= terms:
        names = terms - {"status", "session", "вспомни", "audit"}
        if len(names) != 1 or not re.search(r"(?i)\b(?:после|after)\b", part):
            return None
        name = re.escape(next(iter(names)))
        if len(re.findall(r"(?i)\bsession\b", notes[1])) == 1:
            return _reading(
                notes,
                rf"current {name} session (?:detached|attached|idle|active|detached/idle)\.?",
            )
    if {"remained", "unresolved"} <= terms:
        names = terms - {"remained", "unresolved", "старых", "защите", "report"}
        names -= set(re.findall(r"\w+", title.casefold()))
        if (
            len(names) == 1
            and re.search(r"(?i)\b(?:после|after)\b", part)
            and len(re.findall(r"(?i)\bbacklog\b", notes[1])) == 1
        ):
            name = re.escape(next(iter(names)))
            return _reading(
                notes, rf"(?:[\w-]+ )?{name} backlog is pre-existing and untouched\.?"
            )
    if terms in (
        {"sent", "external", "search", "query"},
        {"sent", "search", "query"},
    ):
        if re.search(r"(?i)\b(?:ли|was|were)\b", part) and re.search(
            r"(?i)\blive[- ]search\b", done
        ):
            if len(re.findall(r"(?i)\b(?:search|request|sent)\b", notes[1])) == 2:
                return _reading(notes, r"no external search request\.?")
    return None
