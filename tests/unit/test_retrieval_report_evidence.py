from copy import deepcopy
from types import SimpleNamespace
import pytest
from blackholememory.retrieval_report_evidence import recover_report

BASE = {"reason": "low_query_coverage", "status": "none", "signals": {}}
QUERY = "Каким оставалось значение загрузчика ready_flag в AX-804?"
READING = "loader ready_flag false"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("BHM_LLM_RERANK", "0")


def item(key="AX-804", claim="live ready_flag false", **meta):
    return {
        "id": key,
        "project": "atlas",
        "content": f"atlas hybrid session record:\ntitle: {key} release\ndone: {key} release completed.\nchecks: {claim}",
        "metadata": meta,
    }


def recover(rows, q="Какое значение live ready_flag в AX-804?", **filters):
    return recover_report(SimpleNamespace(query=q, **filters), rows, deepcopy(BASE))


def test_exact_proof_in_extended_visible_window():
    rows = [item("BB-19")] * 5 + [item()]
    original = deepcopy(rows)
    result = recover(rows)
    assert rows == original
    assert result["status"] == "weak"
    sig = result["signals"]
    assert sig["evidence_window"] == dict(size=6, missing_parts=[], complete=True)
    (ref,) = sig["local_evidence"]
    assert ref["position"] == 6
    assert rows[5]["content"][ref["start"] : ref["end"]] == "live ready_flag false"
    assert recover([item("BB-19")] * 7 + [item()]) == BASE


@pytest.mark.parametrize(
    "meta",
    [
        {"possible_conflict": True},
        {"open_temporal_conflict": True},
        {"no_direct_answer": True},
        {"reviewed_relevance": True},
        {"llm_rerank_score": 1},
        {"llm_rerank_score": 10},
        {"lifecycle": "archived"},
        {"observed_at": "2999-01-01T00:00:00Z"},
        {"project": "another"},
        {"status": "running"},
        {"provenance": "synthetic"},
    ],
)
def test_veto(meta):
    assert recover([item(**meta)]) == BASE


@pytest.mark.parametrize(
    "claim",
    [
        "live ready_flag",
        "live other_flag false",
        "BX-20 live ready_flag false",
        "live ready_flag false?",
        "if live ready_flag false",
        "example live ready_flag false",
        "not live ready_flag false",
        "live ready_flag true; live ready_flag false",
        "no status\nQuestions: foo?\nchecks: live ready_flag false",
        "no status\nnext: live ready_flag false",
    ],
)
def test_no_reading_or_invalid_evidence(claim):
    assert recover([item(claim=claim)]) == BASE


def test_no_unrelated_properties_or_mixed_owners():
    assert (
        recover([item()], "Какое значение live ready_flag у хранилища в AX-804?")
        == BASE
    )
    assert recover([item("AX-804 and AX-805")]) == BASE
    assert recover([item(), item(claim="live ready_flag true")]) == BASE
    assert recover([item(), item()])["status"] == "weak"
    assert recover([item()], offset=1) == BASE
    assert recover([item()], as_of="2025-01-01") == BASE


def test_model_response_or_unfinished_model_cannot_trigger_recovery(monkeypatch):
    assert recover([item(), item("AA-98", llm_rerank_score=3)]) == BASE
    monkeypatch.setenv("BHM_LLM_RERANK", "1")
    assert recover([item()]) == BASE


def test_distinct_clauses_need_distinct_local_proofs():
    q = "Какое значение live ready_flag в AX-804 и какое значение live active_flag в BX-312?"
    rows = [item(), item("BX-312", "live active_flag true")]
    sig = recover(rows, q)["signals"]
    assert sig["parts"]["positions"] == [1, 2]
    assert len(sig["part_evidence"]) == 2
    assert recover(rows[:1], q) == BASE
    assert recover([item(claim="live active_flag true"), item("BX-312")], q) == BASE


