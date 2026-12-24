"""Local safeguards for statements already matched by the lexical evidence layer."""

from __future__ import annotations

import re

from .retrieval_language import _NEGATIVE, _concepts, _words
from .retrieval_supporting import _WORD, _anchors, _literal

# Keep decimal commas intact. A dependent condition is handled before splitting.
_BREAK = re.compile(r";|,\s+|\s+(?:and|but|while|whereas|и|а|но|тогда как)\s+", re.I)
_CONDITION = re.compile(
    r"\b(if|если|при|after|после|before|до|without|без|unless|только при)\s+([^,;?]+)",
    re.I,
)
_RELATION = {
    "если": "if",
    "при": "if",
    "только при": "if",
    "после": "after",
    "до": "before",
    "без": "without",
}
_PLAN = re.compile(
    r"\b(?:plans?\s+to|plan(?=\s*:)|план(?=\s*:)|planned|planning|propos(?:e[ds]?|al)|todo|will|would|"
    r"план(?:ируем\w*|ируется|ировалось|ируют|ировал\w*)|предлага\w+|будет|намечен\w*)\b",
    re.I,
)
_OLD = re.compile(r"\b(?:previously|formerly|used to|раньше|ранее|прежн\w*)\b", re.I)
_CURRENT = re.compile(r"\b(?:now|currently|current|сейчас|теперь|текущ\w*)\b", re.I)
_ALTERNATIVE = re.compile(r"\b(?:or|или|либо)\b", re.I)
_TEST_COUNT = re.compile(
    r"\b(?:how many|сколько)\s+(?:\w+\s+){0,2}(?:tests?|тест\w*|проверок)\b", re.I
)
_PASS_QUERY = re.compile(r"\b(?:passed|прошл[оаи]|пройден\w*)\b", re.I)
_PASS_COUNT = re.compile(
    r"(?<![\w./-])\d+(?:/\d+)?\s+(?:(?:tests?|checks?|тест\w*|провер\w*)\s+)?"
    r"(?:passed|pass|прошл[оаи]|пройден\w*)\b|"
    r"\b(?:passed|прошл[оаи]|пройден\w*)\s*[:=]?\s*\d+(?:/\d+)?\b"
    r"(?=\s*(?:(?:tests?|checks?|тест\w*|провер\w*)\b|[.!;,](?!\d)|$))",
    re.I,
)
_DURATION = re.compile(r"\b(?:тайм-?аут\w*|timeouts?|how long|сколько времени)\b", re.I)
_TIMEOUT = re.compile(
    r"\b(?:тайм-?аут\w*|timeouts?|время ожидания|предел ожидания)\b", re.I
)
_SIZE = re.compile(r"\b(?:размер\w*|объ[её]м\w*|size|capacity|bytes?|байт\w*)\b", re.I)
_PORT = re.compile(r"\b(?:port|порт[ауе]?)\b", re.I)
_NUMBER = r"(?<![\w.+/-])\d+(?:[.,]\d+)?"
_TIME_VALUE = re.compile(
    _NUMBER + r"\s*(?:ms|msec|milliseconds?|s|secs?|seconds?|min(?:ute)?s?|h|hours?|"
    r"мс|миллисекунд\w*|с|сек(?:унд\w*)?|мин(?:ут\w*)?|ч|час\w*)\b",
    re.I,
)
_SIZE_VALUE = re.compile(
    _NUMBER + r"\s*(?:[kmgt]?i?b|[кмгт]?и?б|bytes?|байт\w*|lines?|строк[аи]?)\b", re.I
)
_PORT_VALUE = re.compile(
    r"\b(?:port|порт[ауе]?)\s*(?:is|равен|[:=—-])?\s*(\d{1,5})\b(?![.,]\d)", re.I
)
# These words can be capitalized solely because they open a question.
_INTRO = frozenset(
    "after before if unless now current currently size capacity default how long "
    "сколько каков какова каковы какой какая каком каких при если после до сейчас "
    "ранее размер объем объём текущий текущая текущее".split()
)


def _condition(text: str) -> tuple[str, set[str]]:
    match = _CONDITION.search(text)
    if not match:
        return "", set()
    marker = match[1].casefold()
    return _RELATION.get(marker, marker), set(_concepts(_words(match[2])))


def _measurement(part: str) -> re.Pattern | None:
    # A configuration or troubleshooting question does not ask for a magnitude.
    if re.search(r"(?i)^(?:where|why|how (?!long|many|much)|где|почему|как )\b", part):
        return None
    if _DURATION.search(part):
        return _TIME_VALUE
    if _PORT.search(part):
        return _PORT_VALUE
    if _SIZE.search(part):
        return _SIZE_VALUE
    return None


def assertion_matches(part: str, sentence: str) -> bool:
    """Veto cross-clause bindings. This does not independently establish relevance."""
    if not part.strip() or not sentence.strip() or sentence.rstrip().endswith("?"):
        return False
    names, quotes = _anchors(part, _WORD.findall(part))
    names -= _INTRO
    measurement = _measurement(part)
    relation, condition = _condition(part)
    source_relation, source_condition = _condition(sentence)
    if relation and (
        relation != source_relation or not condition.issubset(source_condition)
    ):
        return False
    if measurement and source_relation in {"if", "unless"} and not relation:
        return False

    # A leading condition scopes the following assertion, not a second subject.
    if relation and _CONDITION.match(sentence.strip()) and "," in sentence:
        prefix, sentence = sentence.split(",", 1)
        names -= set(map(_literal, _WORD.findall(prefix))) - set(
            map(_literal, _WORD.findall(part.split(",", 1)[-1]))
        )
    # Do not let another subject supply all the shared predicates or topics.
    topics = _concepts(_words(part)).keys() & _concepts(_words(sentence)).keys()
    topics -= names | condition
    negative = bool(_NEGATIVE.intersection(_words(part)))
    passed_count = _TEST_COUNT.search(part) and _PASS_QUERY.search(part)
    for clause in _BREAK.split(sentence):
        tokens = list(map(_literal, _WORD.findall(clause)))
        if not tokens or not names.issubset(tokens):
            continue
        if any(
            not any(tuple(tokens[i : i + len(q)]) == q for i in range(len(tokens)))
            for q in quotes
        ):
            continue
        words = _words(clause)
        if names and topics and not topics.intersection(_concepts(words)):
            continue
        if bool(_NEGATIVE.intersection(words)) != negative:
            continue
        if _PLAN.search(clause) and not _PLAN.search(part):
            continue
        if _OLD.search(clause) and _CURRENT.search(part):
            continue
        if passed_count and (
            len(_PASS_COUNT.findall(clause)) != 1 or _ALTERNATIVE.search(clause)
        ):
            continue
        if measurement:
            # A duration can describe uptime or a delay beside another service's
            # timeout. Require the requested metric in the same assertion.
            if _TIMEOUT.search(part) and not _TIMEOUT.search(clause):
                continue
            values = measurement.findall(clause)
            if len(values) != 1 or _ALTERNATIVE.search(clause):
                continue
            if measurement is _PORT_VALUE and not 1 <= int(values[0]) <= 65535:
                continue
            expected = measurement.findall(part)
            if expected and re.sub(r"\s", "", expected[0].lower()) != re.sub(
                r"\s", "", values[0].lower()
            ):
                continue
        return True
    return False
