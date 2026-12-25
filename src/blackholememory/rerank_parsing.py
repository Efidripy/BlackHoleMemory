"""Validate candidate numbers and parse listwise reranker responses."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any


def _parse_listwise(text: str, candidate_count: int) -> tuple[list[int], set[int]]:
    value = text.strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid listwise response") from exc
    if (
        not isinstance(parsed, Mapping)
        or not isinstance(parsed.get("order"), list)
        or not isinstance(parsed.get("answers"), list)
    ):
        raise ValueError("invalid listwise response shape")

    order: list[int] = []
    seen: set[int] = set()
    for item in parsed["order"]:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("invalid listwise candidate number")
        if not 1 <= item <= candidate_count or item in seen:
            continue
        seen.add(item)
        order.append(item)
    if not order:
        raise ValueError("empty listwise order")

    answers: set[int] = set()
    for item in parsed["answers"]:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("invalid listwise answer number")
        if item in seen:
            answers.add(item)
    return order, answers


def _clean_candidate_ids(
    raw_list: Any,
    candidate_count: int,
    seen: set[int],
) -> list[int]:
    if not isinstance(raw_list, list):
        return []
    cleaned: list[int] = []
    for item in raw_list:
        if isinstance(item, bool):
            continue
        cid: int | None = None
        if isinstance(item, int):
            cid = item
        elif isinstance(item, str) and item.strip().isdigit():
            try:
                cid = int(item.strip())
            except ValueError:
                cid = None
        if cid is not None and 1 <= cid <= candidate_count and cid not in seen:
            seen.add(cid)
            cleaned.append(cid)
    return cleaned


def _parse_listwise3(
    text: str,
    candidate_count: int,
) -> tuple[list[int], list[int], list[int]]:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("no json object found")
    try:
        parsed = json.loads(text[start : end + 1])
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid listwise3 response json") from exc
    if not isinstance(parsed, Mapping):
        raise ValueError("invalid listwise3 response shape")

    seen: set[int] = set()
    direct_answers = _clean_candidate_ids(parsed.get("direct_answers"), candidate_count, seen)
    useful_context = _clean_candidate_ids(parsed.get("useful_context"), candidate_count, seen)
    irrelevant = _clean_candidate_ids(parsed.get("irrelevant"), candidate_count, seen)

    if not direct_answers and not useful_context and not irrelevant:
        raise ValueError("all listwise3 candidate groups are empty")

    return direct_answers, useful_context, irrelevant


LISTWISE_CONTEXT_SCORE = 4.6


def listwise_grades(count, direct, context, irrelevant):
    """Map validated, one-based listwise classifications to ranking scores."""
    scores = [4.0] * count
    for cid in irrelevant:
        scores[cid - 1] = 1.5
    for cid in context:
        scores[cid - 1] = LISTWISE_CONTEXT_SCORE
    for rank, cid in enumerate(direct):
        scores[cid - 1] = max(5.0, 10.0 - 0.35 * rank)
    return scores
