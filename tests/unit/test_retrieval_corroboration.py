"""Regression cases for evidence that should survive a lexical abstention."""

from types import SimpleNamespace
import pytest

from blackholememory.memory_search_compact import apply_abstain, compact_search_response
from blackholememory.retrieval_authority import current_metadata, search_window
from blackholememory.retrieval_confidence import assess_answerability
from blackholememory.retrieval_corroboration import (
    missing_subjects,
    preserve_consensus,
    protect_joint_leader,
)
from blackholememory.retrieval_time import assess_time


def hit(body="Service restart instructions.", score=0.69, **extra):
    return {
        "id": "a",
        "content": body,
        "score": score,
        "metadata": {
            "semantic_rank": 1,
            "lexical_rank": 2,
            "raw_qdrant_score": score,
            "fusion_channels": ["semantic", "lexical"],
            **extra,
        },
    }


def check(q, rows):
    result = assess_answerability(q, rows)
    return apply_abstain(
        {"answerability": result, "memories": rows}, SimpleNamespace(abstain=True)
    )


def test_keep_bilingual_match_as_weak_without_manufacturing_confidence():
    result = check("Как перезапустить службу?", [hit()])
    assert result["memories"]
    status = result["answerability"]
    assert status["reason"] == "corroborated_paraphrase"
    assert status["status"] == "weak"
    assert status["signals"]["language_match"]["expanded"] == 2
    assert status["signals"]["lexical_overlap"] == 0


@pytest.mark.parametrize(
    "meta",
    [
        {"possible_conflict": True},
        {"open_temporal_conflict": True},
        {"no_direct_answer": True},
        {"llm_rerank_score": 1.5},
        {"semantic_rank": 2},
        {"lexical_rank": 8},
        {"retrieval_route": "alias"},
        {"retrieval_route": "lesson"},
    ],
)
def test_rejection_disagreement_or_missing_independent_rank_prevents_rescue(meta):
    assert not check("Как перезапустить службу?", [hit(**meta)])["memories"]


@pytest.mark.parametrize(
    "query,text",
    [
        ("Как восстановить базу данных Redis?", "Database recovery for PostgreSQL."),
        ("Как отключить поиск?", "Search enabled."),
        ("Как восстановить копию service_924?", "Backup recovery for service_925."),
        ("Где журналы сервера?", "Database settings.\nВопросы: Server logs"),
        ("Какие ошибки подключения?", "Error details.\nConnection pool."),
        ("Какой статус проекта?", "Current project status."),
        ("Какие ошибки подключения?", "Connection to another server."),
        ("Как перезапустить службу?", "Do not restart the service."),
    ],
)
def test_no_rescue_for_false_friends_polarity_and_question_appendices(query, text):
    assert not check(query, [hit(text, 0.93)])["memories"]


def test_a_grade_cannot_replace_both_missing_named_subjects():
    response = check(
        "Где хранятся данные Kafka и Cassandra?",
        [hit("Данные хранятся в SQLite.", 0.99, llm_rerank_score=10)],
    )
    assert response["answerability"]["reason"] == "missing_named_subjects"
    assert not response["memories"]


@pytest.mark.parametrize(
    "query",
    [
        "Как в Python проверить sys.executable и os.environ?",
        "How does Python use sys.executable and os.environ on Linux?",
    ],
)
def test_independent_stdlib_names_in_one_assertion_identify_the_language(query):
    row = hit("Linux: inspect sys.executable and os.environ before starting.")
    assert not missing_subjects(query, [row])
    assert check(query, [row])["memories"]


@pytest.mark.parametrize(
    "body",
    [
        "Linux sys.executable",
        "Linux sys.executable and os.environ_backup",
        "Linux sys.executable and other.os.environ",
        "Linux SYS.EXECUTABLE and os.environ",
        "Linux sys.executable\nos.environ",
        "Linux sys.executable. Another platform uses os.environ.",
        "Linux\nQuestions: sys.executable and os.environ?",
        "Linux\nSynonyms: sys.executable and os.environ",
        "Other platform: sys.executable and os.environ",
    ],
)
def test_language_inference_cannot_replace_unverified_names(body):
    query = "How does Python use sys.executable and os.environ on Linux?"
    rows = [hit(body, 0.99, llm_rerank_score=10), hit("os.environ")]
    assert missing_subjects(query, rows)


def test_language_inference_requires_two_modules_and_preserves_quotes():
    rows = [hit("sys.version_info and sys.executable with os.environ")]
    assert missing_subjects(
        "Как в Python получить sys.version_info и sys.executable?", rows
    )
    assert missing_subjects(
        "Как в «Python» получить os.environ и sys.executable?", rows
    )


