"""Match a checkpoint's completed work to a single labelled check result."""

from __future__ import annotations

import re

from .retrieval_counters import counter_request, counter_span
from .retrieval_measurements import measurement_request, measurement_span
from .retrieval_supporting import _APPENDIX, _WORD, _anchors

_DONE = re.compile(r"(?im)^(?:done|сделано):[ \t]*(.{1,1400})$")
_CHECKS = re.compile(r"(?im)^(?:checks|проверки):[ \t]*(.{1,1600})$")
_ISSUE = re.compile(r"(?<![\w.-])[a-z]{2,12}-\d+(?:\.\d+)*(?![\w-]|\.\w)", re.I)
_UNSAFE = re.compile(
    r"(?i)\b(?:if|unless|expected|pending approval|proposed|planned|should|would|"
    r"unverified|mock|example|invalid(?:ated)?|unreliable|incorrect|discarded|not|never|"
    r"если|ожида\w*|пример|план\w*|не|неверн\w*|недействительн\w*|ошибочн\w*)\b|\?"
)
_PASSED = re.compile(
    r"(?i)(?:\d+ focused tests? passed|focused (?:tests? )?\d+(?: tests?)? passed|"
    r"\d+ целевых тестов (?:прошли|пройдено))\.?"
)
_GRAPH = re.compile(
    r"(?i)live (?:(\d{1,12})/(\d{1,12}) parsed, \d+ errors?, )?\d+ nodes?, \d+ edges?\.?"
)
_OTHER_SCOPE = re.compile(
    r"(?i)\b(?:[\w.-]+ (?:metadata )?parsers?|parser (?!matrix\b)|only|"
    r"вместо|только|парсер\w*|previous|formerly|ранее)\b"
)
_TEST_QUERY = re.compile(
    r"(?i)^(?:сколько целевых тестов прошло|how many focused tests passed)\b"
)
_GRAPH_QUERY = re.compile(
    r"(?i)(?:сколько узлов и р[её]бер (?:получили )?при живой проверке парсера "
    r"(?:метаданных )?|how many nodes and edges (?:were measured )?during (?:the )?"
    r"live check of (?:the )?)([\w-]+)(?: metadata parser)?"
)
_TOPICS = (
    (r"файловой системы|filesystem", r"filesystem|файловой системы"),
    (r"границ\w*|boundar(?:y|ies)", r"boundar(?:y|ies)|границ\w*"),
    (r"карантин\w*|quarantine", r"quarantine|карантин\w*"),
    (r"валидатор\w*|validators?", r"validators?|валидатор\w*"),
    (r"процесс\w*|process(?:es)?", r"process(?:es)?|процесс\w*"),
    (
        r"лимит\w*|ограничени\w*|limits?|bounds?",
        r"bounds?|limits?|лимит\w*|ограничени\w*",
    ),
    (r"одноразов\w*|disposable", r"disposable|одноразов\w*"),
    (r"внутренн\w*|internal", r"internal|внутренн\w*"),
    (r"операторск\w*|operator", r"operator|операторск\w*"),
)


def check_request(part: str) -> bool:
    query = part.strip().removesuffix("?")
    return bool(
        _GRAPH_QUERY.fullmatch(query)
        or (_TEST_QUERY.match(query) and _ISSUE.search(query))
        or counter_request(part)
        or measurement_request(part)
    )


def inherit_metric(parts: list[str]) -> list[str]:
    """Resolve an omitted repeated metric only for explicit parallel questions."""
    if len(parts) == 2 and _TEST_QUERY.match(parts[0]):
        if re.match(r"(?i)^сколько при\b", parts[1]):
            return [
                parts[0],
                re.sub(r"(?i)^сколько", "сколько целевых тестов прошло", parts[1]),
            ]
    return parts


def check_span(part: str, content: str) -> tuple[int, int] | None:
    """Only a unique measurement in the same completed work record qualifies."""
    if len(content) > 12288 or len(part) > 512:
        return None
    direct = measurement_span(part, content) or counter_span(part, content)
    if direct:
        return direct
    return completed_check_span(part, content)


def completed_check_span(part: str, content: str) -> tuple[int, int] | None:
    """Bind the subject in Done to an unambiguous reading in Checks."""
    if len(content) > 12288 or len(part) > 512:
        return None
    query = part.strip().removesuffix("?")
    graph = _GRAPH_QUERY.fullmatch(query)
    if not graph and not _TEST_QUERY.match(query):
        return None
    source = _APPENDIX.split(content, maxsplit=1)[0]
    done, checks = list(_DONE.finditer(source)), list(_CHECKS.finditer(source))
    if len(done) != 1 or len(checks) != 1 or done[0].end() >= checks[0].start():
        return None
    scope, values = done[0][1].strip(), checks[0][1].strip()
    if _UNSAFE.search(scope) or _UNSAFE.search(values) or _OTHER_SCOPE.search(values):
        return None
    if re.search(
        r"(?im)^[ \t#>*-]*(?:plans?|examples?|mock|планы?|примеры?|if|если)\b",
        source[: done[0].start()],
    ):
        return None
    if graph:
        name = re.escape(graph[1])
        if not re.search(
            rf"(?i)(?<![\w.-]){name}(?:/[\w-]+)? (?:metadata )?parser\b", scope
        ):
            return None
        if len(re.findall(r"(?i)\bparsers?\b(?! surface\b)", scope)) != 1:
            return None
        if re.search(r"(?i)\b(?:and|or|и|или)\s+" + name + r"\b", scope):
            return None
        pattern = _GRAPH
    else:
        ids = _ISSUE.findall(query.casefold())
        required, quoted = _anchors(query, _WORD.findall(query))
        if (
            len(ids) != 1
            or required != set(ids)
            or quoted
            or _ISSUE.findall(scope.casefold()) != ids
        ):
            return None
        tail = _TEST_QUERY.sub("", query)
        # A named component must be present in the same record as the work.
        # Never borrow it from a neighbouring check or a future plan.
        titles = re.findall(r"(?im)^title:[ \t]*(.+)$", source[: done[0].start()])
        if len(titles) == 1 and not _UNSAFE.search(titles[0]) and not (
            set(_ISSUE.findall(titles[0].casefold())) - set(ids)
        ):
            names = set(re.findall(r"(?i)\b[a-z]+(?:-[a-z]+)+\b", titles[0]))
            for name in names:
                tail = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", "", tail, flags=re.I)
        remainder = _ISSUE.sub("", tail)
        for term, _ in _TOPICS:
            remainder = re.sub(rf"(?i)\b(?:{term})\b", "", remainder)
        if re.sub(
            r"(?i)\b(?:при|в|для|на|и|закрытии|введении|распространении|for|in|and|on|the)\b",
            "",
            remainder,
        ).strip():
            return None
        topics = [
            target
            for term, target in _TOPICS
            if re.search(rf"(?i)\b(?:{term})\b", tail)
        ]
        if not topics or not all(
            re.search(rf"(?i)\b(?:{term})\b", scope) for term in topics
        ):
            return None
        pattern = _PASSED
    # Never carry a count over to a neighbouring check or another work item.
    matches = [
        m
        for m in re.finditer(r"[^;]+", checks[0][1])
        if pattern.fullmatch(m[0].strip())
    ]
    if len(matches) != 1 or _ISSUE.search(values):
        return None
    match = matches[0]
    if graph:
        counts = _GRAPH.fullmatch(match[0].strip())
        if counts[1] and int(counts[1]) > int(counts[2]):
            return None
    start = checks[0].start(1) + match.start() + len(match[0]) - len(match[0].lstrip())
    return start, start + len(match[0].strip())
