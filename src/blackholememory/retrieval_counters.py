"""Source-local counts scoped to a single work item or release."""

from __future__ import annotations

import re

from .retrieval_supporting import _APPENDIX

_ID = re.compile(
    r"(?<![\w./+-])(?:[a-z]{2,20}-\d+(?:\.\d+)*|v?\d+(?:\.\d+){1,4})(?![\w/+-]|\.\w)",
    re.I,
)
_ASK = re.compile(
    r"^(?:сколько|какое количество|каков[оа]?|how many|what (?:was|is)(?: the)?)\s+",
    re.I,
)
_UNSAFE = re.compile(
    r"(?i)\?|\b(?:if|unless|when|should|would|could|may|before|after|previous\w*|only|"
    r"plan\w*|next|todo|expected|proposed|target|example\w*|mock\w*|unverified|"
    r"invalid\w*|incorrect|not|never|instead|or|если|до|после|только|ранее|"
    r"план\w*|далее|пример\w*|ожидаем\w*|не|неверн\w*|вместо|или|нужно|будет|"
    r"questions?|synonyms?|вопросы?|синонимы?|unconfirmed|discarded|устарел\w*)\b"
)
_LABEL = re.compile(
    r"(?i)^(done|сделано|checks|проверки|(?:local )?results?|(?:локальные )?результаты?)\s*:\s*"
)
_SKIP = re.compile(r"(?i)^(?:next(?: steps?)?|risks?|далее|риски|files_touched)\s*:")
_PREFIX = re.compile(r"(?i)^(?:(?:release|version|task|релиз|версия|задача)\s+)?")
_NUMBER = r"(?:0|[1-9][0-9]{0,11})"
_SEP = r"(?:\s*[:=—]\s*|\s+)"
_ROWS = r"(?:rows?|records?|messages?|entries|events?|запис(?:ь|и|ей)|сообщени[йяе]|событи[йяе])"
_STATUS = {
    "pending": r"pending|waiting|ожидающ\w*|ожида[ею]т",
    "failed": r"failed|errors?|ошиб(?:ок|ки|ка|очных|кой|ками)|сбоев",
    "processed": r"processed|drained|обработан\w*",
}
_SUITES = {
    "focused": r"focused|targeted|целев(?:ых|ые|ом|ого|ой)|точечн(?:ых|ые|ом|ого|ой)",
    "full": r"full|полн(?:ых|ые|ом|ого|ой|ый)",
}
_TESTS = r"(?:pytest|tests?|тест(?:а|ы|ов)?)"
_PASS = r"(?:passed|прош(?:ли|ло|ел|ёл)|пройден[оы]?)"
_SBOM = r"(?:components?|компонент(?:а|ов|ы)?|count|количество|число)"
_COUNTER = re.compile(
    rf"(?P<label>{'|'.join(_STATUS.values())})(?:\s+{_ROWS})?{_SEP}{_NUMBER}(?:\s+{_ROWS})?"
    rf"|{_NUMBER}\s+(?P<reverse>{'|'.join(_STATUS.values())})(?:\s+{_ROWS})?",
    re.I,
)
_PROJECTION = (
    r"(?:projection[ _-]drain|выгрузк[ае] проекций|обработк[ае] очереди проекций)"
)
_QUEUE = re.compile(rf"(?i)(?:projection[ _-]+)?outbox\b|{_PROJECTION}\b")
_TEST_COUNT = {
    kind: re.compile(
        rf"(?:(?:{suite})(?:\s+{_TESTS})?{_SEP}{_NUMBER}(?:\s+{_TESTS})?\s+{_PASS}"
        rf"|{_NUMBER}\s+(?:{suite})\s+{_TESTS}\s+{_PASS}"
        rf"|(?:{suite})\s+{_TESTS}\s+{_PASS}{_SEP}{_NUMBER})",
        re.I,
    )
    for kind, suite in _SUITES.items()
}
_COMPONENTS = re.compile(
    rf"(?:SBOM(?:[ _-]+{_SBOM})?(?: count)?{_SEP}{_NUMBER}(?:\s+{_SBOM})?"
    rf"|{_NUMBER}\s+{_SBOM}\s+(?:in |в )?SBOM)",
    re.I,
)
_DRAIN = re.compile(
    rf"(?:drain(?:ed)?{_SEP})?({_NUMBER})(?:/({_NUMBER}))?(?:\s+{_ROWS})?", re.I
)
_OTHER_CHECK = re.compile(r"(?i)(?:[\w./-]+ +(?:ok|passed|pass|успешно)|ok|pass)\.?")
_SCOPE_CHANGE = re.compile(
    r"(?i:^(?:and|и|для|for|при|under|except)\b)|(?:^|\s)(?:and|и)\s+[A-ZА-ЯЁ]\w+"
)


def _identity(text: str) -> str:
    return text.lower().removeprefix("v") if "-" not in text else text.lower()


def counter_request(part: str) -> bool:
    """Reserve numeric questions for strict matching even when scope is ambiguous."""
    return bool(
        len(part) <= 512
        and _ASK.match(part.strip())
        and _ID.search(part)
        and (
            re.search(rf"(?i)\b(?:outbox|{_PROJECTION}|sbom)\b", part)
            or (
                re.search(rf"(?i)\b{_TESTS}\b", part)
                and re.search(rf"(?i)\b(?:{'|'.join(_SUITES.values())})\b", part)
            )
        )
    )


