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
        {"status": " PLANNED "},
        {"status": "cancelled"},
        {"status": "unverified"},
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
    row["content"] = (
        row["content"]
        .replace(
            "release completed.", "closed: bounded 30s CLI/benchmark, validator 17/18."
        )
        .replace("checks: validator 17/18", "checks: OK")
    )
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


def report(title, done, fields):
    row = item(title)
    row["content"] = (
        f"atlas hybrid session record:\ntitle: {title}\ndone: {done}\n{fields}"
    )
    return row


def excerpts(rows, query):
    result = recover(rows, query)
    assert result["status"] == "weak"
    sig = result["signals"]
    return [
        rows[ref["position"] - 1]["content"][ref["start"] : ref["end"]]
        for ref in sig.get("local_evidence") or sig["part_evidence"]
    ]


def test_observed_endpoint_status_is_not_a_predicted_error():
    q = "Какой код ответа вернул sync_feed в старом отчёте AX-804?"
    claim = "sync_feed endpoint returned 503."
    row = report("AX-804", "AX-804 closed", "risks/notes: " + claim)
    assert excerpts([row], q) == [claim]
    for bad in (
        "if " + claim,
        "example; " + claim,
        "not " + claim,
        "expected " + claim,
        claim.replace("sync_feed", "fetch_feed"),
        claim + " Maybe.",
    ):
        assert (
            recover([report("AX-804", "AX-804 closed", "risks/notes: " + bad)], q)
            == BASE
        )


def test_boolean_note_needs_explicit_historical_closeout():
    q = "Какое значение live ready_flag на момент закрытия AX-804?"
    row = report("AX-804", "AX-804 completed", "risks/notes: live ready_flag false")
    assert excerpts([row], q) == ["live ready_flag false"]
    assert recover([row]) == BASE
    for marked in (
        "unverified; live ready_flag false",
        "live ready_flag false; only if deployment failed",
        "live ready_flag false; unverified",
    ):
        assert (
            recover(
                [
                    dict(
                        row,
                        content=row["content"].replace("live ready_flag false", marked),
                    )
                ],
                q,
            )
            == BASE
        )
    for wrong in ("not completed", "pending", "planned", "unverified", "not closed"):
        assert (
            recover([dict(row, content=row["content"].replace("completed", wrong))], q)
            == BASE
        )


def test_severity_needs_exact_total_and_reporter():
    q = "Какие уровни серьёзности имели три проблемы зависимостей в отчёте Scanner при закрытии AX-804?"
    claim = "Scanner reports 2 low and 1 critical dependency vulnerabilities"
    row = report("AX-804", "AX-804 closed", "risks/notes: " + claim)
    assert excerpts([row], q) == [claim]
    for before, after in (("три", "две"), ("Scanner", "Checker"), ("AX-804", "AX-805")):
        assert recover([row], q.replace(before, after)) == BASE


def test_pause_counter_and_resume_condition_are_independent():
    q = (
        "Каким был счётчик jobs при паузе после AX-51 и AX-52 и что требовалось "
        "настроить перед продолжением по плану AX-55 v3?"
    )
    counter = "pending=0 failed=0 jobs=12/12"
    gate = "next: Resume only after an operator configures cache storage"
    rows = [
        report("AX-51 AX-52 pause", "AX-51 and AX-52 completed", "checks: " + counter),
        report("AX-55", "AX-55 v3 plan recorded", gate + "; then run a backup"),
    ]
    assert excerpts(rows, q) == [counter, gate]
    assert recover(rows[:1], q) == BASE
    for index, before, after in (
        (0, "pending=0", "pending"),
        (0, "AX-52", "AX-53"),
        (0, "jobs=12/12", "jobs=12/12 jobs=11/12"),
        (0, "jobs=12/12", "jobs=12/12 jobs = 11/12"),
        (0, "AX-51 and AX-52 completed", "AX-51 only, AX-52 postponed"),
        (1, "only after", "before"),
        (1, "configures", "never configures"),
        (1, "v3", "v4"),
        (1, "next:", "checks:"),
    ):
        changed = deepcopy(rows)
        changed[index]["content"] = changed[index]["content"].replace(before, after)
        assert recover(changed, q) == BASE


