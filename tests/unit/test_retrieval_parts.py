import copy
import json

import pytest

from blackholememory.retrieval_parts import assess_parts, rank_parts, split_parts

QUERY = "Как перезапустить службу Atlas и где хранятся журналы Beacon?"
FIRST = "Restart the Atlas service with the launcher."
SECOND = "Beacon logs are stored on disk."
BASE = {
    "status": "confident",
    "reason": "strong_top_match",
    "signals": {"top_score": 0.9},
}


def hit(body, project="A", **flags):
    return {"memory": body, "metadata": {"project": project, **flags}}


@pytest.mark.parametrize(
    "query,expected",
    [
        (QUERY, ["Как перезапустить службу Atlas", "где хранятся журналы Beacon"]),
        (
            "Когда упал сервис, а как восстановить БД?",
            ["Когда упал сервис", "как восстановить БД"],
        ),
        (
            "Why restart Atlas? And where are Beacon logs?",
            ["Why restart Atlas", "where are Beacon logs"],
        ),
        ("Where are logs, and how to restart?", ["Where are logs", "how to restart"]),
        ("Cache timeout; database port", ["Cache timeout", "database port"]),
    ],
)
def test_independent_parts(query, expected):
    assert split_parts(query) == expected


@pytest.mark.parametrize(
    "query",
    [
        "",
        "Кто?",
        "Какие порты у Atlas и Beacon?",
        "Compare A and B",
        "Cache? Cache?",
        "Что и как?",
        "x " * 600 + QUERY,
        ";".join("abcdefg"),
    ],
)
def test_unbounded_or_ambiguous(query):
    assert split_parts(query) == []
    rows = [hit(FIRST), hit(FIRST), hit(SECOND)]
    assert rank_parts(query, rows) == rows
    assert assess_parts(query, rows, BASE) == BASE


def test_stable_greedy_selection_and_bilingual_coverage():
    query = QUERY + " How to restore Orion database?"
    rows = [
        hit(FIRST),
        hit(FIRST),
        hit(FIRST),
        hit(SECOND),
        hit("Восстановление БД Orion."),
    ]
    before = copy.deepcopy(rows)
    ranked = rank_parts(query, rows)
    assert rows == before
    assert [id(row) for row in ranked] == [id(rows[i]) for i in [0, 3, 4, 1, 2]]
    assert rank_parts(query, ranked) == ranked
    result = assess_parts(query, ranked[:3], BASE)
    assert result["signals"]["parts"] == {
        "total": 3,
        "covered": 3,
        "status": "complete",
        "positions": [1, 2, 3],
    }
    assert result["status"] == "confident"
    assert result["signals"]["top_score"] == 0.9
    assert "parts" not in BASE["signals"]


@pytest.mark.parametrize(
    "bad",
    [
        hit(SECOND, project="B"),
        {"project": "B", "content": SECOND},
        hit(SECOND, possible_conflict=True),
        hit(SECOND, open_temporal_conflict=True),
        hit(SECOND, no_direct_answer=True),
        {"project": "A", "content": SECOND, "possible_conflict": True},
        hit("Other\nQuestions: " + SECOND),
        hit("Other\nВопросы: " + SECOND + "\nВопросы: More"),
        hit("Other\nСинонимы: " + SECOND),
        hit("Beacon logs are not stored on disk."),
        hit("Atlas logs are stored on disk."),
    ],
)
def test_untrusted_or_unrelated_sources(bad):
    rows = [hit(FIRST), hit(FIRST), hit(FIRST), bad]
    assert rank_parts(QUERY, rows) == rows
    result = assess_parts(QUERY, rows, BASE)
    assert result["status"] == "weak"
    assert result["signals"]["parts"] == {
        "total": 2,
        "covered": 1,
        "status": "partial",
        "positions": [1, None],
    }
    assert "Beacon" not in json.dumps(result)


