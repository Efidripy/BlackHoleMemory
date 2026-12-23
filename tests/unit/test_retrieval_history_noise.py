from copy import deepcopy

import pytest

from blackholememory.retrieval_history_noise import knowledge_first


def test_noise_demoted_stably_without_mutation_or_loss():
    records = [
        {"id": "n1", "content": "heartbeat: ok"},
        {
            "id": "k1",
            "event_role": "decision",
            "content": "Decision: keep SQLite as the authoritative source.",
        },
        {"id": "n2", "content": "status: running"},
        {
            "id": "k2",
            "memory_type": "fact",
            "content": "The original source is maintained in the project archive.",
        },
    ]
    before = deepcopy(records)
    result = knowledge_first("What was decided historically?", records)
    assert [r["id"] for r in result] == ["k1", "k2", "n1", "n2"]
    assert records == before
    assert {id(r) for r in result} == {id(r) for r in records}


def test_session_decisions_are_knowledge_and_empty_session_is_noise():
    empty = {"metadata": {"artifact_kind": "session-record"}}
    decision = {
        "metadata": {"artifact_kind": "session-record"},
        "content": "Решение: сохранить прежний порядок миграции.",
    }
    assert knowledge_first("Что решили раньше?", [empty, decision]) == [decision, empty]


@pytest.mark.parametrize(
    "query",
    [
        "show logs",
        "история логов",
        "какой был статус сервиса",
        "telemetry history",
        "healthcheck results",
    ],
)
def test_explicit_operational_query_preserves_order(query):
    records = [
        {"content": "heartbeat: ok"},
        {"content": "Decision: change the retention policy."},
    ]
    assert knowledge_first(query, records) == records


def test_no_reordering_without_clear_knowledge():
    records = [
        {"content": "heartbeat: ok"},
        {"content": "unclear"},
        {"content": "status: running"},
    ]
    assert knowledge_first("история проекта", records) == records


def test_tail_never_promoted_and_noise_at_tail_untouched():
    records = [{"content": "heartbeat: ok"}] * 6 + [
        {"content": "Decision: a historical architecture choice."}
    ]
    assert knowledge_first("history", records) == records


def test_meaningful_log_is_not_discarded_or_demoted():
    log = {
        "event_role": "trace",
        "content": "Log: migration failed because schema was missing; decision was to restore the previous version.",
    }
    noise = {"content": "telemetry: ok"}
    assert knowledge_first("что решили", [noise, log]) == [log, noise]


def test_noise_classification_does_not_depend_on_role_alone():
    record = {
        "event_role": "trace",
        "content": "An unclassified historical account with details of events.",
    }
    knowledge = {"content": "Decision: retain the existing strategy."}
    assert knowledge_first("history", [record, knowledge]) == [record, knowledge]