def test_next_step_keeps_the_label_and_cannot_prove_completion():
    q = "Когда в 4a8d7b2 появился предпросмотр Orion, что запланировали следующим шагом для доступа к данным Orion?"
    step = "next: Implement a read-only Orion data contract."
    row = report("Orion preview", "Commit 4a8d7b2 shipped Orion preview", step)
    assert excerpts([row], q) == [step]
    assert recover([row], q.replace("запланировали", "сделали")) == BASE
    assert recover([row], q.replace("4a8d7b2", "7ab9a21")) == BASE
    assert (
        recover(
            [
                dict(
                    row,
                    content=row["content"].replace(
                        "Orion data contract", "Vega data contract instead of Orion"
                    ),
                )
            ],
            q,
        )
        == BASE
    )
    assert (
        recover(
            [dict(row, content=row["content"].replace("Orion data", "Vega data"))], q
        )
        == BASE
    )


def test_instruction_requires_the_condition_and_subject():
    q = "Что нужно обновить для немедленного появления параметров таксономического поиска в активной схеме шлюза RPC?"
    step = "next: If active RPC gateway schema must expose new parameters immediately, refresh RPC workers"
    row = report("search", "Implemented taxonomy-aware search", step)
    assert excerpts([row], q) == [step]
    for before, after in (
        ("RPC workers", "REST workers"),
        ("RPC workers", "REST gateway"),
        ("RPC workers", "REST parameters"),
        ("RPC workers", "RPC workers; unless production"),
        ("must expose", "must not expose"),
        ("immediately", "later"),
        ("next:", "checks:"),
    ):
        assert (
            recover([dict(row, content=row["content"].replace(before, after))], q)
            == BASE
        )
    assert recover([row], q.replace("нужно обновить", "обновили")) == BASE


def test_retry_note_binds_the_named_worker():
    q = "Почему исполнителю job-run-08-agent-12 пришлось повторить попытку?"
    cause = "Run-08 agent-12 retry after prior transport failure"
    row = report(
        "job-run-08-agent-12", "Completed review", "conversation_notes: " + cause
    )
    assert excerpts([row], q) == [cause]
    for bad in ("agent-13", "another agent-12", "not agent-12"):
        assert (
            recover(
                [dict(row, content=row["content"].replace(" agent-12", " " + bad))], q
            )
            == BASE
        )


def test_scoped_suite_cannot_borrow_a_second_graph():
    q = "Сколько профильных тестов прошло при закрытии AX-733 для meridian?"
    row = report(
        "AX-733",
        "AX-733 closed",
        "checks: meridian graph_abcdef0123; inventory 38; focused 14 passed",
    )
    assert excerpts([row], q) == ["focused 14 passed"]
    for other in (
        "luna graph_12345678",
        "maybe",
        "luna",
        "focused 9 passed",
        "luna 38 tests",
        "luna inventory 38",
    ):
        assert (
            recover(
                [dict(row, content=row["content"].replace("inventory 38", other))], q
            )
            == BASE
        )


def test_baseline_requires_every_plan_item_and_the_requested_project():
    q = "Сколько предложений по соглашениям для meridian уже было принято на момент включения AX-84 и AX-85 в план P72?"
    claim = "meridian baseline graph 15/23, conventions 7 proposals/2 accepted"
    row = report(
        "P72 plan",
        "Plan includes P72.1/AX-84 and P72.2/AX-85; ADR-152 recorded",
        "checks: " + claim,
    )
    assert excerpts([row], q) == [claim]
    for before, after in (
        ("AX-84", "AX-88"),
        ("P72", "P73"),
        ("meridian", "luna"),
        ("2 accepted", "2 planned"),
        ("2 accepted", "2 accepted, luna 2 proposals/1 accepted"),
        ("conventions", "luna conventions"),
        ("2 accepted", "9 accepted"),
    ):
        assert (
            recover([dict(row, content=row["content"].replace(before, after))], q)
            == BASE
        )
