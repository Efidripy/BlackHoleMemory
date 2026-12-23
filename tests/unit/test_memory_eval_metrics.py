"""Exact, negative and operational metrics for the BHM question runner."""

from __future__ import annotations

import json

import pytest

from blackholememory.retrieval_metrics import compare_reports
from tests.unit.test_memory_eval import _load_eval_module


def _evaluate(monkeypatch, items, responses, **kwargs):
    runner = _load_eval_module()

    def request(**options):
        data = responses[options["query"]]
        return (None, 0, 40, "Timeout") if data is None else (data, 120, 10, None)

    monkeypatch.setattr(runner, "make_search_request", request)
    return runner.run_evaluation(
        {"items": items},
        base_url="http://127.0.0.1:8000",
        token="dummy",
        top=2,
        **kwargs,
    )


def test_unique_exact_ids_fixed_slots_and_errors_count_as_misses(monkeypatch):
    cases = [
        {
            "id": "p1",
            "query": "alpha",
            "expected_ids": ["one", "two", "two"],
            "expect_any": ["wrong"],
        },
        {"id": "p2", "q": "beta", "expected_ids": ["four"]},
        {"id": "p3", "q": "gamma", "expected_ids": ["five"]},
        {"id": "p4", "q": "legacy", "expect_any": ["free text"]},
    ]
    report = _evaluate(
        monkeypatch,
        cases,
        {
            "alpha": {
                "memories": [
                    {"id": "someone", "title": "wrong"},
                    {"id": "one"},
                    {"id": "two"},
                ]
            },
            "beta": {"memories": [{"id": "four"}, {"id": "four"}]},
            "gamma": None,
            "legacy": {"memories": [{"id": "other", "snippet": "free text"}]},
        },
    )
    summary = report["summary"]
    assert report["items"][0]["rank"] == 2
    assert summary["exact_questions"] == 3
    assert summary["relevant_at_top"] == 2
    assert summary["precision_slots"] == 6 and summary["expected_total"] == 4
    assert summary["precision_at_k"] == pytest.approx(2 / 6, abs=1e-6)
    assert summary["recall_at_k"] == 0.5 and summary["mrr"] == 0.5
    assert summary["request_errors"] == 1 and summary["error_rate"] == 0.25
    assert summary["errors_by_type"] == {"timeout": 1}
    assert summary["latency_ms"]["p50"] == 10
    assert summary["false_answer_rate"] is None


def test_false_returns_and_false_confidence_are_independent(monkeypatch):
    items = [
        {"id": key, "q": key, "expect_none": True}
        for key in ["weak", "strong", "none", "error", "bad"]
    ]
    report = _evaluate(
        monkeypatch,
        items,
        {
            "weak": {
                "memories": [{"id": "hit"}],
                "answerability": {"status": "weak"},
                "retrieval": {"mode": "federated-fallback-grace"},
            },
            "strong": {
                "memories": [{"id": "hit"}],
                "answerability": {"status": "confident"},
            },
            "none": {"memories": []},
            "error": None,
            "bad": {"memories": "invalid"},
        },
    )
    summary = report["summary"]
    assert summary["negative_responses"] == 3
    assert summary["request_errors"] == 2 and summary["degraded_responses"] == 1
    assert summary["false_answer_rate"] == pytest.approx(2 / 3)
    assert summary["false_confident_rate"] == pytest.approx(1 / 3, abs=1e-6)
    assert summary["precision_at_k"] is None and summary["mrr"] is None


def test_paired_comparison_omits_text_and_rejects_mismatches(monkeypatch):
    cases = [
        {
            "id": "private identifier",
            "q": "private question",
            "project": "demo",
            "expected_ids": ["answer"],
        },
        {"id": "private negative", "q": "negative", "expect_none": True},
    ]
    cold = {"private question": {"memories": []}, "negative": None}
    warm = {
        "private question": {"memories": [{"id": "answer", "title": "private title"}]},
        "negative": {"memories": []},
    }
    baseline = _evaluate(monkeypatch, cases, cold)
    report = _evaluate(monkeypatch, cases[::-1], warm)
    comparison = compare_reports(baseline, report)
    assert comparison["paired_successes"] == 1 and comparison["gained"] == 1
    assert comparison["delta"]["recall_at_k"] == 1.0
    assert comparison["delta"]["false_answer_rate"] is None
    assert "private" not in json.dumps(comparison)
    with pytest.raises(ValueError):
        compare_reports(baseline, _evaluate(monkeypatch, cases, cold, abstain=True))
    with pytest.raises(ValueError):
        compare_reports(
            baseline,
            _evaluate(monkeypatch, [dict(cases[0], project="new"), cases[1]], cold),
        )
    with pytest.raises(ValueError):
        compare_reports(baseline, dict(report, items=[]))
    with pytest.raises(ValueError):
        _evaluate(monkeypatch, cases * 2, cold)


def test_comparison_cli_and_distinct_outputs(tmp_path, monkeypatch):
    runner = _load_eval_module()
    golden, before, delta = [
        tmp_path / name for name in ("golden.json", "before.json", "delta.json")
    ]
    golden.write_text(
        json.dumps(
            {
                "schema": "bhm.memory-golden.v1",
                "items": [
                    {"id": "q1", "query": "private text", "expected_ids": ["x"]},
                ],
            }
        )
    )
    monkeypatch.setenv("BHM_CALLER_TOKEN", "unused")
    monkeypatch.setattr(
        runner,
        "make_search_request",
        lambda **kw: ({"memories": [{"id": "x"}]}, 80, 5, None),
    )
    args = ["--golden", str(golden)]
    assert runner.main([*args, "--out", str(before)]) == 0
    assert (
        runner.main([*args, "--baseline", str(before), "--comparison-out", str(delta)])
        == 0
    )
    assert "private" not in delta.read_text()
    assert json.loads(delta.read_text())["delta"]["mrr"] == 0
    assert runner.main([*args, "--out", str(golden)]) == 2


def test_abstain_requires_empty_nonconfident_response_and_legacy_mode_is_explicit(monkeypatch):
    cases = [{"id": name, "q": name, "expect_none": True} for name in ("weak", "strong", "none", "error")]
    responses = {
        "weak": {"memories": [{"id": "m1"}], "answerability": {"status": "weak"}},
        "strong": {"memories": [], "answerability": {"status": "confident"}},
        "none": {"memories": [], "answerability": {"status": "none"}},
        "error": None,
    }
    legacy = _evaluate(monkeypatch, cases, responses)["summary"]
    strict = _evaluate(monkeypatch, cases, responses, abstain=True)["summary"]
    assert legacy["refusal_policy"] == "legacy_weak_or_empty"
    assert legacy["correct_refusal_rate"] == 0.75
    assert strict["refusal_policy"] == "empty_nonconfident"
    assert strict["correct_refusal_rate"] == 0.25
    assert strict["expect_none_passed"] == 1
    assert strict["false_answers"] == 1
    assert strict["false_confident"] == 1
    assert strict["negative_responses"] == 3
