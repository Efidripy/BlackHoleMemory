"""Narrow, source-local evidence for explicit operational measurements."""

from __future__ import annotations

import re

from .retrieval_supporting import _APPENDIX

_NAME = r"[^\W\d_][\w-]{1,63}(?:[./][\w-]{1,32}){0,3}"
_SUBJECT = rf"(?P<name>{_NAME})(?:\s+(?P<version>v?\d{{1,5}}(?:\.\d{{1,5}}){{0,3}}))?"
_LIVE = r"(?:\s+(?:при живой проверке|during (?:the )?live check))?"
_GRAPH = r"(?:узлов(?: и р[её]бер)?|р[её]бер|nodes(?: and edges)?|edges)"
_QUESTIONS = (
    (
        "graph",
        rf"(?:сколько|how many) (?P<items>{_GRAPH}) (?:у|в|in|for|does) {_SUBJECT}(?: have)?{_LIVE}",
    ),
    (
        "queue",
        r"(?:сколько (?:записей|сообщений) прош(?:ло|ли) через очередь|"
        rf"how many (?:records|messages) (?:passed through|were drained from) (?:the )?queue) {_SUBJECT}",
    ),
    (
        "queue",
        rf"how many (?:records|messages) (?:passed through|were drained from) (?:the )?{_SUBJECT} (?:queue|outbox)",
    ),
    (
        "http",
        r"(?:како[йв] (?:код ответа HTTP|HTTP[- ]код(?: ответа)?) (?:у|для)|"
        rf"what (?:was |is )?(?:the )?HTTP (?:status(?: code)?|response code) (?:for|of)) {_SUBJECT}",
    ),
    (
        "restart",
        r"(?:сколько перезапусков (?:было )?(?:у )?контейнера|"
        rf"how many restarts (?:for|of|did) (?:the )?container) {_SUBJECT}(?: have)?",
    ),
    ("restart", rf"how many times did (?:the )?{_SUBJECT} container restart"),
)
_REQUESTS = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in _QUESTIONS)

_INTEGER = r"(?:0|[1-9][0-9]{0,11})"
_ASSIGN = r"(?:\s*[:=—]\s*|\s+)"
_NODE = r"(?:nodes?|узел|узла|узлов)"
_EDGE = r"(?:edges?|р[её]бер|р[её]бра|ребро)"
_COUNTS = {
    name: re.compile(rf"(?:{_INTEGER}\s+{label}|{label}{_ASSIGN}{_INTEGER})", re.I)
    for name, label in (("node", _NODE), ("edge", _EDGE))
}
_HTTP = re.compile(
    rf"(?:HTTP(?: (?:status(?: code)?|response code|код ответа))?|код ответа HTTP)"
    rf"{_ASSIGN}[1-5][0-9]{{2}}",
    re.I,
)
_DRAIN = re.compile(
    rf"(?:outbox|queue|очередь)\s+(?:drain(?:ed)?|processed|обработано|прошло)"
    rf"{_ASSIGN}({_INTEGER})(?:/({_INTEGER})| (?:records?|messages?|записей|сообщений))",
    re.I,
)
_RESTART = re.compile(
    rf"(?:container|контейнер){_ASSIGN}(?:healthy with )?"
    rf"(?:(?:restart[ _]?count|restarts|перезапусков|число перезапусков){_ASSIGN}{_INTEGER}"
    rf"|{_INTEGER} (?:restarts?|перезапусков))",
    re.I,
)
_LABEL = re.compile(
    r"^(?:checks|results?|done|проверки|результат|сделано)\s*:\s*", re.I
)
_STOP = re.compile(
    r"(?im)^[ \t#>*-]*(?:plans?|planned|proposals?|to-?do|next(?: steps?)?|risks?|targets?|"
    r"examples?|expected|mock|simulated|hypothetical|unverified|previous|formerly|"
    r"план\w*|цел[ьи]|задачи|далее|риски|примеры?|ожида\w*|ранее|"
    r"не подтвержден\w*|если|при|if|unless|when|before|after|после|до)\b"
)
_FOLLOWING = re.compile(r"\r?\n([^\r\n]{1,320})(?=\r?\n|$)")


def _measured(kind: str, items: str, text: str) -> bool:
    if kind == "http":
        return bool(_HTTP.fullmatch(text))
    if kind == "restart":
        return bool(_RESTART.fullmatch(text))
    if kind == "queue":
        count = _DRAIN.fullmatch(text)
        return bool(count and (not count[2] or int(count[1]) <= int(count[2])))
    required = set()
    if re.search(_NODE, items, re.I):
        required.add("node")
    if re.search(_EDGE, items, re.I):
        required.add("edge")
    seen = set()
    for field in re.split(r",\s*|\s+(?:and|и)\s+", text, flags=re.I):
        for name, pattern in _COUNTS.items():
            if pattern.fullmatch(field) and name not in seen:
                seen.add(name)
                break
        else:
            return False
    return required <= seen


def measurement_request(part: str) -> tuple[str, re.Match] | None:
    if not part or len(part) > 512:
        return None
    query = " ".join(part.strip().removesuffix("?").split())
    for kind, pattern in _REQUESTS:
        request = pattern.fullmatch(query)
        if request:
            return kind, request
    return None


def measurement_span(part: str, content: str) -> tuple[int, int] | None:
    """Return original offsets only for a named subject and a complete reading."""
    if not content or len(content) > 12288 or not (parsed := measurement_request(part)):
        return None
    kind, request = parsed

    subject = re.escape(request["name"])
    if request["version"]:
        subject += r"\s+v?" + re.escape(request["version"].lower().removeprefix("v"))
    prefix = re.compile(rf"{subject}(?![\w./-])", re.I)
    items = request.groupdict().get("items", "")
    source = _STOP.split(_APPENDIX.split(content, maxsplit=1)[0], maxsplit=1)[0]
    answer = None
    for line in re.finditer(r"[^\r\n]+", source):
        text = line[0].strip()
        if len(text) > 320:
            continue
        body = _LABEL.sub("", text)
        match = prefix.match(body)
        if not match:
            continue
        tail = body[match.end() :].lstrip(" \t:—")
        end = line.start() + len(line[0].rstrip())
        # A heading may only scope the immediately following labelled result.
        if tail.removesuffix(":").casefold() in {
            "",
            "...",
            "…",
            "live check",
            "живая проверка",
        }:
            following = _FOLLOWING.match(source, line.end())
            if not following or not _LABEL.match(following[1].lstrip()):
                continue
            tail = following[1].strip()
            end = following.start(1) + len(following[1].rstrip())
        if _measured(kind, items, _LABEL.sub("", tail).removesuffix(".")):
            if answer is not None:
                return None
            answer = (line.start() + len(line[0]) - len(line[0].lstrip()), end)
    return answer