def test_other_project_positions_are_fixed():
    rows = [hit(FIRST), hit(SECOND, "B"), hit(FIRST), hit(SECOND)]
    assert rank_parts(QUERY, rows) == [rows[0], rows[1], rows[3], rows[2]]


def test_common_terms_alone_cannot_cover_distinct_actions():
    query = "Как проверить базу данных Atlas и как восстановить базу данных Atlas?"
    rows = [hit("Check Atlas database. Restore Orion database.")]
    result = assess_parts(query, rows, BASE)
    assert result["signals"]["parts"]["positions"] == [1, None]


def test_url_parameters_are_not_questions():
    assert split_parts("Where is https://example.org/items?sort=asc stored?") == []


@pytest.mark.parametrize("status", ["none", "weak"])
def test_never_upgrades_even_if_one_source_covers_everything(status):
    base = {"status": status, "reason": "prior_reason"}
    result = assess_parts(QUERY, [hit(FIRST + " " + SECOND)], base)
    assert result["signals"]["parts"]["positions"] == [1, 1]
    assert result["status"] == status and result["reason"] == "prior_reason"
    assert assess_parts(QUERY, [], base)["signals"]["parts"]["status"] == "unsupported"


def test_a_limit_question_requires_a_value_in_the_statement():
    query = "Какой лимит сохранения снимков задаёт политика основного хранилища? Где журналы Beacon?"
    row = hit("The storage snapshot retention policy describes nightly maintenance.")
    assert assess_parts(query, [row], BASE)["signals"]["parts"]["covered"] == 0
    row = hit("The storage snapshot policy sets a maximum of 20 snapshots.")
    assert assess_parts(query, [row], BASE)["signals"]["parts"]["covered"] == 1


def test_heading_or_question_echo_is_not_confirmation():
    row = {**hit("Other facts."), "title": FIRST}
    echo = hit("How do I restart the Atlas service?")
    assert assess_parts(QUERY, [row, echo], BASE)["signals"]["parts"]["covered"] == 0


@pytest.mark.parametrize("grade", [1.5, 4.6, "invalid", float("nan")])
def test_model_rejected_clause_cannot_confirm_coverage(grade):
    row = hit(SECOND, llm_rerank_score=grade)
    result = assess_parts(QUERY, [hit(FIRST), row], BASE)
    assert result["signals"]["parts"]["positions"] == [1, None]


def test_translated_topic_can_locate_missing_quantity_without_claiming_an_answer():
    query = (
        "Какой лимит снимков задаёт политика основного хранилища? Где журналы Beacon?"
    )
    row = hit("The storage snapshot policy describes nightly maintenance.")
    parts = assess_parts(query, [row], BASE)["signals"]["parts"]
    assert parts["covered"] == 0 and parts["candidate_positions"] == [1, None]
    row = hit("Aliases: The storage snapshot policy describes nightly maintenance.")
    assert (
        "candidate_positions"
        not in assess_parts(query, [row], BASE)["signals"]["parts"]
    )


@pytest.mark.parametrize(
    "body,expected",
    [
        ("Release v4.1.0 shipped. The launcher now has 910 lines.", True),
        ("Release v4.1.0 shipped. The launcher now has 910 bytes.", False),
        ("Release v4.0.0 shipped. The launcher now has 910 lines.", False),
        (
            "Release v4.1.0 shipped. The launcher changed, the worker has 910 lines.",
            False,
        ),
        ("Release v4.1.0 shipped. The launcher does not have 910 lines.", False),
        ("Release v4.1.0 shipped. In v4.0.0 the launcher had 910 lines.", False),
        ("Release v4.1.0 shipped.\nQuestions: The launcher now has 910 lines.", False),
    ],
)
def test_version_scoped_measurement(body, expected):
    from blackholememory.retrieval_parts import _passage, release_size

    part = "Сколько строк осталось в лаунчере к выпуску 4.1.0?"
    assert release_size(part, _passage(hit(body))) is expected


