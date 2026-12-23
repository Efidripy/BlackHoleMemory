"""Content-free identity, exact judgments and paired memory evaluation reports."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from typing import Any


def _digest(value: Any) -> str:
    data = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def measurement_contract(
    items: list[dict],
    *,
    top: int,
    limit: int,
    abstain: bool,
    detail: str | None,
    timeout: float,
) -> dict:
    if not 1 <= top <= limit <= 200 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(
            "Require 1 <= top <= limit <= 200 and a finite positive timeout"
        )
    seen: set[str] = set()
    signatures = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Invalid golden question")
        key = str(item.get("id") or "").strip()
        query = item.get("q") or item.get("query")
        if not key or key in seen or not isinstance(query, str) or not query.strip():
            raise ValueError("A non-empty query and a unique question id are required")
        seen.add(key)
        expected = item.get("expected_ids")
        if expected is not None and (
            not isinstance(expected, list)
            or not expected
            or item.get("expect_none")
            or item.get("expect_route")
            or any(
                not isinstance(value, str) or not value.strip() for value in expected
            )
        ):
            raise ValueError(
                "expected_ids requires a positive question and a non-empty list of string IDs"
            )
        signatures.append(_digest(item))
    return {
        "schema": "bhm.search-measurement.v1",
        "corpus_digest": _digest(sorted(signatures)),
        "questions": len(items),
        "top_k": top,
        "limit": limit,
        "abstain": abstain,
        "detail": detail,
        "timeout": timeout,
    }


def score_details(
    item: dict, response: dict | None, error: str | None, top: int
) -> dict:
    """One vote per unique relevant ID. Duplicate results still occupy a slot."""
    response = response or {}
    expected = set(item.get("expected_ids") or [])
    memories = response.get("memories") if error is None else []
    memories = memories if isinstance(memories, list) else []
    ranks = {}
    for rank, memory in enumerate(memories, 1):
        key = memory.get("id") if isinstance(memory, dict) else None
        if isinstance(key, str) and key in expected:
            ranks.setdefault(key, rank)
    retrieval = response.get("retrieval")
    mode = retrieval.get("mode") if isinstance(retrieval, dict) else None
    status = response.get("answerability")
    return {
        "expected_count": len(expected),
        "relevant_at_top": sum(rank <= top for rank in ranks.values()),
        "first_relevant_rank": min(ranks.values(), default=None),
        "returned_count": len(memories),
        "confident": isinstance(status, dict) and status.get("status") == "confident",
        "degraded": bool(
            response.get("degraded")
            or response.get("fallback_grace")
            or mode in ("federated-fallback-grace", "federated-empty-live-fallback")
        ),
    }


def _ratio(numerator: float, denominator: int) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def quality_metrics(rows: list[dict], top: int) -> dict:
    """Micro P@K uses K slots per positive including empty responses and request errors."""
    exact = [row for row in rows if row.get("expected_count")]
    negatives = [
        row
        for row in rows
        if row["is_expect_none"] and not row["error"] and not row["is_route"]
    ]
    relevant = sum(row["relevant_at_top"] for row in exact)
    expected = sum(row["expected_count"] for row in exact)
    rr = sum(
        1 / row["first_relevant_rank"] for row in exact if row["first_relevant_rank"]
    )
    valid = [row for row in rows if not row["error"]]
    false_answers = sum(bool(row["returned_count"]) for row in negatives)
    confident = sum(row["confident"] for row in negatives)
    errors = Counter()
    for row in rows:
        err = row.get("error")
        if err:
            errors[
                "timeout"
                if err == "Timeout"
                else "http"
                if err.startswith("HTTP ")
                else "invalid_response"
                if err.startswith("Invalid")
                else "transport"
            ] += 1
    return {
        "exact_questions": len(exact),
        "relevant_at_top": relevant,
        "precision_slots": len(exact) * top,
        "expected_total": expected,
        "precision_at_k": _ratio(relevant, len(exact) * top),
        "recall_at_k": _ratio(relevant, expected),
        "mrr": _ratio(rr, len(exact)),
        "negative_responses": len(negatives),
        "false_answers": false_answers,
        "false_answer_rate": _ratio(false_answers, len(negatives)),
        "false_confident": confident,
        "false_confident_rate": _ratio(confident, len(negatives)),
        "error_rate": _ratio(len(rows) - len(valid), len(rows)),
        "errors_by_type": dict(errors),
        "degraded_responses": sum(row["degraded"] for row in valid),
        "degraded_rate": _ratio(sum(row["degraded"] for row in valid), len(valid)),
        "successful_responses": len(valid),
    }


def compare_reports(before: dict, after: dict) -> dict:
    """Allowlist numeric fields only. Reports must describe identical judgments and request settings."""
    contract = after.get("measurement")
    if (
        not contract
        or not isinstance(before, dict)
        or before.get("measurement") != contract
    ):
        raise ValueError("Baseline corpus or request settings do not match")
    policy = "empty_nonconfident" if contract["abstain"] else "legacy_weak_or_empty"
    if any(report["summary"].get("refusal_policy") != policy for report in (before, after)):
        raise ValueError("Baseline and current refusal policies must agree")
    if not contract["questions"]:
        raise ValueError("Cannot compare empty measurements")

    def index(report: dict) -> dict:
        entries = report["items"]
        result = {row["id"]: row for row in entries}
        if len(result) != contract["questions"] or len(entries) != len(result):
            raise ValueError("Missing or repeated question in report")
        return result

    left, right = index(before), index(after)
    if left.keys() != right.keys():
        raise ValueError("Different question IDs in paired reports")

    def metrics(summary: dict) -> dict:
        keys = (
            "pass_at_1",
            "pass_at_top",
            "precision_at_k",
            "recall_at_k",
            "mrr",
            "correct_refusal_rate",
            "false_answer_rate",
            "false_confident_rate",
            "degraded_rate",
            "error_rate",
            "request_errors",
            "negative_responses",
            "exact_questions",
            "successful_responses",
        )
        values = {key: summary[key] for key in keys}
        values.update(
            {
                f"latency_{key}_ms": summary["latency_ms"][key]
                for key in ("mean", "p50", "p95")
            }
        )
        if any(
            v is not None and (type(v) not in (int, float) or not math.isfinite(v))
            for v in values.values()
        ):
            raise ValueError("Invalid numeric metric")
        return values

    a, b = metrics(before["summary"]), metrics(after["summary"])
    paired = [key for key in left if not left[key]["error"] and not right[key]["error"]]
    return {
        "schema": "bhm.memory-comparison.v1",
        "corpus_digest": contract["corpus_digest"],
        "questions": len(left),
        "refusal_policy": policy,
        "paired_successes": len(paired),
        "gained": sum(not left[k]["passed"] and right[k]["passed"] for k in paired),
        "lost": sum(left[k]["passed"] and not right[k]["passed"] for k in paired),
        "paired_mean_latency_delta_ms": _ratio(
            sum(right[k]["latency_ms"] - left[k]["latency_ms"] for k in paired),
            len(paired),
        ),
        "before": a,
        "after": b,
        "delta": {
            k: round(b[k] - a[k], 6) if a[k] is not None and b[k] is not None else None
            for k in a
        },
    }