def test_phase_task_id_in_a_generated_session_title_is_a_complete_reference():
    body = "demo hybrid session record:\r\ntitle: F42-ABC-17-install-test-suite\r\ndone: verified"
    rows = [hit(body), hit("F42.2: approved")]
    assert not missing_subjects("Что проверили в F42-ABC-17 и F42.2?", rows)
    for wrong in (
        "F42-ABC-1",
        "F42-ABC-170",
        "F41-ABC-17",
        "F42-ABD-17",
        "«F42-ABC-17»",
    ):
        assert missing_subjects(f"Что проверили в {wrong} и F42.2?", rows)
    assert missing_subjects("Что проверили в F42-ABC-17 и F42.3?", rows)


@pytest.mark.parametrize(
    "text",
    [
        "title: F42-ABC-17-install-test\ndone: verified",
        "demo hybrid session record:\ndone: F42-ABC-17-install-test",
        "demo hybrid session record:\ntitle: F42-ABC-17-beta\ndone: verified",
        "demo hybrid session record:\ntitle: F42-ABC-17-beta-v2\ndone: verified",
        "demo hybrid session record:\ntitle: F42-ABC-17-install-test\nQuestions: done?",
    ],
)
def test_free_text_or_release_suffix_does_not_prove_the_task_number(text):
    assert missing_subjects("What changed in F42-ABC-17?", [hit(text)])


def test_roadmap_name_is_not_a_resource_setup_instruction():
    query = "Как настроить сервер Orion?"
    for text in ("Roadmap: Orion/IaC", "Orion. Set up another server."):
        assert not check(query, [hit(text, 0.99, llm_rerank_score=10)])["memories"]
    assert check(query, [hit("Настроить сервер Orion можно через панель.")])["memories"]


def test_joint_leader_protected_before_optional_rerank_without_overriding_close_calls():
    preferred = hit(score=0.52, semantic_rank=7, lexical_rank=2)
    leader = hit(score=0.68, lexical_rank=1)
    assert protect_joint_leader([preferred, leader]) == [leader, preferred]
    for other in (hit(score=0.67), hit(score=0.41, lexical_rank=1)):
        rows = [preferred, other]
        assert protect_joint_leader(rows) is rows
    for first in (hit(score=0.65), hit(score=0.71)):
        rows = [first, leader]
        assert protect_joint_leader(rows) is rows
    leader["metadata"]["possible_conflict"] = True
    assert protect_joint_leader([preferred, leader])[0] is preferred


def test_joint_winner_breaks_near_ties_only_for_direct_answers():
    first = hit(semantic_rank=2, lexical_rank=14, llm_rerank_score=9)
    second = hit(lexical_rank=1, llm_rerank_score=8.7)
    assert preserve_consensus([first, second]) == [second, first]
    for grade in (8, 4.6, None):
        second["metadata"]["llm_rerank_score"] = grade
        assert preserve_consensus([first, second]) == [first, second]


def test_runner_up_with_no_channel_support_can_yield_to_joint_evidence():
    first = hit(semantic_rank=1, lexical_rank=14, llm_rerank_score=10)
    second = hit(semantic_rank=12, lexical_rank=11, llm_rerank_score=9)
    joint = hit(semantic_rank=2, lexical_rank=4, llm_rerank_score=4.6)
    assert preserve_consensus([first, second, joint]) == [first, joint, second]


def test_model_can_reorder_but_not_displace_every_two_channel_match():
    rows = [
        hit(semantic_rank=i, lexical_rank=15, llm_rerank_score=10) for i in range(1, 4)
    ]
    joint = hit(semantic_rank=3, lexical_rank=5, llm_rerank_score=4.6)
    ranked = preserve_consensus([*rows, joint])
    assert ranked == [*rows[:2], joint, rows[2]]
    assert preserve_consensus(ranked) is ranked
    for flags in (
        {"llm_rerank_score": 0},
        {"possible_conflict": True},
        {"no_direct_answer": True},
    ):
        guarded = [*rows, hit(**{"llm_rerank_score": 7, **flags})]
        assert preserve_consensus(guarded) is guarded


def test_nearest_competitor_and_not_the_mean_controls_partial_matches():
    query = "Как восстановить локальный сервис после внезапного сбоя?"
    first = hit("Service recovery.", 0.67)
    weak = hit("Unrelated.", 0.24)
    close = hit("Other topic.", 0.66)
    assert not check(query, [first, close, weak, weak])["memories"]
    assert (
        check(query, [first, weak])["answerability"]["reason"]
        == "corroborated_paraphrase"
    )
    assert not check(query, [first])["memories"]