def test_citations_are_exact_unicode_slices_in_visible_records():
    first = "Questions: 🧭 Где найти ответ?\r\n  # " + FIRST + "\r\n  " + FIRST
    second = "Примечание 🧭.\r\n  " + SECOND + "\nSynonyms: " + FIRST
    rows = [hit(second), {"project": "A", "content": first, "memory": SECOND}]
    result = assess_parts(QUERY, rows, BASE)
    assert result["signals"]["part_evidence"] == [
        {"part": 1, "position": 2, "start": first.rindex(FIRST), "end": len(first)},
        {
            "part": 2,
            "position": 1,
            "start": second.index(SECOND),
            "end": second.index(SECOND) + len(SECOND),
        },
    ]
    assert FIRST not in json.dumps(result)


def test_same_source_can_supply_two_separate_citations():
    text = FIRST + "  " + SECOND
    signals = assess_parts(QUERY, [hit(text)], BASE)["signals"]
    assert signals["parts"]["positions"] == [1, 1]
    assert [text[c["start"] : c["end"]] for c in signals["part_evidence"]] == [
        FIRST,
        SECOND,
    ]


@pytest.mark.parametrize(
    "prefix",
    [
        "Next: ",
        "TODO:\n- ",
        "## Plan\n",
        "Proposal: ",
        "План: ",
        "Предложение: ",
        "Предлагается ",
        "We plan to ",
        "Checks: ",
        "Intent: ",
        "Scope: ",
        "Запрос: ",
        "Metadata: ",
        "Status: ",
        "# ",
        "Title: ",
        "Questions: ",
        "Synonyms: ",
        "Tags: ",
        "Заголовок: ",
    ],
)
def test_non_facts_never_supply_citations(prefix):
    signals = assess_parts(QUERY, [hit(prefix + FIRST)], BASE)["signals"]
    assert signals["part_evidence"] == []
    assert signals["parts"]["covered"] == 0


def test_repeated_todo_and_done_are_not_interchangeable():
    text = "Next: " + FIRST + "\nDone: " + FIRST
    signals = assess_parts(QUERY, [hit(text)], BASE)["signals"]
    assert signals["part_evidence"] == [
        {"part": 1, "position": 1, "start": text.index("Done:"), "end": len(text)}
    ]


def test_context_does_not_get_a_citation():
    query = "Зачем в AL-83 изменили работу драйверов? Где хранятся журналы Beacon?"
    signals = assess_parts(
        query,
        [hit("AL-83: the driver lifecycle is now serialized."), hit(SECOND)],
        BASE,
    )["signals"]
    assert signals["parts"]["candidate_positions"] == [1, 2]
    assert signals["part_evidence"] == [
        {"part": 2, "position": 2, "start": 0, "end": len(SECOND)}
    ]


@pytest.mark.parametrize(
    "row",
    [
        hit("AL-86 listens on port 5000."),
        hit("AL-8 listens on port 5000.", project="B"),
        hit("AL-8 listens on port 5000.", possible_conflict=True),
        hit("AL-8 does not listen on port 5000."),
        hit("AL-8 listens on port 5000?"),
        hit("AL-8 port is documented."),
        hit("AL-8 listens on port 70000."),
        hit("AL-8 is offline, AL-9 listens on port 5000."),
        hit("AL-8 or AL-9 listens on port 5000."),
        hit("AL-8 listens on port 5000 or port 5001."),
    ],
)
def test_numeric_identifier_is_not_a_measurement(row):
    query = "На каком порту слушает служба AL-8? Где хранятся журналы Beacon?"
    result = assess_parts(query, [hit(SECOND), row], BASE)
    assert result["signals"]["parts"]["positions"] == [None, 1]
    assert [c["part"] for c in result["signals"]["part_evidence"]] == [2]


def test_exact_identifier_and_port_can_support_a_terse_bilingual_answer():
    query = "На каком порту слушает служба AL-8? Где хранятся журналы Beacon?"
    signals = assess_parts(
        query, [hit("AL-8 listens on port 5000."), hit(SECOND)], BASE
    )["signals"]
    assert signals["parts"]["positions"] == [1, 2]
    assert len(signals["part_evidence"]) == 2


