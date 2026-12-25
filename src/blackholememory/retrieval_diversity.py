"""Bounded, deterministic diversity helpers for retrieval ranking."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass


_TOKEN_RE = re.compile(r"[\w-]+", re.UNICODE)
_MAX_TEXT_CHARS = 4000


@dataclass(frozen=True)
class MmrSelection:
    """One selected candidate and the score components used to choose it."""

    index: int
    mmr_score: float
    redundancy: float


def token_jaccard_similarity(left: str, right: str) -> float:
    """Return bounded token overlap used as a safe no-embedding similarity proxy."""

    left_tokens = _tokenize_text(left)
    right_tokens = _tokenize_text(right)
    return _token_jaccard_tokens(left_tokens, right_tokens)


def _tokenize_text(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(str(text or "")[:_MAX_TEXT_CHARS].casefold()))


def _token_jaccard_tokens(left_tokens: set[str], right_tokens: set[str]) -> float:
    if not left_tokens or not right_tokens:
        return 0.0
    common = len(left_tokens & right_tokens)
    return common / (len(left_tokens) + len(right_tokens) - common)


def mmr_select(
    texts: Sequence[str],
    relevance_scores: Sequence[float],
    *,
    lambda_param: float = 0.78,
    limit: int | None = None,
) -> list[MmrSelection]:
    """Select all (or a bounded number of) candidates with MMR ordering."""

    if not 0.0 <= lambda_param <= 1.0:
        raise ValueError("lambda_param must be between 0 and 1")
    if len(texts) != len(relevance_scores):
        raise ValueError("texts and relevance_scores must have equal length")
    if not texts:
        return []

    target_limit = len(texts) if limit is None else max(min(int(limit), len(texts)), 0)
    if target_limit == 0:
        return []

    token_sets = [_tokenize_text(text) for text in texts]
    scores = [float(score) for score in relevance_scores]
    maximum = max(scores)
    if maximum > 0:
        normalized = [max(score, 0.0) / maximum for score in scores]
    else:
        minimum = min(scores)
        spread = maximum - minimum
        normalized = [((score - minimum) / spread) if spread > 0 else 1.0 for score in scores]

    remaining = set(range(len(texts)))
    # The maximum overlap with the selected set can only increase. Each
    # newly selected text contributes exactly one comparison per survivor.
    overlaps = [0.0] * len(texts)
    result: list[MmrSelection] = []
    while remaining and len(result) < target_limit:
        best_index = max(
            remaining,
            key=lambda index: (
                lambda_param * normalized[index] - (1.0 - lambda_param) * overlaps[index],
                normalized[index],
                -index,
            ),
        )
        redundancy = overlaps[best_index]
        score = lambda_param * normalized[best_index] - (1.0 - lambda_param) * redundancy
        remaining.remove(best_index)
        result.append(MmrSelection(best_index, round(score, 6), round(redundancy, 6)))
        if len(result) < target_limit:
            for index in remaining:
                overlaps[index] = max(
                    overlaps[index], _token_jaccard_tokens(token_sets[index], token_sets[best_index])
                )
    return result


__all__ = ["MmrSelection", "mmr_select", "token_jaccard_similarity"]
