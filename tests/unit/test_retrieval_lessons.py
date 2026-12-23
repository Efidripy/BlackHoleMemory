"""Supervised corrections cannot serve as authority or train on an exam."""

import json
from types import SimpleNamespace
import pytest

from blackholememory import retrieval_lessons as lessons
from blackholememory.retrieval_metrics import measurement_contract
from blackholememory.retrieval_authority import current_metadata
from blackholememory.retrieval_confidence import assess_answerability
from blackholememory.retrieval_query_plan import _contour_timing_stage

Q = "Как service_write пишет от имени оператора через MCP?"


def record(key="yes", body="MCP service_write пишет как оператор.", **meta):
    return {
        "source_id": key,
        "project": "demo",
        "content": body,
        "metadata": {"revision_id": "r1", **meta},
    }


def example(split="", **fields):
    item = {
        "project": "demo",
        "q": Q,
        "expected_ids": ["yes"],
        "id": "case",
        "set": split,
    }
    corpus = {"schema": "bhm.memory-golden.v1", "items": [item]}
    measurement = measurement_contract(
        [item], top=3, limit=5, abstain=True, detail="compact", timeout=10
    )
    report = {
        "measurement": measurement,
        "items": [
            {"id": "case", "passed": False, "top_details": [{"id": "no"}], **fields}
        ],
    }
    service = SimpleNamespace(
        get_records=lambda ids, **_: [
            record(),
            record("no", "MCP service_write takes a title"),
        ]
    )
    return service, corpus, report


def fit(split="", **fields):
    service, corpus, report = example(split, **fields)
    return lessons.train(service, "demo", corpus, report)


def install(tmp_path, rules):
    path = lessons.artifact_path(tmp_path, "demo")
    path.parent.mkdir(exist_ok=True)
    artifact = {"schema": lessons._SCHEMA, "project": "demo", "rules": rules}
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return path


def test_relevance_is_learned_from_a_distinctive_term_without_storing_text(tmp_path):
    rules = fit()
    path = install(tmp_path, rules)
    assert len(rules) == 1 and "service_write" not in path.read_text()
    for query in (
        Q,
        "MCP service_write для оператора",
        "Оператор и service_write через MCP",
    ):
        assert lessons.lookup(tmp_path, "demo", query) == rules[0]
    for query in (
        "MCP service_write title",
        "service_write без оператора MCP",
        "MCP service_write оператор 654",
        "MCP service_write оператор other_call",
    ):
        assert lessons.lookup(tmp_path, "demo", query) is None
    assert lessons.lookup(tmp_path, "other", Q) is None
    rows = [record("no", "other"), record()]
    result = lessons.promote(rows, "demo", rules[0])
    assert result[0]["source_id"] == "yes" and not rows[1]["metadata"].get(
        "reviewed_relevance"
    )
    assert assess_answerability(Q, result)["status"] == "weak"


@pytest.mark.parametrize(
    "split",
    ["independent", "EXAM", "test", "holdout", "heldout-paraphrase", "not-reviewed"],
)
def test_eval_splits_never_train(split):
    assert not fit(split)


@pytest.mark.parametrize(
    "fields",
    [
        {"passed": True},
        {"error": "Timeout"},
        {"degraded": True},
        {"top_details": []},
        {"top_details": [{"id": "yes"}]},
    ],
)
def test_no_training_on_success_error_or_degraded_result(fields):
    assert not fit(**fields)


def test_wrong_corpus_rejected():
    service, corpus, report = example()
    corpus["items"][0]["q"] += " changed"
    with pytest.raises(ValueError):
        lessons.train(service, "demo", corpus, report)


@pytest.mark.parametrize(
    "changed",
    [
        record(revision_id="r2"),
        record(body="changed"),
        record(lifecycle="draft"),
        record(archived_at="2025"),
        record(event_role="trace"),
        record(possible_conflict=True),
        record(open_temporal_conflict=True),
        {**record(), "project": "other"},
    ],
)
def test_stale_disputed_or_ineligible_sources_not_promoted(changed):
    rows = [record("no", "other"), changed]
    assert lessons.promote(rows, "demo", fit()[0]) is rows


def test_no_cross_scope_injection_and_no_projection_vote(tmp_path):
    rule = fit()[0]
    install(tmp_path, [rule])
    rows = []

    def filtered(hits, **kwargs):
        assert kwargs["project_name"] == "demo" and kwargs["domain"] == "ops"
        return []

    assert (
        lessons.add_candidate(tmp_path, "demo", Q, rows, filtered, {"domain": "ops"})
        is None
    )
    assert not rows
    assert not current_metadata(
        {"metadata": {"reviewed_relevance": True}}, record()
    ).get("reviewed_relevance")

    def hydrate(hits, **kwargs):
        return [{**record(), "_review_record": record()}]

    found, rows = lessons.review_candidates(tmp_path, "demo", Q, [], hydrate, {})
    assert found == rule and len(rows) == 1
    assert not lessons.add_candidate(
        tmp_path, "demo", Q, [], lambda *a, **kw: [record(revision_id="r2")], {}
    )


def test_invalid_or_ambiguous_hints_fall_back(tmp_path):
    rule = fit()[0]
    path = install(tmp_path, [rule, {**rule, "id": "second"}])
    assert not lessons.lookup(tmp_path, "demo", Q)
    for payload in (
        "{",
        "[]",
        "null",
        json.dumps({"schema": lessons._SCHEMA, "project": "demo", "rules": [{}]}),
    ):
        path.write_text(payload)
        assert not lessons.lookup(tmp_path, "demo", Q)


def test_diagnostics_allowlist_only_bounded_timing_and_cache_status():
    trace = {
        "schema_version": "bhm.retrieval-contour-trace.v1",
        "contours": [
            {
                "name": "rerank",
                "status": "skipped",
                "enabled": True,
                "cached": True,
                "reason": "private",
                "duration_ms": 999999,
            }
        ],
    }
    stage = _contour_timing_stage(trace)
    assert "private" not in str(stage)
    assert stage["contours"][0]["cached"] is True
    assert stage["contours"][0]["duration_ms"] == 60000