def test_release_citation_includes_scope_and_measured_value():
    query = "Сколько строк осталось в лаунчере к выпуску 4.1.0? Где журналы Beacon?"
    measurement = "Release v4.1.0 shipped. The launcher now has 910 lines."
    text = "# Notes\n" + measurement + " Irrelevant."
    signals = assess_parts(query, [hit(text)], BASE)["signals"]
    assert signals["part_evidence"] == [
        {"part": 1, "position": 1, "start": 8, "end": 8 + len(measurement)}
    ]
    text = "Release v4.1.0 shipped.\nNext: The launcher now has 910 lines."
    assert assess_parts(query, [hit(text)], BASE)["signals"]["part_evidence"] == []


def test_abbreviated_results_still_require_the_exact_source_text():
    rows = [hit("Unrelated."), hit(FIRST), hit(SECOND)]
    ranked = rank_parts(QUERY, rows)
    signals = assess_parts(QUERY, ranked[:2], BASE)["signals"]
    assert signals["parts"]["positions"] == [2, None]
    assert signals["part_evidence"] == [
        {"part": 1, "position": 2, "start": 0, "end": len(FIRST)}
    ]
    assert assess_parts(QUERY, [], BASE)["signals"]["part_evidence"] == []


@pytest.mark.parametrize("label", ["Checks", "Проверки", "Validation"])
def test_completed_checks_keep_local_offsets_and_ignore_following_todos(label):
    query = "Сколько тестов прошло у Atlas? How many tests passed for Beacon?"
    first = "Atlas tests 17 passed"
    second = "Beacon tests 22 passed."
    text = f"Next: run tests.\r\n{label}: {first}; {second}\nOther tests 11 passed."
    signals = assess_parts(query, [hit(text)], BASE)["signals"]
    assert signals["parts"]["positions"] == [1, 1]
    assert [text[c["start"] : c["end"]] for c in signals["part_evidence"]] == [
        first,
        second,
    ]


@pytest.mark.parametrize(
    "line",
    [
        "Checks: Atlas tests should pass.",
        "Checks: Atlas tests expected 17 passed.",
        "Checks: Atlas tests 17 passed if enabled.",
        "Checks: Atlas tests 17 failed.",
        "Checks: Atlas tests, Beacon tests 17 passed.",
        "Checks: Atlas tests; Beacon tests 17 passed.",
        "Checks: Atlas tests 17 passed?",
        "Checks: Atlas tests pending.\nAtlas tests 17 passed.",
        "Проверки: Планируется 17 тестов Atlas.",
        "Next: Atlas tests 17 passed.",
    ],
)
def test_non_results_do_not_confirm_a_count(line):
    query = "Сколько тестов прошло у Atlas? Где журналы Orion?"
    assert not assess_parts(query, [hit(line)], BASE)["signals"]["part_evidence"]


def test_clipped_checkpoint_subject_yields_to_the_complete_fact():
    sentence = "The Atlas service stores logs in the secure maintenance directory."
    text = "2024-01-01 Example: " + sentence[:44] + "\r\ndone: " + sentence
    result = assess_parts(
        "Where are Atlas service logs stored? Where is Orion?", [hit(text)], BASE
    )
    span = result["signals"]["part_evidence"][0]
    assert text[span["start"] : span["end"]] == "done: " + sentence


def test_bilingual_technical_terms_require_the_right_named_subject():
    query = "Где хранится отчет об истории Vega? Где манифест пакета Nova?"
    rows = [
        hit("Vega history report stored on disk."),
        hit("Nova package manifest in root."),
    ]
    assert assess_parts(query, rows, BASE)["signals"]["parts"]["positions"] == [1, 2]
    rows[1] = hit("Atlas package manifest in root.")
    assert assess_parts(query, rows, BASE)["signals"]["parts"]["positions"] == [1, None]
