"""Bounded compound-query coverage over already authorized retrieval results."""

from __future__ import annotations

import re

from .retrieval_language import (
    _GENERIC,
    _PART,
    _concepts,
    _words,
    compare_language,
    has_answer_focus,
)
from .retrieval_evidence import strip_questions
from .retrieval_supporting import _WORD, _anchors, _terms, _literal, _passages

_WINDOW = 24
_MAX_PARTS = 6
_QUESTION = (
    r"(?:как(?:ой|ая|ое|ие|ую|их|им|ими|ом|ого|ому|ов[аоы]?)?|где|что|чем|чего|кто|когда|"
    r"почему|зачем|куда|откуда|сколько|"
    r"how|where|when|who|why|what|which|whose|can|does|did|is|are)\b"
)
_BOUNDARY = re.compile(
    rf"(?:\?\s+|;\s*|\n+)(?:(?:и|а|and)\s+)?|"
    r"(?:,\s*|\s+)(?:и|а)\s+(?=(?:насколько|[а-яё]{3,}(?:ли|ла|ло|ет|ют|ит|ат|ят)\s+ли)\b)|"
    rf"(?:,\s*(?:(?:и|а|and)\s+)?|\s+(?:и|а|and)\s+)"
    rf"(?=(?:(?:в|на|из|от|для|с|по|to|in|from|for)\s+)?{_QUESTION})",
    re.I,
)
_APPENDIX = re.compile(
    r"(?im)^[ \t]*(?:вопросы|questions|синонимы|synonyms|generated questions)\s*:"
)
_EXCLUDED = ("open_temporal_conflict", "possible_conflict", "no_direct_answer")
_CONDITION = re.compile(
    rf"^(?:if|when|after|in|если|когда|после)\b[^,;?]{{2,200}},\s*(?={_QUESTION})", re.I
)


def split_parts(query: str) -> list[str]:
    """Require explicit clause boundaries. Bare conjunctions may join names."""
    if not query or len(query) > 1024:
        return []
    parts = [
        part.strip(" \t\r\n.,?!;")
        for part in _BOUNDARY.split(query.strip().rstrip("?;"), maxsplit=_MAX_PARTS)
    ]
    # "If the service stops, how do I restart it?" has one question.
    # Keep introductory conditions attached rather than counting them as answers.
    if len(parts) >= 2 and _CONDITION.match(query.strip()):
        parts[:2] = [parts[0] + ", " + parts[1]]
    if len(parts) == 2 and parts[1].casefold() in {
        "что делать",
        "как это починить",
        "what to do",
    }:
        return []
    if not 2 <= len(parts) <= _MAX_PARTS:
        return []
    if any(len(part) > 512 or not _concepts(_words(part)) for part in parts):
        return []
    if len({part.casefold() for part in parts}) != len(parts):
        return []
    return parts


def _project(record: dict) -> str:
    return record.get("project") or (record.get("metadata") or {}).get("project") or ""


def _passage(record: dict) -> str:
    metadata = record.get("metadata") or {}
    if any(record.get(key) or metadata.get(key) for key in _EXCLUDED):
        return ""
    body = record.get("content") or record.get("memory") or ""
    source = strip_questions(str(body)[:12289])
    if len(source) > 12288:
        source = source[:12288]
        source = source[: max(0, source.rfind(" "), source.rfind("\n"))]
    return _APPENDIX.split(source, maxsplit=1)[0]


def _sentences(passage: str):
    for line in _passages(passage):
        for sentence in _PART.split(line):
            if sentence.strip() and len(sentence) <= 1024:
                yield sentence


_SIZE_QUERY = re.compile(
    r"\b(?:сколько строк|какого размера|число строк|количество строк|how many lines|what size)\b",
    re.I,
)
_SIZE_VALUE = re.compile(
    r"\b\d+\s+(?:lines?|строк[аи]?|bytes?|байт\w*|[kmgt]i?b)\b", re.I
)


def release_size(part: str, passage: str) -> bool:
    """A version in a release lead can scope an adjacent measured assertion."""
    if not _SIZE_QUERY.search(part) or any(c in part for c in '"«“`'):
        return False
    from .retrieval_time import _versions, _VERSION

    wanted = _versions(part.casefold())
    if len(wanted) != 1:
        return False
    subject = _VERSION.sub(" ", part)
    if any(c.isdigit() for c in subject):
        return False
    sentences = list(_sentences(passage[:1400]))[:4]
    if not sentences or _versions(sentences[0].casefold()) != wanted:
        return False
    terms = _concepts(_words(subject)).keys()
    topics = terms - _GENERIC - {"line", "main", "release"}
    for sentence in sentences:
        if set(_versions(sentence.casefold())) - set(wanted):
            break
        for clause in re.split(r",\s+", sentence):
            if not _SIZE_VALUE.search(clause):
                continue
            present = _concepts(_words(clause)).keys()
            overlap = topics & present
            if "line" in terms and "line" not in present:
                continue
            if not (len(overlap) >= 2 or (overlap and "line" in terms)):
                continue
            if compare_language(subject, clause).safe:
                return True
    return False


