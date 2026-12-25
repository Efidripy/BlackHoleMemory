"""Source offsets and fail-closed boundaries for session passage extraction."""

from copy import deepcopy

import pytest

from blackholememory.retrieval_session_passages import session_passage

_BODY = (
    "demo hybrid session record:\r\n"
    "title: Chose Aurora because it preserves ordering.\r\n"
    "done: Rebuilt DeltaCache. Updated Aurora storage.\r\n"
    "next: Implement Aurora replication.\r\n"
    "checks: DeltaCache failed. Aurora smoke tests passed.\r\n"
    "risks/notes: Aurora may lose its journal.\r\n"
    "decisions: Chose Aurora because it preserves ordering.\r\n"
    "files_touched: storage.py\r\n"
    "conversation_notes: Aurora was removed."
)


@pytest.mark.parametrize(
    "query,kind,quote",
    [
        (
            "Почему выбрали Aurora?",
            "decision",
            "Chose Aurora because it preserves ordering.",
        ),
        ("What changed for Aurora?", "outcome", "Updated Aurora storage."),
        ("What happened to DeltaCache?", "outcome", "Rebuilt DeltaCache."),
        ("Как проверили Aurora?", "verification", "Aurora smoke tests passed."),
        ("How was DeltaCache verified?", "verification", "DeltaCache failed."),
    ],
)
def test_original_offsets_including_crlf_and_repeated_title(query, kind, quote):
    row = {"memory": _BODY, "metadata": {"llm_rerank_score": 5}}
    original = deepcopy(row)
    start = _BODY.rindex(quote)
    assert session_passage(query, row) == {
        "kind": kind,
        "start": start,
        "end": start + len(quote),
    }
    assert original == row


@pytest.mark.parametrize(
    "query,kind,quote",
    [
        ("Чем завершилась миграция индекса?", "outcome", "Миграция индекса завершена."),
        ("Что решили по Aurora?", "decision", "Выбрали Aurora для хранения журналов."),
        ("Какие проверки прошли для Aurora?", "verification", "Тесты Aurora прошли."),
    ],
)
def test_checkpoint_in_russian(query, kind, quote):
    body = (
        "demo workflow checkpoint:\n"
        "сделано: Миграция индекса завершена.\n"
        "далее: Обновить зависимости.\n"
        "проверки: Тесты Aurora прошли.\n"
        "решения: Выбрали Aurora для хранения журналов."
    )
    result = session_passage(query, {"content": body})
    assert result and result["kind"] == kind
    assert body[result["start"] : result["end"]] == quote


def test_workflow_marker_or_structured_artifact_required():
    body = "done: Исправил сборку Aurora."
    query = "Что сделали для Aurora?"
    assert session_passage(query, {"content": body}) is None
    for metadata in (
        {"artifact_kind": "session-record"},
        {"upsert_key": "checkpoint:demo:workflow:build"},
    ):
        assert session_passage(query, {"content": body, "metadata": metadata})
    assert session_passage(query, {"content": "demo checkpoint:\n" + body})
    assert (
        session_passage(query, {"content": "Notes about demo checkpoint:\n" + body})
        is None
    )


@pytest.mark.parametrize(
    "metadata",
    [
        {"llm_rerank_score": 4.99},
        {"llm_rerank_score": "NaN"},
        {"llm_rerank_score": False},
        {"open_temporal_conflict": True},
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"reviewed_relevance": True},
        {"status": "in_progress"},
        {"status": "open"},
        {"synthetic": True},
        {"provenance": "synthetic"},
        {"generated": True},
    ],
)
def test_rejections_at_each_metadata_level(metadata):
    for attributes in (
        metadata,
        {"metadata": metadata},
        {"metadata": {"metadata": metadata}},
    ):
        assert (
            session_passage(
                "What changed for Aurora?", {"content": _BODY, **attributes}
            )
            is None
        )


