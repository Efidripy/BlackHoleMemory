"""Query evidence shared by confidence assessment and compact snippets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from .retrieval_references import revisions

_MIN_POOL_FOR_INFORMATIVE = 5
_COMMON_TOKEN_SHARE = 0.5
TOKEN_RE = re.compile(r"[^\W_]+(?:\.[0-9]+)*")
_STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "the",
    "to",
    "what",
    "when",
    "where",
    "with",
    "как",
    "в",
    "во",
    "и",
    "из",
    "на",
    "не",
    "по",
    "с",
    "со",
    "что",
    "это",
    "для",
    "или",
    "к",
    "у",
    "о",
    "об",
    "при",
}


def _tokens(value: Any) -> set[str]:
    return {
        token.casefold()
        for token in TOKEN_RE.findall(str(value or ""))
        if (len(token) >= 2 or token.isdecimal())
        and token.casefold() not in _STOP_WORDS
    }


def _informative_tokens(
    query_tokens: set[str], item_tokens: list[set[str]]
) -> set[str]:
    """Drop query words that most candidates contain: they carry no signal about the answer."""

    if len(item_tokens) < _MIN_POOL_FOR_INFORMATIVE:
        return query_tokens
    kept = {
        token
        for token in query_tokens
        if sum(token in tokens for tokens in item_tokens) / len(item_tokens)
        <= _COMMON_TOKEN_SHARE
    }
    return kept or query_tokens


_QUESTIONS_MARKER_RE = re.compile(r"(?im)^[ \t]*(?:Вопросы|Questions):")


def strip_questions(text: str) -> str:
    # Some earlier imports put generated prompts on the first line. Only
    # discard that line if a separate factual body follows it.
    first, separator, body = text.partition("\n")
    if separator and _QUESTIONS_MARKER_RE.match(first) and "?" in first and body.strip():
        text = body.lstrip()
    matches = list(_QUESTIONS_MARKER_RE.finditer(text))
    if not matches:
        return text
    stripped = text[: matches[-1].start()].rstrip()
    return stripped


@dataclass(frozen=True)
class TextEvidence:
    top_overlap: float
    pool_overlap: float
    identifiers_match: bool
    exact_anchor: bool
    missing_revision: bool
    conflicted: bool


def _record_tokens(item: Mapping[str, Any]) -> set[str]:
    title = item.get("title") or (item.get("metadata") or {}).get("raw_title")
    body = str(item.get("content") or item.get("memory") or "")
    return _tokens(title) | _tokens(strip_questions(body))


def prioritize_revision(query: str, hits: list[dict]) -> list[dict]:
    """Select an exact current revision before pagination, including without a model grade."""
    terms = _tokens(query)
    if len(hits) < 2 or len(revisions(query, query=True)) != 1:
        return hits
    for index, hit in enumerate(hits):
        if terms <= _record_tokens(hit):
            if index == 0:
                return hits
            return [hit, *hits[:index], *hits[index + 1:]]
    return hits


def _missing_revision(requested: set[str], candidates: list[set[str]], memories: list[dict]) -> bool:
    missing = requested - set().union(*candidates)
    if not missing:
        return False
    # Accept only an unambiguous Git abbreviation of a full commit in
    # factual text. Never extend a different abbreviation or a digest.
    full = {
        match[1].lower()
        for row in memories[:7]
        for match in re.finditer(
            r"\b(?:commit|revision|коммит\w*|ревизи\w*|(?:re)?built from|git head)"
            r"[ \t:=]+([a-f0-9]{40})(?![\w-])",
            strip_questions(str(row.get("content") or row.get("memory") or "")[:16384]),
            re.I,
        )
    }
    page = {word for row in candidates for word in row if re.fullmatch("[a-f0-9]{40}", word)}
    for key in missing:
        matches = {word for word in page if word.startswith(key)}
        if not 7 <= len(key) <= 12 or len(matches) != 1 or not matches <= full:
            return True
    return False


def assess_text(query: str, memories: list[dict]) -> TextEvidence:
    terms = _tokens(query)
    candidates = [_record_tokens(item) for item in memories]
    identifiers = {term for term in terms if any(ch.isdigit() for ch in term)}
    informative = _informative_tokens(terms, candidates) | identifiers
    first = candidates[0]
    pool = set().union(*candidates[:3])
    metadata = memories[0].get("metadata")
    conflicted = isinstance(metadata, Mapping) and bool(
        metadata.get("open_temporal_conflict")
    )
    # A grade alone cannot establish identity. Require a distinctive mixed ID
    # plus every original term in the same record, including numeric qualifiers.
    anchor = any(
        len(term) >= 6 and any(ch.isalpha() for ch in term) for term in identifiers
    )
    # Do not let a high model grade substitute one revision for another.
    # An explicit comparison may legitimately need two different records.
    requested = set(revisions(query, query=True))
    return TextEvidence(
        len(informative & first) / len(informative) if informative else 0.0,
        len(informative & pool) / len(informative) if informative else 0.0,
        identifiers <= first,
        anchor and terms <= first,
        bool(requested) and _missing_revision(requested, candidates, memories),
        conflicted,
    )


def exact_consensus(
    evidence: TextEvidence,
    lexical_rank: float | None,
    semantic_rank: float | None,
    grade: float | None,
    minimum_grade: float,
) -> bool:
    return (
        evidence.exact_anchor
        and lexical_rank == semantic_rank == 1
        and grade is not None
        and 0 < minimum_grade <= grade <= 10
        and grade >= 9
    )


def readable_query(query: str) -> bool:
    chars = [ch for ch in query if not ch.isspace()]
    malformed = sum(ch == "\ufffd" or "\u2500" <= ch <= "\u257f" for ch in chars)
    return any(ch.isalnum() for ch in chars) and malformed * 3 <= len(chars)