def _coverage(parts: list[str], records: list[dict]) -> list[set[int]]:
    """One source must support a clause, including what distinguishes it."""
    terms = [set(_concepts(_words(part))) for part in parts]
    differences = [[row - other for other in terms if row - other] for row in terms]
    support = []
    for record in records[:_WINDOW]:
        covered = set()
        support.append(covered)
        if _project(record) != _project(records[0]):
            continue
        grade = (record.get("metadata") or {}).get("llm_rerank_score")
        if grade is None:
            grade = record.get("llm_rerank_score")
        if grade is not None and (
            type(grade) not in (int, float) or not 5 <= grade <= 10
        ):
            continue
        passage = _passage(record)
        if not passage:
            continue
        for i, part in enumerate(parts):
            if release_size(part, passage):
                covered.add(i)
        for sentence in _sentences(passage):
            present = _concepts(_words(sentence)).keys()
            for index, part in enumerate(parts):
                if index in covered or not (terms[index] & present):
                    continue
                if not all(delta & present for delta in differences[index]):
                    continue
                if not has_answer_focus(part, sentence):
                    continue
                match = compare_language(part, sentence)
                # Long natural questions include introductory words. Permit a
                # lower fraction only with multiple distinct concepts, a
                # translation/inflection and a new fact in the same sentence.
                aligned = (
                    match.safe
                    and match.matched >= 4
                    and match.expanded >= 2
                    and match.coverage >= 0.4
                    and len((terms[index] & present) - _GENERIC) >= 3
                    and bool(present - terms[index])
                )
                if (
                    match.supported
                    or aligned
                    or (match.safe and match.total == 1 and terms[index] - _GENERIC)
                ):
                    covered.add(index)
            if len(covered) == len(parts):
                break
    return support


def _anchor_positions(parts, records, positions):
    """Distinguish a located passage from a fully supported answer.

    Long questions with technical nouns often have little surface overlap
    with a terse statement. Locate names and identifiers in the body without
    allowing a heading, the generated appendix or another project to supply them.
    """
    concepts = [set(_concepts(_words(part))) - _GENERIC for part in parts]
    anchors = []
    for part in parts:
        words = _WORD.findall(part)
        required, quoted = _anchors(part, words)
        required -= {"если", "после", "при", "when", "after", "the"}
        anchors.append((required, quoted, _terms(words)))
    located = list(positions)
    for index, row in enumerate(records[:_WINDOW], 1):
        if all(located):
            break
        if _project(row) != _project(records[0]):
            continue
        for line in _passages(_passage(row)):
            if len(line) < 20:
                continue
            if re.match(
                r"(?i)^\s*(?:title|заголовок|next|checks|status|tags)\s*:", line
            ):
                continue
            words = _WORD.findall(line)
            tokens = list(map(_literal, words))
            found = _terms(words)
            translated = _concepts(_words(line)).keys()
            for i, (required, quoted, terms) in enumerate(anchors):
                if located[i] or len(terms) < 3 or not required.issubset(tokens):
                    continue
                if any(
                    not any(
                        tuple(tokens[j : j + len(q)]) == q for j in range(len(tokens))
                    )
                    for q in quoted
                ):
                    continue
                common = terms & found
                # Unique mixed identifiers can locate a passage even across
                # languages. They are never proof that every clause was answered.
                mixed = any(
                    any(c.isdigit() for c in w) and any(c.isalpha() for c in w)
                    for w in required
                )
                distinct = all(
                    common - other for j, (_, _, other) in enumerate(anchors) if j != i
                )
                if distinct and (
                    mixed or len(common) >= 3 or (required and len(common) >= 2)
                ):
                    located[i] = index
                    continue
                # Cross-language support can locate a useful passage even
                # when the requested parameter or value is missing. Do not
                # promote it into the array of confirmed positions.
                shared = translated & concepts[i]
                if (
                    len(shared) >= 3
                    and all(
                        shared - other for j, other in enumerate(concepts) if i != j
                    )
                    and compare_language(parts[i], line).safe
                ):
                    located[i] = index
    return located


def rank_parts(query: str, records: list[dict]) -> list[dict]:
    """Greedily fill two slots by marginal coverage, preserving other projects."""
    parts = split_parts(query)
    if not parts or len(records) < 3:
        return records
    support = _coverage(parts, records)
    slots = [
        i
        for i in range(1, len(support))
        if _project(records[i]) == _project(records[0])
    ]
    order = slots.copy()
    covered = support[0].copy()
    for pos, slot in enumerate(slots):
        if slot >= 3 or len(covered) == len(parts):
            break
        best = max(order[pos:], key=lambda i: len(support[i] - covered))
        if not support[best] - covered:
            break
        order.remove(best)
        order.insert(pos, best)
        covered.update(support[best])
    ranked = records.copy()
    for slot, index in zip(slots, order):
        ranked[slot] = records[index]
    return ranked


def assess_parts(query: str, memories: list[dict], base: dict) -> dict:
    """Expose only source positions on this page. Never increase confidence."""
    parts = split_parts(query)
    if not parts:
        return base
    support = _coverage(parts, memories)
    positions = [
        next((i for i, row in enumerate(support, 1) if part in row), None)
        for part in range(len(parts))
    ]
    covered = sum(position is not None for position in positions)
    complete = covered == len(parts)
    detail = {
        "total": len(parts),
        "covered": covered,
        "status": "complete" if complete else "partial" if covered else "unsupported",
        "positions": positions,
    }
    if not complete:
        located = _anchor_positions(parts, memories, positions)
        if located != positions:
            detail["candidate_positions"] = located
            detail["located"] = sum(pos is not None for pos in located)
            if not covered:
                detail["status"] = "context_only"
    result = {**base, "signals": {**(base.get("signals") or {}), "parts": detail}}
    if not complete and base.get("status") == "confident":
        result.update(status="weak", reason="incomplete_parts")
    return result