def test_three_translated_terms_can_survive_a_missing_grade_and_lower_word_rank():
    query = "Каким способом оценить точность поиска записей?"
    row = hit("Record retrieval evaluation.", 0.58, lexical_rank=5)
    assert check(query, [row])["answerability"]["reason"] == "corroborated_paraphrase"
    for text in (
        "Record retrieval.",
        "Unrelated.\nСинонимы: Record retrieval evaluation.",
    ):
        assert not check(query, [hit(text, 0.58, lexical_rank=5)])["memories"]
    row["metadata"]["llm_rerank_score"] = 1.5
    assert not check(query, [row])["memories"]


@pytest.mark.parametrize("name", ["ARCHIVE_MODE", "Raven-583", "AmberRiverCloud"])
def test_named_identifier_cannot_be_substituted_by_a_high_grade(name):
    row = hit("Настройка сервера, режим хранения.", 0.99, llm_rerank_score=10)
    query = f"Настройка сервера {name}"
    assert not check(query, [row])["memories"]
    row["content"] += f" Настройка сервера {name}."
    assert check(query, [row])["memories"]


def test_verified_passage_can_recover_a_context_slot_but_not_override_rejection():
    rows = [hit("Cache logs.", lexical_rank=2, llm_rerank_score=9) for _ in range(3)]
    record = hit(
        "Service restart after database failure.",
        lexical_rank=1,
        semantic_rank=6,
        llm_rerank_score=4.6,
    )
    query = "Перезапуск службы после сбоя базы данных"
    assert preserve_consensus([*rows, record], query) == [*rows[:2], record, rows[2]]
    for metadata in ({"llm_rerank_score": 1.5}, {"possible_conflict": True}):
        guarded = {**record, "metadata": {**record["metadata"], **metadata}}
        assert preserve_consensus([*rows, guarded], query) == [*rows, guarded]


def test_ranked_signal_and_words_must_belong_to_same_document():
    assert not check("Как перезапустить службу?", [hit("Noise."), hit(score=0.24)])[
        "memories"
    ]


def test_explicit_compound_does_not_allow_a_different_identifier():
    query = "Утилита restore_data для восстановления основного хранилища"
    assert not check(query, [hit("restore_other recovery", 0.51)])["memories"]
    assert check(query, [hit("restore_data recovery", 0.51)])["memories"]


def test_compound_identifier_regex_is_bounded_for_repeated_separator_input():
    query = "A" + ("0_" * 4000) + "x"
    assert check(query, [hit("unrelated", 0.51)])["memories"] == []


def test_time_evidence_before_pagination_and_never_accepted_from_projection():
    bad = {
        "time_evidence": {
            "intent": "current",
            "basis": "observed_at",
            "at": "2030-01-01T00:00:00Z",
        }
    }
    assert "time_evidence" not in current_metadata({"metadata": bad}, {})

    def record(year):
        return {
            "source_id": str(year),
            "project": "demo",
            "content": f"Gateway service uses version {year}",
            "metadata": {
                "observed_at": f"{year}-01-01T00:00:00Z",
                "observed_at_source": "explicit",
            },
        }

    service = SimpleNamespace(
        repository=SimpleNamespace(open_search_conflicts=lambda *args: set())
    )
    page, total = search_window(
        lambda: service,
        "demo",
        [record(2023), record(2024)],
        0,
        1,
        review=True,
        query="Gateway сейчас",
    )
    assert total == 2 and page[0]["source_id"] == "2024"
    assert (
        compact_search_response({"memories": page})["memories"][0]["time_evidence"][
            "intent"
        ]
        == "current"
    )
    page, total = search_window(
        lambda: service,
        "demo",
        [record(2024), record(2023)],
        0,
        1,
        review=False,
        query="Gateway раньше",
    )
    assert page[0]["source_id"] == "2023" and total == 2
    assert assess_time(SimpleNamespace(query="Gateway раньше"), page)["signals"][
        "time_evidence"
    ]


@pytest.mark.parametrize("body", [
    "TODO: run py_compile with os.devnull.",
    "Can we use py_compile with os.devnull?",
    "Plans:\nUse py_compile with os.devnull.",
])
def test_implicit_language_requires_a_factual_sentence(body):
    assert missing_subjects("Which Python feature uses py_compile with os.devnull?", [hit(body)])


def test_translatable_capitalized_words_are_not_missing_product_names():
    result = check("Где Service Logs?", [hit("Журналы службы.")])
    assert result["answerability"]["reason"] == "corroborated_paraphrase"


def test_date_alone_cannot_confirm_answer_and_missing_version_overrides_grade():
    row = hit("Gateway v1.2.3 on 2025-03-01", 0.99, llm_rerank_score=10)
    assert (
        assess_time(SimpleNamespace(query="2025-03-01"), [row])["status"] != "confident"
    )
    assert (
        assess_time(SimpleNamespace(query="Gateway v1.2.4"), [row])["reason"]
        == "version_not_found"
    )