def test_exact_passed_count_needs_the_requested_suite():
    q = "Сколько тестов интерфейса и сессий прошло в AX-804?"
    row = item(claim="UI/session 83 passed; API 9 passed")
    row["content"] = row["content"].replace("release completed", "tests completed")
    sig = recover([row], q)["signals"]
    (ref,) = sig["local_evidence"]
    assert row["content"][ref["start"] : ref["end"]] == "UI/session 83 passed"
    row["content"] = row["content"].replace(
        "UI/session 83 passed", "UI/session 83 skipped"
    )
    assert recover([row], q) == BASE


def test_count_bound_to_a_named_queue():
    q = "Сколько записей содержала очередь Atlas в AX-804?"
    assert recover([item(claim="Atlas queue (72 records)")], q)["status"] == "weak"
    assert recover([item(claim="Atlas queue; Iris queue (72 records)")], q) == BASE
    assert recover([item(claim="Atlas queue 72 warnings")], q) == BASE


@pytest.mark.parametrize(
    "query,done,claim",
    [
        (
            "Какое значение live ready_flag в AX-804?",
            "live deployment",
            "staging ready_flag false",
        ),
        (
            "Какое значение live ready_flag в AX-804?",
            "live deployment",
            "live ready_flag false, live ready_flag true",
        ),
        (
            "Какое значение live ready_flag в AX-804 до слияния?",
            "live deployment",
            "live ready_flag false after merge",
        ),
        (
            "Сколько записей содержала очередь Atlas в AX-804?",
            "Atlas queue",
            "Atlas queue, Iris queue (43 records)",
        ),
        (
            "Сколько записей содержала очередь Atlas в AX-804?",
            "Atlas queue",
            "Atlas queue (43 records): counts invalid",
        ),
        (
            "Сколько тестов интерфейса и сессий прошло в AX-804?",
            "tests completed",
            "UI/session 83 skipped and API 4 passed",
        ),
        (
            "Which version of Orion plugin was installed in AX-804?",
            "Orion plugin installed",
            "Orion plugin removed and Atlas 3.9.4 installed",
        ),
        ("Какая задержка p95 в AX-804?", "p95 measured", "p95 unavailable, p50 7ms"),
        ("Какая задержка p95 в AX-804?", "p95 measured", "p50 7ms"),
    ],
)
def test_other_metric_or_condition_is_not_a_reading(query, done, claim):
    row = item(claim=claim)
    row["content"] = row["content"].replace("release completed", done)
    assert recover([row], query) == BASE


@pytest.mark.parametrize(
    "field",
    ["next", "далее", "risks/notes", "conversation_notes", "questions", "синонимы"],
)
def test_non_evidence_sections_cannot_supply_a_fact(field):
    assert (
        recover([item(claim=f"smoke passed\n{field}: live ready_flag false")]) == BASE
    )


@pytest.mark.parametrize(
    "state", ["unknown", "cancelled", "planned", "unverified", "pending", "invalid"]
)
def test_bad_work_status_blocks_a_reading(state):
    row = item()
    row["content"] = row["content"].replace("release completed", state)
    assert recover([row]) == BASE


def test_explicit_project_binding():
    assert recover([item()], project="different") == BASE


def test_result_after_completed_change():
    question = "Какой результат показал валидатор AX-804 после ограничения времени CLI и бенчмарка?"
    row = item(claim="validator 17/18")
    row["content"] = row["content"].replace(
        "release completed.", "closed: bounded 30s CLI/benchmark, validator 17/18."
    ).replace("checks: validator 17/18", "checks: OK")
    assert recover([row], question)["status"] == "weak"
    for old, new in [
        ("bounded", "planned to bound"),
        ("bounded", "not bounded"),
        ("benchmark", "other"),
        ("validator", "previously validator"),
        ("bounded", "if bounded"),
    ]:
        other = dict(row, content=row["content"].replace(old, new))
        assert recover([other], question) == BASE


def test_pre_change_checks_do_not_prove_a_result_afterwards():
    row = item(claim="baseline validator 17/18")
    row["content"] = row["content"].replace(
        "release completed.", "closed: bounded 30s CLI/benchmark."
    )
    q = "Какой результат показал валидатор AX-804 после ограничения времени CLI и бенчмарка?"
    assert recover([row], q) == BASE
