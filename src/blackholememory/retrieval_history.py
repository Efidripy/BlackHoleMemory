"""Content-free retrieval regression receipts for CI and operator-owned evaluation reports.

Run python -m blackholememory.retrieval_history --help for the offline and
live-report modes. Neither mode contacts a provider or writes memory records.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from .filesystem_boundaries import read_bytes_safely, write_bytes_exclusive
from .retrieval_metrics import measurement_contract, quality_metrics, score_details

_SCHEMA = "bhm.retrieval-history.v1"
_MAX_REPORT = 32 * 1024 * 1024
_MAX_GOLDEN = 4 * 1024 * 1024
_MAX_QUESTIONS = 5000
_OFFLINE_LIMIT_MS = 100.0
_HIGHER = (
    "precision_at_k",
    "recall_at_k",
    "pass_at_1",
    "pass_at_top",
    "mrr",
    "correct_refusal_rate",
)
_LOWER = (
    "false_answer_rate",
    "false_refusal_rate",
    "false_confident_rate",
    "error_rate",
    "degraded_rate",
)


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("Invalid retrieval measurement")


def _number(value: object) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _percentile(samples: list[float], percentile: float) -> float:
    values = sorted(samples)
    index = (len(values) - 1) * percentile
    lo = math.floor(index)
    return round(values[lo] + (values[math.ceil(index)] - values[lo]) * (index - lo), 2)


def _metrics(rows: list[dict], top: int) -> dict:
    positives = [row for row in rows if row["expected_count"]]
    negatives = [row for row in rows if row["is_expect_none"]]
    latencies = [row["latency_ms"] for row in rows]
    metrics = quality_metrics(rows, top)
    # Keep only fixed-key aggregate numbers. No question kinds, arbitrary labels,
    # errors, identifiers, per-request timings, or free-form metadata are exported.
    metrics.pop("errors_by_type")
    answered = [r for r in positives if not r["error"]]
    false_refusals = sum(not r["returned_count"] for r in answered)
    metrics.update(
        false_refusals=false_refusals,
        false_refusal_rate=round(false_refusals / len(answered), 6)
        if answered
        else None,
        pass_at_1=round(
            sum(r["first_relevant_rank"] == 1 for r in positives) / len(positives), 4
        )
        if positives
        else None,
        pass_at_top=round(sum(r["passed"] for r in positives) / len(positives), 4)
        if positives
        else None,
        correct_refusal_rate=round(
            sum(r["passed"] for r in negatives) / len(negatives), 4
        )
        if negatives
        else None,
        expect_none_total=len(negatives),
        expect_none_passed=sum(r["passed"] for r in negatives),
        overall_passed=sum(r["passed"] for r in rows),
        request_errors=sum(bool(r["error"]) for r in rows),
        latency_ms={
            "mean": round(statistics.mean(latencies), 2),
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
        },
    )
    return metrics


def _score(
    item: dict, response: dict, elapsed: float, top: int, error: str | None = None
) -> dict:
    details = score_details(item, response, error, top)
    negative = bool(item.get("expect_none"))
    passed = (
        (not details["returned_count"] and not details["confident"])
        if negative
        else details["relevant_at_top"] > 0
    )
    return {
        **details,
        "is_route": False,
        "is_expect_none": negative,
        "passed": not error and passed,
        "latency_ms": elapsed,
        "error": error,
    }


def verified_report(golden: dict, report: dict) -> tuple[dict, dict]:
    """Re-score visible IDs instead of trusting a supplied verdict or arbitrary aggregate."""
    items = golden["items"]
    _require(
        golden["schema"] == "bhm.memory-golden.v1"
        and isinstance(items, list)
        and 0 < len(items) <= _MAX_QUESTIONS
    )
    contract = report["measurement"]
    top, limit = contract["top_k"], contract["limit"]
    # The evaluation utility discloses at most ten IDs. Larger pages cannot be
    # independently checked (in particular, ranks beyond ten would affect MRR).
    _require(type(top) is int and type(limit) is int and 1 <= top <= limit <= 10)
    _require(
        contract["abstain"] is True
        and contract["detail"] in (None, "compact", "full")
        and _number(contract["timeout"])
        and type(contract["questions"]) is int
    )
    expected = measurement_contract(
        items,
        top=top,
        limit=limit,
        abstain=True,
        detail=contract["detail"],
        timeout=contract["timeout"],
    )
    _require(expected == contract)
    summary = report["summary"]
    _require(
        summary["refusal_policy"] == "empty_nonconfident" and summary["top_k"] == top
    )
    _require(
        isinstance(report["items"], list)
        and len(report["items"]) == len(items) == summary["total_questions"]
    )
    index = {r["id"]: r for r in report["items"]}
    _require(len(index) == len(items))
    rows = []
    for item in items:
        _require(
            not item.get("expect_route")
            and (item.get("expect_none") is True or bool(item.get("expected_ids")))
        )
        result = index[item["id"]]
        details = result["top_details"]
        elapsed = result["latency_ms"]
        error = result["error"]
        _require(
            _number(elapsed)
            and (error is None or (isinstance(error, str) and bool(error)))
        )
        _require(
            isinstance(details, list)
            and len(details) <= limit
            and not (error and details)
        )
        _require(
            all(
                isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"]
                for x in details
            )
        )
        _require(type(result["degraded"]) is bool)
        row = _score(
            item,
            {
                "memories": details,
                "answerability": result["answerability"],
                "degraded": result["degraded"],
            },
            elapsed,
            top,
            error,
        )
        for key in (
            "expected_count",
            "relevant_at_top",
            "first_relevant_rank",
            "returned_count",
            "confident",
            "passed",
            "is_expect_none",
            "is_route",
        ):
            _require(result[key] == row[key] and type(result[key]) is type(row[key]))
        _require(result["rank"] == row["first_relevant_rank"])
        rows.append(row)
    metrics = _metrics(rows, top)
    for name, value in metrics.items():
        # These two history-only aggregates are calculated directly from
        # the count-verified positive rows. The evaluation CLI predates them.
        if name in {"false_refusals", "false_refusal_rate"}:
            continue
        if name == "latency_ms":
            # Evaluation rounds rows after computing the summary.
            for field, cur in value.items():
                supplied = summary[name][field]
                _require(_number(supplied) and abs(cur - supplied) <= 0.011)
        elif (
            name in ("pass_at_1", "pass_at_top", "correct_refusal_rate")
            and value is None
        ):
            _require(summary[name] == 0)
        else:
            _require(summary[name] == value and type(summary[name]) is type(value))
    return expected, metrics


def offline_regression() -> tuple[dict, dict]:
    """Frozen synthetic candidates exercise production fusion, confidence and abstention."""
    from .app_core_hit import _rank_hybrid_vector_hits
    from .memory_search_compact import apply_abstain
    from .retrieval_confidence import AnswerabilityThresholds
    from .retrieval_time import assess_time, rank_temporal
    from .retrieval_evidence import prioritize_revision

    cases = [
        (
            "Как перезапустить службу?",
            ["run"],
            [("run", "Service restart instructions.", 0.78)],
        ),
        (
            "Как восстановить базу данных Redis?",
            [],
            [("wrong", "PostgreSQL database recovery.", 0.86)],
        ),
        (
            "Gateway v1.2.3",
            ["target"],
            [("other", "Gateway v1.2.30", 0.9), ("target", "Gateway v1.2.3", 0.65)],
        ),
        ("Gateway v1.2.4", [], [("other", "Gateway v1.2.3", 0.89)]),
        ("Compare Gateway v1.2 and v1.3", [], [("half", "Gateway v1.2", 0.92)]),
        (
            "журнал аудита",
            ["audit"],
            [("audit", "журнал аудита в архиве", 0.86), ("other", "смена темы", 0.46)],
        ),
        (
            "migration checklist",
            ["steps"],
            [
                ("other", "theme preference", 0.31),
                ("steps", "migration checklist for backups", 0.88),
            ],
        ),
        (
            "c41be25 update",
            ["new"],
            [("old", "a41be25 update", 0.93), ("new", "c41be25 update", 0.55)],
        ),
        ("b51a87c update", [], [("other", "a41be25 update", 0.91)]),
        ("орбитальный телескоп", [], [("other", "план миграции", 0.34)]),
        (
            "provision storage",
            [],
            [("other", "theme settings\nВопросы: provision storage", 0.39)],
        ),
    ]
    items = []
    rows = []
    for i, (query, targets, candidates) in enumerate(cases):
        item = {"id": str(i), "q": query, "fixtures": candidates}
        item.update({"expected_ids": targets} if targets else {"expect_none": True})
        items.append(item)
        hits = [
            {"id": key, "content": body, "score": score, "metadata": {}}
            for key, body, score in candidates
        ]
        started = time.perf_counter()
        ranked = prioritize_revision(query, _rank_hybrid_vector_hits(query, hits))
        ranked = rank_temporal(query, ranked)
        answer = assess_time(
            SimpleNamespace(query=query), ranked, thresholds=AnswerabilityThresholds()
        )
        response = apply_abstain(
            {"memories": ranked, "answerability": answer}, SimpleNamespace(abstain=True)
        )
        rows.append(_score(item, response, (time.perf_counter() - started) * 1000, 1))
    contract = measurement_contract(
        items, top=1, limit=2, abstain=True, detail="full", timeout=1
    )
    return contract, _metrics(rows, 1)


def regressions(
    current: dict, baseline: dict | None, max_p95_ms: float | None
) -> list[str]:
    failures = []
    if current["request_errors"]:
        failures.append("request_errors")
    if baseline:
        for name in (*_HIGHER, *_LOWER):
            previous = baseline[name]
            now = current[name]
            if previous is not None and (
                now is None or (now < previous if name in _HIGHER else now > previous)
            ):
                failures.append(name)
    if max_p95_ms is not None:
        _require(_number(max_p95_ms) and max_p95_ms > 0)
        if current["latency_ms"]["p95"] > max_p95_ms:
            failures.append("latency_p95")
    return failures


def _read(path: Path, limit: int) -> dict:
    data = json.loads(read_bytes_safely(path, max_bytes=limit))
    _require(isinstance(data, dict))
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument(
        "--offline", action="store_true", help="Run the fixed local policy check"
    )
    modes.add_argument(
        "--report",
        type=Path,
        help="Existing strict --abstain evaluation with exact IDs and limit <= 10",
    )
    parser.add_argument(
        "--golden", type=Path, help="Required original corpus for report verification"
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        help="Previous detailed report with identical corpus and settings",
    )
    parser.add_argument(
        "--history-dir",
        type=Path,
        required=True,
        help="Append one aggregate JSON receipt per run",
    )
    parser.add_argument(
        "--revision",
        required=True,
        help="Evaluated Git SHA (7 to 40 hexadecimal digits)",
    )
    parser.add_argument(
        "--max-p95-ms",
        type=float,
        help="Fail if the controlled latency budget is exceeded",
    )
    args = parser.parse_args(argv)
    try:
        _require(bool(re.fullmatch(r"[a-fA-F0-9]{7,40}", args.revision)))
        limit = args.max_p95_ms
        previous = None
        if args.offline:
            _require(not args.golden and not args.baseline)
            contract, metrics = offline_regression()
            limit = _OFFLINE_LIMIT_MS if limit is None else limit
            previous = {
                "precision_at_k": 1.0,
                "recall_at_k": 1.0,
                "pass_at_top": 1.0,
                "pass_at_1": 1.0,
                "mrr": 1.0,
                "correct_refusal_rate": 1.0,
                "false_answer_rate": 0.0,
                "false_refusal_rate": 0.0,
                "false_confident_rate": 0.0,
                "error_rate": 0.0,
                "degraded_rate": 0.0,
            }
        else:
            _require(args.golden is not None)
            golden = _read(args.golden, _MAX_GOLDEN)
            contract, metrics = verified_report(golden, _read(args.report, _MAX_REPORT))
            if args.baseline:
                other, previous = verified_report(
                    golden, _read(args.baseline, _MAX_REPORT)
                )
                _require(other == contract)
        failures = regressions(metrics, previous, limit)
        now = datetime.now(timezone.utc)
        record = {
            "schema": _SCHEMA,
            "mode": "offline" if args.offline else "report",
            "revision": args.revision.lower(),
            "observed_at": now.isoformat(),
            "measurement": contract,
            "metrics": metrics,
            "reference": previous,
            "max_p95_ms": limit,
            "failed_checks": failures,
            "ok": not failures,
        }
        encoded = json.dumps(
            record, sort_keys=True, allow_nan=False, separators=(",", ":")
        )
        name = f"{now:%Y%m%dT%H%M%S%fZ}-{record['revision']}-{uuid4().hex}.json"
        write_bytes_exclusive(args.history_dir / name, (encoded + "\n").encode())
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        print(
            "Invalid retrieval report, contract, budget or history location.",
            file=sys.stderr,
        )
        return 2
    print(encoded)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
