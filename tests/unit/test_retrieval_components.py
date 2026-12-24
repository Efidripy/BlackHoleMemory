"""Synthetic selection and preservation tests, independent of stored memories."""

from copy import deepcopy

import pytest

from blackholememory.retrieval_components import prefer_components


def _row(body: str, project: str = "lab", **meta) -> dict:
    return {"memory": body, "score": 0.41, "metadata": {"project": project, **meta}}


@pytest.mark.parametrize(
    ("query", "neighbor", "answer"),
    [
        (
            "Как работает отдельная панель управления?",
            "The launcher opens its embedded control panel.",
            "The standalone control panel reads the device log.",
        ),
        (
            "What does the standalone control panel do?",
            "Лаунчер открывает панель управления.",
            "Отдельная панель управления выводит журнал.",
        ),
        (
            "Как установить хук?",
            "Setup hook tests passed yesterday.",
            "The installer registers the hook on login.",
        ),
        (
            "Hook tests",
            "The installer adds a hook.",
            "Тесты хука запускаются в контейнере.",
        ),
        (
            "Кто автор коммита abc12ef?",
            "Commit abc12ef changed the navigation menu.",
            "Commit abc12ef by Ada added navigation.",
        ),
        (
            "What changed in commit abc12ef?",
            "Автор коммита abc12ef — Лия.",
            "В коммите abc12ef изменили меню.",
        ),
        (
            "Кто создал коммит abc12ef?",
            "Commit abc12ef changed the author field.",
            "The author of commit abc12ef is Eli.",
        ),
        (
            "Как настроить хук?",
            "Hook configuration tests passed.",
            "Hook configuration uses config.ini.",
        ),
        (
            "Автор модуля",
            "The module imports the authoring package.",
            "The module author is Ada.",
        ),
        (
            "Установка плагина",
            "The launcher lists the plugin.",
            "Plugin setup writes config.ini.",
        ),
    ],
)
def test_unique_local_statement(query, neighbor, answer):
    rows = [_row(neighbor), _row(answer, "remote"), _row("Unrelated."), _row(answer)]
    rows[-1]["content"] = rows[-1].pop("memory")
    rows[-1]["project"] = rows[-1]["metadata"].pop("project")
    before = deepcopy(rows)
    ranked = prefer_components(query, "lab", rows)
    assert rows == before
    assert [id(item) for item in ranked] == [id(rows[i]) for i in (3, 1, 0, 2)]


@pytest.mark.parametrize(
    "body",
    [
        "Setup finished. The hook logs events.",
        "Setup finished, but the hook logs events.",
        "Setup finished and the hook logs events.",
        "The setup hook?",
        "The setup hook",
        "No setup hook was registered.",
        "The setup hook wasn't registered.",
        "The setup hook will send logs.",
        "TODO: setup hook sends logs.",
        "Keywords: setup hook sends logs.",
        "# Setup hook sends logs",
        "The setup hook tests passed.",
        "Results.\nQuestions: How does setup hook work?",
        "No details.\nNext steps:\nSetup hook sends logs.",
        "Setup hook status unknown.",
    ],
)
def test_no_promotions_from_unbound_or_nonfactual_text(body):
    rows = [_row("Hook tests"), _row(body, raw_title="Setup hook sends logs.")]
    assert prefer_components("Установка хука", "lab", rows) is rows


@pytest.mark.parametrize(
    "flags",
    [
        {"no_direct_answer": True},
        {"open_temporal_conflict": True},
        {"possible_conflict": True},
        {"reviewed_relevance": True},
        {"time_evidence": True},
        {"llm_rerank_score": 0},
        {"llm_rerank_score": 9},
        {"llm_rerank_score": "invalid"},
    ],
)
@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("nested", [False, True])
def test_existing_decisions_stand(flags, index, nested):
    rows = [_row("Hook tests"), _row("The hook installer writes a log.")]
    (rows[index]["metadata"] if nested else rows[index]).update(flags)
    assert prefer_components("Установка хука", "lab", rows) is rows


def test_ties_boundaries_and_literal_anchors():
    first = _row("The launcher reads a log.")
    second = _row("The hook installer writes a log.")
    rows = [first, second]
    for query in (
        "Хук",
        "Установка",
        "Установка хука Aurora",
        "Установка хука v3",
        "Установка хука? А что показали тесты?",
        "Как не устанавливать хук?",
        "Установка хука" + " " * 512,
    ):
        assert prefer_components(query, "lab", rows) is rows
    for pool in (
        [first, second, _row("Hook setup writes a cache.")],
        [second, first],
        [first] * 80 + [second],
        [first, _row("Hook setup writes a cache.", "remote")],
    ):
        assert prefer_components("Установка хука", "lab", pool) is pool
    assert prefer_components("Установка хука", "", rows) is rows
