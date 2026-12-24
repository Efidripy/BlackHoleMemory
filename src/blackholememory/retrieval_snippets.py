"""Build compact excerpts, preferring verified ranges in the original text."""

from __future__ import annotations

import re
from collections.abc import Mapping

from .retrieval_evidence import TOKEN_RE as _TOKEN_RE, strip_questions as _strip_questions

_MAX_TOKEN_OCCURRENCES = 40


def _best_window_start(lowered: str, tokens: list[str], limit: int) -> int:
    """Start of the window that covers the most distinct query tokens."""

    best_start, best_hits = 0, 0
    for token in tokens:
        position = lowered.find(token)
        for _ in range(_MAX_TOKEN_OCCURRENCES):
            if position < 0:
                break
            start = max(0, position - limit // 4)
            window = lowered[start : start + limit]
            hits = sum(1 for other in tokens if other in window)
            if hits > best_hits:
                best_start, best_hits = start, hits
            position = lowered.find(token, position + len(token))
    return best_start


def _snippet(content: str, query: str, limit: int) -> tuple[str, bool]:
    text = str(content or "").strip()
    source = re.split(r"(?im)^[ \t]*(?:синонимы|synonyms):", _strip_questions(text), maxsplit=1)[0].rstrip() or text
    if len(source) <= limit:
        return source, False
    # Short words ("как", "что") match everywhere and would pin the window to noise.
    query_tokens = sorted({token.casefold() for token in _TOKEN_RE.findall(query or "") if len(token) >= 4})
    lowered = source.casefold()
    start = _best_window_start(lowered, query_tokens, limit)
    budget = max(limit - 1, 1)
    excerpt = source[start : start + budget]
    excerpt = excerpt.split(" ", 1)[-1] if start else excerpt
    if len(excerpt) >= budget:
        excerpt = excerpt[:budget].rsplit(" ", 1)[0]
    return excerpt.rstrip() + "…", True


def evidence_snippet(content: str, query: str, limit: int, refs: list, position: int) -> tuple[str, bool]:
    """Offsets refer to the unmodified full record, not the compact snippet."""
    ranges = []
    for ref in refs[:6]:
        if not isinstance(ref, Mapping) or ref.get("position") != position:
            continue
        start, end = ref.get("start"), ref.get("end")
        if type(start) is not int or type(end) is not int or not isinstance(content, str):
            continue
        if 0 <= start < end <= len(content) and end - start <= limit:
            ranges.append((start, end))
    if not ranges:
        return _snippet(content, query, limit)
    start, end = ranges[0]
    for left, right in ranges[1:]:
        if max(end, right) - min(start, left) <= limit:
            start, end = min(start, left), max(end, right)
    return content[start:end], start > 0 or end < len(content)
