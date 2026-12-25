"""Deterministic confidence signals for memory retrieval."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any, Mapping

from .retrieval_corroboration import corroborated, missing_subjects
from .retrieval_evidence import assess_text, exact_consensus, readable_query


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_types(name: str) -> tuple[str, ...]:
    return tuple(part.strip().casefold() for part in os.getenv(name, "").split(",") if part.strip())


@dataclass(frozen=True)
class AnswerabilityThresholds:
    # Calibrated 2026-10-29 on the golden questions: query-term coverage in the
    # top hits separates real answers from near misses; vector score does not.
    confident_score: float = 0.6
    confident_overlap: float = 0.45
    none_overlap: float = 0.25
    # Generic records can also score highly. The optional score ceiling defaults to off.
    none_score_ceiling: float = 10.0
    # Operator-configured rescue requires both thresholds.
    semantic_rescue_score: float = 0.0
    semantic_rescue_rank: float = 0.0
    semantic_rescue_overlap: float = 0.05
    semantic_rescue_memory_types: tuple[str, ...] = ()
    rerank_rescue_score: float = 0.0

    @classmethod
    def from_env(cls) -> "AnswerabilityThresholds":
        return cls(
            confident_score=_env_float("BHM_ANSWERABILITY_CONFIDENT_SCORE", cls.confident_score),
            confident_overlap=_env_float("BHM_ANSWERABILITY_CONFIDENT_OVERLAP", cls.confident_overlap),
            none_overlap=_env_float("BHM_ANSWERABILITY_NONE_OVERLAP", cls.none_overlap),
            none_score_ceiling=_env_float("BHM_ANSWERABILITY_NONE_SCORE_CEILING", cls.none_score_ceiling),
            semantic_rescue_score=_env_float("BHM_ANSWERABILITY_SEMANTIC_RESCUE_SCORE", cls.semantic_rescue_score),
            semantic_rescue_rank=_env_float("BHM_ANSWERABILITY_SEMANTIC_RESCUE_RANK", cls.semantic_rescue_rank),
            semantic_rescue_overlap=_env_float("BHM_ANSWERABILITY_SEMANTIC_RESCUE_OVERLAP", cls.semantic_rescue_overlap),
            semantic_rescue_memory_types=_env_types("BHM_ANSWERABILITY_SEMANTIC_RESCUE_MEMORY_TYPES"),
            rerank_rescue_score=_env_float("BHM_ANSWERABILITY_RERANK_RESCUE_SCORE", cls.rerank_rescue_score),
        )


def _number(item: Mapping[str, Any], key: str) -> float | None:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
    value = item.get(key, metadata.get(key))
    try:
        number = float(value) if value is not None else None
        return number if number is not None and math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _channel_set(item: Mapping[str, Any]) -> set[str]:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
    channels = item.get("fusion_channels", metadata.get("fusion_channels")) or []
    return {str(channel).casefold() for channel in channels}


def _memory_type(item: Mapping[str, Any]) -> str:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
    return str(item.get("memory_type", metadata.get("memory_type")) or "").casefold()


def assess_answerability(
    query: str,
    memories: list[dict],
    *,
    thresholds: AnswerabilityThresholds | None = None,
) -> dict:
    """Assess whether returned memories likely answer a query."""

    configured = (AnswerabilityThresholds(**thresholds) if isinstance(thresholds, Mapping) else thresholds) or AnswerabilityThresholds.from_env()
    if not memories or not str(query or "").strip():
        return {"status": "none", "reason": "no_candidates", "signals": {"top_score": 0.0, "score_gap": 0.0, "lexical_overlap": 0.0, "top_lexical_rank": None, "channels_agree": False}}

    scores = [max((value for value in (_number(item, "raw_qdrant_score"), _number(item, "semantic_score"), _number(item, "score")) if value is not None), default=0.0) for item in memories]
    top_score = scores[0]
    others = scores[1:]
    score_gap = top_score - (sum(others) / len(others) if others else 0.0)
    evidence = assess_text(query, memories)
    lexical_overlap = evidence.pool_overlap
    lexical_rank = _number(memories[0], "lexical_rank")
    semantic_rank = _number(memories[0], "semantic_rank")
    channels = _channel_set(memories[0])
    channels_agree = bool(
        (semantic_rank is not None and lexical_rank is not None)
        or ({"semantic", "lexical"} <= channels)
        or (any("semantic" in channel for channel in channels) and any("lexical" in channel for channel in channels))
    )
    rescue_rank: float | None = None
    rescue_score: float | None = None
    if configured.semantic_rescue_score > 0 and configured.semantic_rescue_rank > 0:
        for item, score in zip(memories, scores):
            rank = _number(item, "semantic_rank")
            if (
                lexical_overlap >= configured.semantic_rescue_overlap
                and score >= configured.semantic_rescue_score
                and rank is not None
                and 1 <= rank <= configured.semantic_rescue_rank
                and (not configured.semantic_rescue_memory_types or _memory_type(item) in configured.semantic_rescue_memory_types)
            ):
                rescue_rank = rank
                rescue_score = score
                break
    rerank_scores = [value for value in (_number(item, "llm_rerank_score") for item in memories[:3]) if value is not None]
    top_rerank = _number(memories[0], "llm_rerank_score")
    signals = {
        "top_rerank_score": top_rerank,
        "top_score": round(top_score, 4),
        "top_lexical_overlap": round(evidence.top_overlap, 4),
        "identifiers_match": evidence.identifiers_match,
        "score_gap": round(score_gap, 4),
        "lexical_overlap": round(lexical_overlap, 4),
        "top_lexical_rank": int(lexical_rank) if lexical_rank is not None and lexical_rank.is_integer() else (round(lexical_rank, 4) if lexical_rank is not None else None),
        "channels_agree": channels_agree,
        "semantic_rescue_rank": int(rescue_rank) if rescue_rank is not None and rescue_rank.is_integer() else (round(rescue_rank, 4) if rescue_rank is not None else None),
        "semantic_rescue_score": round(rescue_score, 4) if rescue_score is not None else None,
    }
    if not readable_query(query):
        return {"status": "none", "reason": "unreadable_query", "signals": signals}
    signals["open_temporal_conflict"] = evidence.conflicted
    possible = bool((memories[0].get("metadata") or {}).get("possible_conflict"))
    signals["possible_conflict"] = possible
    if evidence.missing_revision:
        return {"status": "none", "reason": "revision_not_found", "signals": signals}
    if missing_subjects(query, memories):
        return {"status": "none", "reason": "missing_named_subjects", "signals": signals}
    if (memories[0].get("metadata") or {}).get("reviewed_relevance") and not (possible or evidence.conflicted):
        return {"status": "weak", "reason": "reviewed_relevance", "signals": signals}
    # Preserve exact keyword lookups while respecting context-only votes for questions.
    if ((memories[0].get("metadata") or {}).get("no_direct_answer") and not (possible or evidence.conflicted)
            and ("?" in query or (lexical_overlap < configured.confident_overlap and top_score < configured.confident_score))):
        return {"status": "none", "reason": "context_only", "signals": signals}
    if evidence.identifiers_match and evidence.top_overlap >= configured.confident_overlap:
        strong = top_score >= configured.confident_score
        exact = configured.confident_score <= AnswerabilityThresholds.confident_score and exact_consensus(
            evidence, lexical_rank, semantic_rank, top_rerank, configured.rerank_rescue_score
        )
        if strong or exact:
            if evidence.conflicted:
                return {"status": "weak", "reason": "open_temporal_conflict", "signals": signals}
            if possible:
                return {"status": "weak", "reason": "possible_conflict", "signals": signals}
            reason = "strong_top_match" if strong else "exact_identifier_consensus"
            return {"status": "confident", "reason": reason, "signals": signals}
    if configured.rerank_rescue_score > 0 and any(configured.rerank_rescue_score <= grade <= 10 for grade in rerank_scores):
        return {"status": "weak", "reason": "rerank_graded_match", "signals": signals}
    if rescue_score is not None:
        return {"status": "weak", "reason": "semantic_ranked_match", "signals": signals}
    if lexical_overlap <= configured.none_overlap and top_score < configured.none_score_ceiling:
        if corroborated(query, memories[0], scores, semantic_rank=semantic_rank, lexical_rank=lexical_rank,
                        grade=top_rerank, signals=signals):
            return {"status": "weak", "reason": "corroborated_paraphrase", "signals": signals}
        return {"status": "none", "reason": "low_query_coverage", "signals": signals}
    return {"status": "weak", "reason": "partial_query_coverage", "signals": signals}
