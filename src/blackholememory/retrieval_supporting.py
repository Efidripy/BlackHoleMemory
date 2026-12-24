"""Conservative second look at low coverage inside the visible result page."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping

from .retrieval_evidence import readable_query, strip_questions
from .retrieval_language import (
    _concepts,
    _words,
    compare_language,
    has_answer_focus,
    is_language_term,
)

_WORD = re.compile(r"[^\W_]+(?:[._/-][^\W_]+)*")
_NAME = re.compile(
    r"(?<![\w./-])(?:[A-ZА-ЯЁ][a-zа-яёA-ZА-ЯЁ]{2,}|[a-z][a-z0-9]+[A-Z][A-Za-z0-9]*)(?![\w./-])"
)
_QUOTED = re.compile(r'["«“\x60]([^"»”\x60\r\n]{2,100})["»”\x60]')
_APPENDIX = re.compile(
    r"(?im)^[ \t]*(?:[-*]\s+|#{1,6}\s+)?(?:\*\*)?"
    r"(?:вопросы(?:\s+для\s+поиска)?|questions|синонимы|synonyms|aliases|псевдонимы|"
    r"keywords|ключевые слова|search terms|tags|теги)\s*(?::|\*\*|$)"
)
_HEADER = re.compile(
    r"^\s*(?:#{1,6}\s|[>|]|(?:title|заголовок|status|статус|checkpoint|"
    r"контрольная точка|metadata|метаданные)\s*:)",
    re.I,
)
_CASE = re.compile(
    r"(?<=[а-я]{5})(?:ами|ями|ому|ему|ого|его|ах|ях|ов|ев|ей|ом|ем|ой|ая|ия|ию|ие|а|у|е|ы|и|я)$"
)
_STOP = frozenset(
    """что как почему зачем когда какой какая какое какие какому каким каком какую кто кому
    сколько чему каков какова каковы чем чём какого каких
    где куда чей про для был была было были будут такое теперь потом тогда ранее уже нужно
    надо можно меня это этот этим этой того которых которую который ли еще после прежде
    который это при этом также именно когда пожалуйста расскажи объясни
    what which how why when where who whom whose are was were will should would that
    about from with after before into once have does could they them their there here
    this these those need please explain tell summarize did had has not never the and
    answer question source document record system service project record decision plan
    ответ вопрос источник запись система сервис проект решение пункт документ
    lang api mcp bhm blackholememory http json sql cli sdk url adr""".split()
)
_FLAGS = ("no_direct_answer", "possible_conflict", "open_temporal_conflict")
_VERSION = re.compile(r"^v(?=\d+\.\d+)", re.I)
_ADR_QUESTION = re.compile(r"\b(?:како(?:м|й|го)|which|what)\s+ADR\b", re.I)
_ADR_ID = re.compile(r"(?<![\w.-])ADR[- ]\d{2,}(?![\w.-])", re.I)


def _literal(word: str) -> str:
    return (
        _VERSION.sub("", word.casefold(), count=1)
        if word[:1].lower() == "v"
        else word.casefold()
    )


def _term(word: str) -> str:
    normalized = _literal(word).replace("ё", "е")
    if re.fullmatch(r"план(?:ы|а|у|е|ом|ов|ам|ами|ах)?", normalized):
        return "план"
    if re.fullmatch(r"прежн(?:ие|их|ими|его|ему|им|ий|яя|ей)", normalized):
        return "прежний"
    if len(normalized) > 6 and re.fullmatch(r"[а-я]+", normalized):
        return _CASE.sub("", normalized)
    if len(normalized) >= 6 and normalized.isascii() and normalized.isalpha():
        if normalized.endswith("s") and not normalized.endswith(("ss", "us", "is")):
            return normalized[:-1]
    return normalized


def _terms(words: list[str]) -> set[str]:
    return {
        _term(word) for word in words if len(word) >= 3 and word.casefold() not in _STOP
    }


def _anchors(query: str, words: list[str]) -> tuple[set[str], list[tuple[str, ...]]]:
    required = {
        _literal(word)
        for word in words
        if any(c.isdigit() for c in word) or any(c in "_./" for c in word)
    }
    for match in _NAME.finditer(query):
        name = match[0]
        if name.casefold() in _STOP or is_language_term(name):
            continue
        required.add(_literal(name))
    quoted = [
        tuple(map(_literal, _WORD.findall(value))) for value in _QUOTED.findall(query)
    ]
    return required, [phrase for phrase in quoted if phrase]


def _passages(body: str) -> list[str]:
    if len(body) > 16000:
        body = re.sub(r"\S+$", "", body[:16000])
    body = _APPENDIX.split(body, maxsplit=1)[0]
    segments = re.findall(r"[^?!\n]+(?:[?!\n]|$)", body)
    passages = []
    for segment in segments:
        if segment.endswith("?") or _HEADER.match(segment) or len(segment) > 1600:
            continue
        for line in re.split(r"(?<=\.)\s+(?=[^\W\d_])", segment):
            if line.strip() and not line.rstrip().endswith(":"):
                passages.append(line)
    return passages


def _windows(body: str, *, joint_leader: bool):
    passages = _passages(body)
    for pos, part in enumerate(passages):
        yield part, " ".join(passages[pos : pos + 2])
    # A short policy may establish the subject on the first line and give
    # the exception later. Require both channels to lead before using this
    # wider window, never extending into a second section or a question.
    if joint_leader:
        section = _APPENDIX.split(body[:1600], maxsplit=1)[0].split("\n\n", 1)[0]
        if (
            0 < len(section) <= 900
            and "?" not in section
            and not any(_HEADER.match(line) for line in section.splitlines())
        ):
            yield section, section


def _value(row: Mapping, key: str):
    meta = row.get("metadata")
    return (
        row.get(key)
        if row.get(key) is not None
        else (meta.get(key) if isinstance(meta, Mapping) else None)
    )


def _flag(row: Mapping, key: str) -> bool:
    meta = row.get("metadata")
    return bool(row.get(key) or (isinstance(meta, Mapping) and meta.get(key)))


def _number(row: Mapping, key: str) -> float | None:
    raw = _value(row, key)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _valid_grade(row: Mapping) -> bool:
    if _value(row, "llm_rerank_score") is None:
        return True
    grade = _number(row, "llm_rerank_score")
    return grade is not None and 5 <= grade <= 10


def _translated_match(query: str, body: str) -> bool:
    """A literal translation must supply several concepts and an assertion."""
    query_terms = _concepts(_words(query))
    if not 4 <= len(query_terms) <= 32:
        return False
    for part in _passages(body):
        if len(part) > 1024 or not has_answer_focus(query, part):
            continue
        match = compare_language(query, part)
        if (
            match.safe
            and match.matched >= 4
            and match.expanded >= 3
            and match.coverage >= 0.4
            and len(_concepts(_words(part)).keys() - query_terms.keys()) >= 2
        ):
            return True
    return False


def _dated_assertion(query: str, memories: list[dict], body: str, index: int) -> bool:
    from .retrieval_time import dated_subject

    titles = [
        str(_value(row, "raw_title") or row.get("title") or "") for row in memories
    ]
    titles[0], titles[index] = titles[index], titles[0]
    subject = dated_subject(query, titles)
    if not subject:
        return False
    names, quoted = _anchors(subject, _WORD.findall(subject))
    if not names or quoted or _ADR_QUESTION.search(query):
        return False
    for part in _passages(body):
        if not re.match(
            r"(?i)^\s*(?:done|decision|decisions|решение|итог|сделано):", part
        ):
            continue
        tokens = _words(part)
        if not names.issubset(tokens) or not has_answer_focus(subject, part):
            continue
        match = compare_language(subject, part)
        if (
            match.safe
            and match.matched >= 3
            and match.expanded >= 2
            and match.coverage >= 0.3
            and len(_concepts(tokens).keys() - _concepts(_words(subject)).keys()) >= 2
        ):
            return True
    return False


def supporting_answer(query: str, memories: list[dict], base: dict) -> dict:
    """Promote to weak only with one independently supported, visible record."""
    if (
        base.get("status") != "none"
        or base.get("reason") != "low_query_coverage"
        or not memories
        or not query
        or len(query) > 512
        or not readable_query(query)
    ):
        return base
    signals = base.get("signals") or {}
    if (
        any(signals.get(flag) for flag in _FLAGS)
        or (
            "time_intent" in signals
            and signals["time_intent"] != "current"
            and not signals.get("time_evidence")
        )
        or any(_flag(row, flag) for row in memories[:3] for flag in _FLAGS[1:])
        or not _valid_grade(memories[0])
    ):
        return base
    words = _WORD.findall(query)
    terms = _terms(words)
    required, quoted = _anchors(query, words)
    if len(terms) < 4:
        return base

    for index, row in enumerate(memories[:3]):
        semantic = _number(row, "semantic_rank")
        lexical = _number(row, "lexical_rank")
        score = max(
            (
                _number(row, key) or 0
                for key in ("raw_qdrant_score", "semantic_score", "score")
            ),
            default=0,
        )
        if (
            _flag(row, "no_direct_answer")
            or not _valid_grade(row)
            or semantic not in (1, 2, 3)
            or lexical not in (1, 2, 3, 4, 5)
            or min(semantic, lexical) > 2
            or not 0.45 <= score <= 1
        ):
            continue
        # A queried calendar month may be written as an ISO date in a dated
        # report. Never substitute the time of editing for the report date.
        anchors = required
        if signals.get("time_intent") == "past":
            from .retrieval_time import report_months

            title = str(_value(row, "raw_title") or row.get("title") or "")
            anchors = required - report_months(title)
        body = strip_questions(
            str(row.get("content") or row.get("memory") or "")[:16001]
        )
        if (
            lexical <= 3
            and score >= 0.55
            and not signals.get("time_intent")
            and any(c.isdigit() for c in query)
            and _dated_assertion(query, memories, body, index)
        ):
            return {
                **base,
                "status": "weak",
                "reason": "supporting_dated_assertion",
                "signals": {**signals, "supporting_candidate_rank": index + 1},
            }
        if (
            index == 0
            and semantic == lexical == 1
            and score >= 0.55
            and not required
            and not quoted
            and not _ADR_QUESTION.search(query)
            and _translated_match(query, body)
        ):
            return {
                **base,
                "status": "weak",
                "reason": "supporting_passage_match",
                "signals": {**signals, "supporting_candidate_rank": 1},
            }
        for part, window in _windows(
            body, joint_leader=semantic == lexical == 1 and score >= 0.6
        ):
            part_terms = _terms(_WORD.findall(part))
            if len(part_terms & terms) < 2 or not part_terms - terms:
                continue
            # Two adjacent assertions may give a rule and its consequence.
            # An unrelated body section or a second hit cannot supply missing anchors.
            tokens = _WORD.findall(window)
            literal = list(map(_literal, tokens))
            if not anchors.issubset(literal):
                continue
            if any(
                not any(
                    tuple(literal[i : i + len(phrase)]) == phrase
                    for i in range(len(literal) - len(phrase) + 1)
                )
                for phrase in quoted
            ):
                continue
            if not has_answer_focus(query, window):
                continue
            if _ADR_QUESTION.search(query) and not _ADR_ID.search(window):
                continue
            passage_terms = _terms(tokens)
            matched = terms & passage_terms
            name_terms = {_term(name) for name in required}
            if (
                len(matched) >= 4
                and len(matched - name_terms) >= 2
                and len(passage_terms - terms) >= 3
                and len(matched) / len(terms) >= (0.25 if required or quoted else 0.45)
            ):
                return {
                    **base,
                    "status": "weak",
                    "reason": "supporting_passage_match",
                    "signals": {**signals, "supporting_candidate_rank": index + 1},
                }
    return base
