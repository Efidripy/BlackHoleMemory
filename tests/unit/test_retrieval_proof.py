"""Preserve direct records, verify their spans and exercise model failure separately."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from blackholememory.memory_search_compact import apply_abstain, compact_search_response
from blackholememory.retrieval_budget import rerank_in_budget
from blackholememory.retrieval_clauses import local_evidence, restore_complements
from blackholememory.retrieval_corroboration import missing_subjects
from blackholememory.retrieval_parts import assess_parts
from blackholememory.retrieval_policy import evaluate
from blackholememory.retrieval_rank_tuning import cap_checkpoints_in_top


def hit(key, text, *, project="demo", grade=None, checkpoint=False, **kw):
    meta = {
        "project": project,
        "source_id": key,
        "semantic_rank": 1,
        "lexical_rank": 2,
        **kw,
    }
    if grade is not None:
        meta["llm_rerank_score"] = grade
    if checkpoint:
        meta.update(memory_type="workflow", event_role="trace", memory_class="episodic")
    return {"id": key, "metadata": meta, "content": text, "score": 0.69}


QUERY = "How did ingestion change? What was decided about publication?"


def test_direct_checkpoints_survive_type_cap_without_displacing_a_foreign_result(
    monkeypatch,
):
    monkeypatch.setenv("BHM_SEARCH_CHECKPOINT_CAP", "1")
    a = hit("a", "Archive batching reduced latency.", grade=10, checkpoint=True)
    b = hit("b", "The deployment uses two worker processes.", grade=9, checkpoint=True)
    c = hit("c", "Reference material.", grade=4.6)
    d = hit("d", "Generic network notes.", grade=4)
    reviewed = [a, b, c, d]
    capped = cap_checkpoints_in_top(reviewed)
    assert capped == [a, c, d, b]
    assert restore_complements(QUERY, "demo", reviewed, capped) == [a, c, b, d]
    assert (
        restore_complements("How did ingestion change?", "demo", reviewed, capped)
        == capped
    )
    for changes in (
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"project": "foreign"},
        {"llm_rerank_score": 4},
    ):
        old = b["metadata"]
        b["metadata"] = {**old, **changes}
        assert restore_complements(QUERY, "demo", reviewed, capped) == capped
        b["metadata"] = old
    b["content"] = a["content"]
    assert restore_complements(QUERY, "demo", reviewed, capped) == capped


def test_timeout_does_not_create_grades_or_accept_a_different_identifier():
    async def unavailable(*args):
        raise TimeoutError

    trace = {}
    query = "What is the timeout for Atlas-17 gateway?"
    row = hit("x", "Atlas-17 gateway timeout is 30 seconds.")
    result = asyncio.run(
        rerank_in_budget(
            unavailable, query, [row], time.perf_counter(), diagnostics=trace
        )
    )
    assert trace["status"] == "timed_out"
    assert result == [row] and "llm_rerank_score" not in row["metadata"]
    proof = local_evidence(query, result)
    assert len(proof) == 1
    assert row["content"][proof[0]["start"] : proof[0]["end"]] == row["content"]
    assert not local_evidence(query.replace("17", "18"), result)
    for metadata in (
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"semantic_rank": 30},
        {"llm_rerank_score": 4},
    ):
        assert not local_evidence(query, [hit("x", row["content"], **metadata)])
    for text in (
        "Next: " + row["content"],
        "Atlas-17 gateway timeout is documented.",
        "Atlas-17 gateway timeout is 30 MB.",
    ):
        assert not local_evidence(query, [hit("x", text)])


def test_quote_coordinates_do_not_survive_abstention():
    query = "Where are Orion logs? How to restart Atlas?"
    rows = [
        hit("x", "Orion logs are stored on disk."),
        hit("y", "Restart Atlas with the launcher."),
    ]
    decision = assess_parts(query, rows, {"status": "weak"})
    assert len(decision["signals"]["part_evidence"]) == 2
    raw = {"query": query, "memories": rows, "answerability": decision}
    compact = compact_search_response(raw)
    assert [row["snippet"] for row in compact["memories"]] == [
        r["content"] for r in rows
    ]
    decision["status"] = "none"
    hidden = apply_abstain(raw, SimpleNamespace(abstain=True))
    assert "part_evidence" not in hidden["answerability"]["signals"]
    assert decision["signals"]["part_evidence"]


@pytest.mark.parametrize(
    "name", ["Lunara", "Prism-tool", "«Орбита»", '"fixture-agent"']
)
def test_names_cannot_be_substituted_by_high_model_grades(name):
    q = f"Как перезапустить службу {name}?"
    rows = [hit("id", "Restart the Atlas service from its dashboard.", grade=10)]
    assert missing_subjects(q, rows)
    assert evaluate(SimpleNamespace(query=q), rows)["status"] == "none"


@pytest.mark.parametrize(
    ("subject", "text"),
    [
        ("Redis-сервера", "Redis server is configured."),
        ("RPC-методов", "Проверка RPC-метода завершена."),
        ("CloudWorker-модуля", "CloudWorker module is installed."),
        ("StartOffline", "The -StartOffline flag enables local mode."),
    ],
)
def test_russian_descriptors_and_option_prefixes_preserve_the_subject(subject, text):
    query = f"Какие настройки у {subject}?"
    assert not missing_subjects(query, [hit("x", text)])
    assert missing_subjects(query, [hit("y", "Unrelated server settings.")])


@pytest.mark.parametrize("subject", ["Redis-Lite", "Redis-42", "Redis-Восток", "«Redis-сервис»"])
def test_literal_compounds_still_require_the_complete_name(subject):
    assert missing_subjects(f"Где настройки {subject}?", [hit("x", "Redis service.")])


@pytest.mark.parametrize(
    ("condition", "text"),
    [
        ("", "Atlas-17 gateway is offline for 8s, Beacon timeout is 30s."),
        (" after database restart", "After database failure, Atlas-17 gateway timeout is 8s."),
    ],
)
def test_local_evidence_binds_the_metric_and_the_whole_condition(condition, text):
    query = f"What is the timeout for Atlas-17 gateway{condition}?"
    assert not local_evidence(query, [hit("x", text)])
    prefix = "After database restart, " if condition else ""
    assert local_evidence(query, [hit("x", prefix + "Atlas-17 gateway timeout is 8s.")])


def test_compact_keeps_two_supported_clauses_in_one_record():
    query = "Where are Orion logs? How to restart Atlas?"
    text = "Orion logs are stored on disk. Restart Atlas with the launcher."
    rows = [hit("x", text)]
    decision = assess_parts(query, rows, {"status": "weak"})
    assert decision["signals"]["parts"]["positions"] == [1, 1]
    raw = {"query": query, "memories": rows, "answerability": decision}
    item = compact_search_response(raw, snippet_chars=len(text))["memories"][0]
    assert item["snippet"] == text and not item["has_more"]
    short = compact_search_response(raw, snippet_chars=32)["memories"][0]
    assert short["snippet"] == "Orion logs are stored on disk." and short["has_more"]


def test_multiple_named_subjects_require_all_names_but_allow_complementary_sources():
    q = "Какая база Atlas хранит состояние сервиса Nova?"
    rows = [hit("x", "Atlas stores the service state.", grade=10)]
    assert missing_subjects(q, rows)
    assert evaluate(SimpleNamespace(query=q), rows)["status"] == "none"
    rows.append(hit("y", "Nova persists state in Atlas."))
    assert not missing_subjects(q, rows)
    assert not missing_subjects("Где логи Atlas и метрики Nova?", [
        hit("x", "Atlas logs are on disk."), hit("y", "Nova metrics are local.")
    ])