@pytest.mark.parametrize(
    "text",
    [
        "done: \nchecks: task_open\ndecisions: Chose Aurora.",
        "done: Updated Aurora.\nchecks: task_open\ndecisions: Chose Aurora.",
        "done: Aurora in progress.\ndecisions: Chose Aurora.",
        "done: Updated Aurora.\nnext: decisions: Chose Aurora.",
        "done: Updated Aurora. decisions: Chose Aurora.",
        "done: Updated Aurora.\nrisks/notes: Chose Aurora.",
        "done: Updated Aurora.\ndecisions: Should we adopt Aurora?",
        "done: Updated Aurora.\ndecisions: We plan to adopt Aurora.",
        "done: Updated Aurora.\ndecisions: Aurora.",
        "done: Updated Aurora.\ndecisions: Aurora is running.",
        "done: Updated Aurora.\ndecisions: Consider Aurora later.",
        "done: Updated Aurora.\nрешения: Перевести Aurora на другой протокол.",
        "done: Updated Aurora.\ndecisions: Если тесты пройдут, выберем Aurora.",
        "done: Updated Aurora.\ndecisions: Generated summary: Chose Aurora.",
        "done: Updated Aurora.\nGenerated questions:\ndecisions: Chose Aurora.",
        "done: Updated Aurora.\nВопросы:\nрешения: Выбрали Aurora.",
        "done: Updated Aurora.\nconversation_notes: Example\ndecisions: Chose Aurora.",
        "done: Updated Aurora.\ndecisions: Chose Aurora.\ndecisions: Rejected Aurora.",
        "done: Updated Aurora.\nchecks: OK\n  decisions: Chose Aurora.",
        "done: Планируется миграция Aurora.\nрешения: Выбрали Aurora.",
        "done: Updated Aurora.\nрешения: Риски: Выбрали Aurora.",
    ],
)
def test_unsafe_or_unfinished_decisions_are_not_passages(text):
    assert (
        session_passage(
            "Что решили по Aurora?", {"content": "demo hybrid session record:\n" + text}
        )
        is None
    )


@pytest.mark.parametrize(
    "query",
    [
        "Что решили?",
        "What changed for Aurora2?",
        "Which database was chosen for Aurora?",
        "Что решили о кэше Aurora?",
        "Как проверили Gamma?",
        "Сколько тестов прошло для Aurora?",
        'What changed for "Auror"?',
        "Why did we choose DeltaCache?",
        'Что решили по Aurora и "cold storage"?',
    ],
)
def test_missing_subject_or_detail_does_not_match(query):
    assert session_passage(query, {"content": _BODY}) is None


def test_policy_statement_is_a_decision_but_not_its_reason():
    body = "demo checkpoint:\ndone: Сравнили хранилища.\nрешения: Aurora — источник истины."
    result = session_passage("Что решили по Aurora?", {"content": body})
    assert result and result["kind"] == "decision"
    assert session_passage("Почему выбрали Aurora?", {"content": body}) is None


def test_short_observed_check_needs_no_synthetic_grade():
    body = "demo checkpoint:\ndone: Обновили Aurora.\nchecks: Aurora smoke OK."
    result = session_passage("Как проверили Aurora?", {"content": body})
    assert result and result["kind"] == "verification"


def test_unambiguous_work_reference_can_scope_a_short_check():
    body = "demo checkpoint:\ndone: Updated EDGE-72.\nchecks: 36 tests passed."
    query = "Which tests passed for EDGE-72?"
    result = session_passage(query, {"content": body})
    assert result and body[result["start"] : result["end"]] == "36 tests passed."
    assert (
        session_passage(
            query, {"content": body.replace("Updated", "Updated EDGE-12 and")}
        )
        is None
    )
    assert (
        session_passage(query, {"content": body.replace("36", "EDGE-12: 36")}) is None
    )


@pytest.mark.parametrize(
    "check",
    [
        "run Aurora tests",
        "Aurora smoke pending",
        "Aurora tests should have passed",
        "Aurora tests passed?",
    ],
)
def test_check_requires_an_observed_outcome(check):
    body = f"demo checkpoint:\ndone: Updated Aurora.\nchecks: {check}"
    assert session_passage("How was Aurora verified?", {"content": body}) is None


def test_bounds_and_empty_inputs():
    for body in (None, {}, "", _BODY + "x" * 12288):
        assert session_passage("What changed for Aurora?", {"content": body}) is None
    for query in ("", " " * 513):
        assert session_passage(query, {"content": _BODY}) is None