def counter_spec(part: str) -> tuple[str, str, set[str]] | None:
    if not counter_request(part):
        return None
    text = _ASK.sub("", part.strip().removesuffix("?")).lower()
    ids = _ID.findall(text)
    if len(ids) != 1 or _UNSAFE.search(text):
        return None
    text = _ID.sub("", text)
    # Unknown nouns and constraints must not disappear as stop words.
    if re.search(r"\boutbox\b", text):
        family, labels = "outbox", _STATUS
        grammar = rf"outbox|{_ROWS}|с|остал[ио]сь|осталось|осталась|remain(?:ed)?|there"
    elif re.search(rf"\b{_PROJECTION}\b", text):
        family, labels = "drain", {"processed": _PROJECTION}
        grammar = (
            rf"{_ROWS}|processed|drained|by|обработал[оа]?|обработано|прошло|через"
        )
    elif re.search(r"\bsbom\b", text):
        family, labels = "sbom", {"components": "sbom"}
        grammar = rf"{_SBOM}|included|contained|содержит|вошло|включено"
    else:
        family, labels = "tests", _SUITES
        if not re.search(rf"\b{_TESTS}\b", text) or not re.search(
            rf"\b{_PASS}\b", text
        ):
            return None
        grammar = rf"{_TESTS}|{_PASS}|прогон[ае]?|набор[ае]?|suite|run"
    wanted = {k for k, label in labels.items() if re.search(rf"\b(?:{label})\b", text)}
    allowed = (
        rf"{grammar}|{'|'.join(labels.values())}|в|на|для|у|по|и|из|было|были|при|"
        r"релиз[ае]?|версии|задач[еи]|the|in|for|of|on|at|and|was|were|did|release|version|task|count"
    )
    if not wanted or re.sub(rf"\b(?:{allowed})\b", "", text).strip(" ,"):
        return None
    return _identity(ids[0]), family, wanted


def _reading(text: str, family: str) -> set[str]:
    if family == "tests":
        return {
            name for name, pattern in _TEST_COUNT.items() if pattern.fullmatch(text)
        }
    if family == "sbom":
        return {"components"} if _COMPONENTS.fullmatch(text) else set()
    queue = _QUEUE.match(text)
    if not queue or queue[0].lower().endswith("outbox") != (family == "outbox"):
        return set()
    rest = text[queue.end() :].lstrip(" :=")
    drain = _DRAIN.fullmatch(rest)
    if drain and (family == "drain" or re.match(r"(?i)drain", rest)):
        if not drain[2] or int(drain[1]) <= int(drain[2]):
            return {"processed"}
    seen = set()
    while rest:
        counter = _COUNTER.match(rest)
        if not counter:
            return set()
        label = counter["label"] or counter["reverse"]
        status = next(k for k, p in _STATUS.items() if re.fullmatch(p, label, re.I))
        if status in seen:
            return set()
        seen.add(status)
        rest = rest[counter.end() :]
        if rest:
            sep = re.match(r"(?:\s*,\s*|\s+(?:(?:and|и)\s+)?)", rest, re.I)
            if not sep:
                return set()
            rest = rest[sep.end() :]
    return seen


def counter_span(part: str, content: str) -> tuple[int, int] | None:
    """Return original offsets for one complete, unambiguous counter statement."""
    if len(content) > 12288 or not (request := counter_spec(part)):
        return None
    identity, family, wanted = request
    source = _APPENDIX.split(content, maxsplit=1)[0]
    scoped = False
    answer = None
    for line in re.finditer(r"[^\r\n]+", source):
        text = line[0].strip()
        if line.start() == 0 and re.fullmatch(
            r"(?i)(?:[\w-]+ )?(?:hybrid session record|checkpoint):", text
        ):
            continue
        if not text or _SKIP.match(text):
            continue
        if len(text) > 1600 or _UNSAFE.search(text):
            return None
        header = _LABEL.match(text)
        body = _LABEL.sub("", text)
        ids = _ID.findall(body)
        if ids:
            if scoped or len(ids) != 1 or _identity(ids[0]) != identity:
                return None
            scoped = True
            start = _PREFIX.match(body).end()
            subject = _ID.match(body, start)
            if not subject:
                return None
            body = body[subject.end() :].lstrip(" :—")
        elif not scoped or not header or header[1].lower() in {"done", "сделано"}:
            return None
        offset = line.start() + len(line[0].rstrip()) - len(body)
        for field in re.finditer(r"[^;]+", body):
            value = field[0].strip()
            reading = value.removesuffix(".").replace("_", " ")
            found = _reading(reading, family)
            if wanted <= found:
                if answer is not None:
                    return None
                start = offset + field.start() + len(field[0]) - len(field[0].lstrip())
                answer = start, start + len(value)
            elif found & wanted:
                return None
            elif not found and not _OTHER_CHECK.fullmatch(value):
                if any(
                    _reading(reading, k)
                    for k in ("outbox", "drain", "tests", "sbom")
                    if k != family
                ):
                    continue
                # Only a done field may contain a free-form description. A
                # heading inside checks could switch the scope of later counts.
                if (
                    not header
                    or header[1].lower() not in {"done", "сделано"}
                    or _SCOPE_CHANGE.search(value)
                    or re.search(r"\d", value)
                ):
                    return None
    return answer
