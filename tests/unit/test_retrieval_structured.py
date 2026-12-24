"""Synthetic structured records and their exact evidence boundaries."""

import pytest

from blackholememory.retrieval_structured import structured_evidence


def _row(title, done, **meta):
    return {
        "project": "demo",
        "content": f"Demo hybrid session record:\r\ntitle: {title}\r\ndone: {done}\r\nnext: review",
        "metadata": {"retrieval_route": "title_reference", **meta},
    }


_LOG = "Каким механизмом после WL-158 дописывали сообщения в unified-launcher.log?"
_DONE = "Сообщения в unified-launcher.log дописывали через append_bytes_safely."
_PAIR = "How did the launcher write log entries after WL-158 and merge managed MCP settings after WL-157?"
_FIRST = _row("WL-158", "The launcher wrote log entries using append_bytes_safely.")
_SECOND = _row("WL-157", "Merged managed MCP settings using replace_bytes_safely.")


def test_literal_offsets_and_checkpoint():
    row = _row("WL-158", _DONE)
    start = row["content"].index(_DONE)
    assert structured_evidence(_LOG, [row]) == [
        dict(position=1, part=1, start=start, end=start + len(_DONE))
    ]
    text = "Demo checkpoint:\ndone: WL-158 " + _DONE
    assert structured_evidence(
        _LOG,
        [
            {
                "memory": text,
                "project": "demo",
                "metadata": {"retrieval_route": "title_reference"},
            }
        ],
    )


def test_reversed_sources():
    proof = structured_evidence(_PAIR, [_SECOND, _FIRST])
    assert [(p["position"], p["part"]) for p in proof] == [(2, 1), (1, 2)]


def test_bilingual():
    query = "Какого рода ссылки на модули Bicep поддержали в WI-120?"
    assert structured_evidence(
        query, [_row("WI-120", "Supported literal Bicep module links.")]
    )


@pytest.mark.parametrize(
    "meta",
    [
        {"semantic_rank": 45},
        {"llm_rerank_score": 0},
        {"possible_conflict": True},
        {"open_temporal_conflict": True},
        {"reviewed_relevance": True},
        {"no_direct_answer": True},
    ],
)
def test_guard(meta):
    assert not structured_evidence(_LOG, [_row("WL-158", _DONE, **meta)])


@pytest.mark.parametrize(
    "title,done",
    [
        ("WL-158a", _DONE),
        ("WL-158.1", _DONE),
        ("WL-158", "WL-157 " + _DONE),
        ("WL-158", "Если " + _DONE),
        ("WL-158", "Не " + _DONE),
        ("WL-158", "План: " + _DONE),
        ("WL-158", "Проверили unified-launcher.log."),
        ("WL-158", "Дописывали сообщения в журнал."),
        ("WL-158", "Проверили unified-launcher.log. Дописывали сообщения в журнал."),
        ("WL-158", "Проверили журнал.\nnext: " + _DONE),
        ("WL-158", "Проверили журнал.\nquestions: " + _DONE),
    ],
)
def test_bad_proof(title, done):
    assert not structured_evidence(_LOG, [_row(title, done)])


def test_partial_or_ambiguous():
    assert not structured_evidence(_PAIR, [_FIRST])
    assert not structured_evidence(_PAIR, [_SECOND])
    assert not structured_evidence(_PAIR, [_SECOND, _FIRST, _FIRST])
    assert not structured_evidence(_PAIR, [_SECOND, {**_FIRST, "project": "other"}])
    assert not structured_evidence(_PAIR, [_SECOND, {**_FIRST, "llm_rerank_score": 2}])


@pytest.mark.parametrize(
    "prefix", ["Сколько раз ", "3 раза ", "Если ", "Планируется ", "Почему ", "Зачем "]
)
def test_unsupported_question(prefix):
    assert not structured_evidence(prefix + _LOG, [_row("WL-158", _DONE)])


def test_outcome_tied_to_completed_subject():
    query = "В отчёте WL-300.6 о выбросах по участникам что происходило с кандидатами на консолидацию при обнаружении выброса?"
    row = _row("WL-300.6", "Committed actor outlier diagnostics.")
    decision = "Actor outliers block consolidation candidates."
    row["content"] += "\ndecisions: " + decision
    proof = structured_evidence(query, [row])
    assert len(proof) == 1
    assert row["content"][proof[0]["start"] : proof[0]["end"]] == decision
    for bad in ["Do not " + decision, "If " + decision, "Planned: " + decision]:
        assert not structured_evidence(
            query, [dict(row, content=row["content"].replace(decision, bad))]
        )
    assert not structured_evidence(
        query, [dict(row, content=row["content"].replace("actor outlier", "MCP"))]
    )


def test_shared_predicate_bound_to_two_distinct_subjects():
    query = "Запись каких данных ограничили в WL-247 при работе с Qdrant и в WL-248 при сверке проекции?"
    a = _row("wl-247-qdrant-user-scope", "WL-247 bounded Qdrant backup writer.")
    b = _row("WL-248", "WL-248 projection reconciliation report writer bounded.")
    assert len(structured_evidence(query, [a, b])) == 2
    assert not structured_evidence(
        query, [a, _row("WL-248", "Bounded Qdrant backup writer.")]
    )
    assert not structured_evidence(
        query, [a, _row("WL-248", "Planned projection reconciliation writer.")]
    )
