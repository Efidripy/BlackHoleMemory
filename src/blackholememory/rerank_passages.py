"""Build bounded listwise prompts from contiguous passages of candidate records."""

from __future__ import annotations

import re

from .retrieval_evidence import _tokens, strip_questions
from .retrieval_recall import related_terms

_SCAN_LIMIT = 12_000
_SYNONYMS = re.compile(r"(?im)^[ \t]*(?:синонимы|synonyms):")


def _window(text: str, start: int, limit: int) -> str:
    end = start + limit
    if start and not text[start - 1].isspace():
        boundary = text.find(" ", start, start + limit // 4)
        if boundary >= 0:
            start = boundary + 1
    if end < len(text) and not text[end].isspace():
        boundary = text.rfind(" ", end - limit // 4, end)
        if boundary >= 0:
            end = boundary
    return text[start:end].strip()


def focused_passage(content: str, terms: set[str], limit: int) -> str:
    # Strip generated prompts before collapsing whitespace or selecting a window.
    body = _SYNONYMS.split(strip_questions(content[:_SCAN_LIMIT]), maxsplit=1)[0]
    text = " ".join(body.split())
    if len(text) <= limit:
        return text
    best = _window(text, 0, limit)
    if not terms:
        return best
    related = related_terms(terms)

    def relevance(window: str) -> int:
        found = _tokens(window)
        # Exact technical terms remain stronger than retrieval-only synonyms.
        return 2 * len(terms & found) + len(related & related_terms(found))

    best_score = relevance(best)
    # Compare exactly what the model can read. A term cut at a window edge
    # must not defeat a later window that includes the full identifier.
    for offset in range(limit // 2, len(text), limit // 2):
        if best_score == 2 * len(terms) + len(related):
            break
        start = min(offset, len(text) - limit)
        passage = _window(text, start, limit)
        score = relevance(passage)
        if score > best_score:
            best, best_score = passage, score
        if start + limit == len(text):
            break
    return best
