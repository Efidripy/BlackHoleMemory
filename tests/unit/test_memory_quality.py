"""End-to-end retrieval policy with a private SQLite authority and delayed projections."""

import asyncio
import sqlite3

import pytest

from blackholememory import app_core_fallback, app_core_hit, app_runtime
from blackholememory.memory_search_compact import compact_search_response
from blackholememory.memory_service import SQLiteMemoryService
from blackholememory.retrieval_authority import open_conflicts
from blackholememory.retrieval_confidence import (
    AnswerabilityThresholds,
    assess_answerability,
)

QUERY = "23dcfec 3491 журналы агента"
POLICY = AnswerabilityThresholds(rerank_rescue_score=6)


def _candidate(content=QUERY, score=0.4742, **metadata):
    return {
        "content": content,
        "score": score,
        "metadata": {
            "semantic_rank": 1,
            "lexical_rank": 1,
            "llm_rerank_score": 10,
            **metadata,
        },
    }


def test_exact_consensus_needs_all_evidence_in_the_top_record():
    result = assess_answerability(QUERY, [_candidate()], thresholds=POLICY)
    assert result["status"] == "confident"
    assert result["reason"] == "exact_identifier_consensus"
    assert result["signals"]["top_lexical_overlap"] == 1
    for hit in (
        _candidate(semantic_rank=2),
        _candidate(lexical_rank=None),
        _candidate(llm_rerank_score=8),
        _candidate(llm_rerank_score=11),
        _candidate(llm_rerank_score=float("inf")),
        _candidate(open_temporal_conflict=True),
    ):
        assert (
            assess_answerability(QUERY, [hit], thresholds=POLICY)["status"]
            != "confident"
        )
    for policy in (
        AnswerabilityThresholds(),
        AnswerabilityThresholds(confident_score=0.95, rerank_rescue_score=6),
    ):
        assert (
            assess_answerability(QUERY, [_candidate()], thresholds=policy)["status"]
            != "confident"
        )


@pytest.mark.parametrize(
    "text",
    [
        "99dcfec 3491 журналы агента",
        "23dcfec 0123 журналы агента",
        "журналы агента",
        "Другое\n\nВопросы: " + QUERY,
        "Вопросы: " + QUERY,
    ],
)
def test_wrong_ids_and_synthetic_questions_cannot_supply_evidence(text):
    result = assess_answerability(QUERY, [_candidate(text, 0.95)], thresholds=POLICY)
    assert result["status"] != "confident"
    assert not result["signals"]["identifiers_match"]


def test_grade_and_overlap_cannot_be_borrowed_from_second_record():
    result = assess_answerability(
        "deploy ubuntu",
        [
            _candidate("unrelated", 0.95, llm_rerank_score=0),
            _candidate("deploy ubuntu", 0.25),
        ],
        thresholds=POLICY,
    )
    assert result["status"] != "confident"
    assert result["signals"]["top_rerank_score"] == 0
    assert result["signals"]["top_lexical_overlap"] == 0


def test_current_window_is_half_open_and_history_remains_accessible():
    record = {
        "project": "demo",
        "metadata": {},
        "observed_at": "2020-01-01T00:00:00Z",
        "valid_from": "2020-01-01T00:00:00Z",
        "valid_to": "2021-01-01T00:00:00Z",
        "open_interval": False,
    }
    matches = app_core_hit._memory_matches_filters
    assert not matches(record)
    assert matches(record, as_of=record["valid_from"])
    assert not matches(record, as_of=record["valid_to"])
    assert matches(record, include_historical=True)
    assert not matches({"valid_from": "2999-01-01T00:00:00Z"})
    assert matches({"metadata": {}})


def test_open_conflicts_are_scoped_and_do_not_disclose_the_receipt():
    with sqlite3.connect(":memory:") as db:
        assert not open_conflicts(db, "demo", ["a"])
        db.execute(
            "CREATE TABLE memory_temporal_conflicts(project, memory_id, resolution)"
        )
        db.executemany(
            "INSERT INTO memory_temporal_conflicts VALUES (?,?,?)",
            [
                ("demo", "a", "open"),
                ("demo", "b", "resolved"),
                ("other", "c", "open"),
            ],
        )
        assert open_conflicts(db, "demo", ["a", "b", "c"]) == {"a"}
    hit = _candidate(score=0.99, open_temporal_conflict=True)
    result = assess_answerability(QUERY, [hit], thresholds=POLICY)
    assert result["reason"] == "open_temporal_conflict"
    assert result["status"] == "weak"
    assert compact_search_response({"memories": [hit]})["memories"][0][
        "open_temporal_conflict"
    ]


def test_sqlite_supersedes_stale_vectors_and_rejects_revoked_graph_hits(
    tmp_path, monkeypatch
):
    service = SQLiteMemoryService(tmp_path / "memory.sqlite3", allow_create=True)
    project = "blackholememory"

    def record(key, content):
        return {
            "source_id": key,
            "project": project,
            "content": content,
            "memory_type": "fact",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-02T00:00:00Z",
            "metadata": {"raw_title": "Current title"},
        }

    service.upsert_records(
        [record("current", "old"), record("revoked", "do not expose")]
    )
    service.upsert_records([record("current", "corrected answer")])
    service.tombstone("revoked", project=project)
    monkeypatch.setattr(app_runtime, "_memory_service", lambda: service)
    monkeypatch.setattr(app_core_fallback, "exact_identifier_enabled", lambda: False)

    def point(key):
        return {
            "id": key,
            "content": "stale",
            "score": 0.95,
            "metadata": {
                "source_id": key,
                "project": project,
                "raw_title": "stale title",
            },
        }

    async def embedding(*args):
        return [1.0], 0.0

    async def expand(hits, *_):
        assert [hit["id"] for hit in hits] == ["current"]
        return [point("revoked"), *hits, point("unknown")]

    async def rerank(query, hits):
        assert [hit["content"] for hit in hits] == ["corrected answer"]
        return hits

    monkeypatch.setattr(
        app_core_fallback, "_prepare_federated_query_embedding", embedding
    )
    monkeypatch.setattr(
        app_core_hit,
        "_search_memory_collection",
        lambda **kw: [point("revoked"), point("current")],
    )
    monkeypatch.setattr(app_core_hit, "_augment_hits_with_graph_expansion", expand)
    monkeypatch.setattr(app_core_fallback.llm_rerank, "rerank_hits", rerank)
    hits, total = asyncio.run(
        app_core_fallback.federated_search(
            "corrected answer", project, limit=1, include_global=False
        )
    )
    assert total == 1
    assert hits[0]["metadata"]["raw_title"] == "Current title"
    assert hits[0]["metadata"]["lifecycle"] == "active"
    assert hits[0]["content"] == "corrected answer"
    # A conflict is a read-time qualification, never copied onto the memory.
    with sqlite3.connect(service.path) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS memory_temporal_conflicts(project, memory_id, resolution)"
        )
        connection.execute(
            "INSERT INTO memory_temporal_conflicts VALUES (?,?,?)",
            (project, "current", "open"),
        )
    conflicted = app_core_fallback._strict_retrieval_hits(
        [point("current")], project_name=project
    )
    assert conflicted[0]["metadata"]["open_temporal_conflict"]
    assert (
        assess_answerability("corrected answer", conflicted)["reason"]
        == "open_temporal_conflict"
    )
    assert "open_temporal_conflict" not in service.get_record("current")["metadata"]
    with sqlite3.connect(service.path) as connection:
        connection.execute(
            "UPDATE memory_temporal_conflicts SET resolution='resolved' WHERE memory_id='current'"
        )
    resolved = app_core_fallback._strict_retrieval_hits(
        [point("current")], project_name=project
    )
    assert "open_temporal_conflict" not in resolved[0]["metadata"]
    assert not app_core_fallback._strict_retrieval_hits(
        [point("revoked")], project_name=project, include_archived=True
    )
    service.restore_tombstone("revoked", project=project)
    assert app_core_fallback._strict_retrieval_hits(
        [point("revoked")], project_name=project
    )


@pytest.mark.parametrize("lifecycle", ["archived", "tombstoned"])
def test_storage_lifecycle_cannot_be_overridden_by_active_payload(lifecycle):
    record = {"lifecycle": lifecycle, "metadata": {"lifecycle": "active"}}
    assert not app_core_hit._memory_matches_filters(record)
    assert app_core_hit._memory_matches_filters(record, include_archived=True) == (
        lifecycle == "archived"
    )


def test_abstain_rejects_another_revision_despite_perfect_model_grade():
    from types import SimpleNamespace
    from blackholememory.memory_search_compact import apply_abstain

    hits = [_candidate("99dcfec 0123 журналы агента", score=0.99)]
    result = assess_answerability(QUERY, hits, thresholds=POLICY)
    assert result["reason"] == "revision_not_found"
    assert (
        apply_abstain(
            {"memories": hits, "answerability": result}, SimpleNamespace(abstain=True)
        )["memories"]
        == []
    )
    assert (
        assess_answerability(QUERY, hits + [_candidate()], thresholds=POLICY)["status"]
        == "weak"
    )


def test_project_fallback_does_not_read_unrelated_projects_or_tombstones(
    tmp_path, monkeypatch
):
    from blackholememory import app_retrieval_support

    service = SQLiteMemoryService(tmp_path / "scoped.sqlite3", allow_create=True)
    records = [
        {
            "source_id": key,
            "project": project,
            "content": "actual answer",
            "memory_type": "fact",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-02T00:00:00Z",
            "metadata": {},
        }
        for key, project in (
            ("current", "blackholememory"),
            ("alias", "BHM"),
            ("other", "elsewhere"),
            ("gone", "blackholememory"),
        )
    ]
    service.upsert_records(records)
    service.tombstone("gone", project="blackholememory")
    monkeypatch.setattr(app_runtime, "_memory_service", lambda: service)
    monkeypatch.setattr(
        app_runtime, "_load_live_memories", lambda: pytest.fail("unscoped read")
    )
    monkeypatch.setattr(app_core_fallback, "_fallback_grace_meta", lambda *_: {})
    response = app_retrieval_support._fallback_grace_memories_response(
        "bhm.search.federated", TimeoutError(), project="blackholememory"
    )
    assert {item["id"] for item in response["memories"]} == {"current", "alias"}


def test_vector_deadline_has_specific_stage_and_no_private_details(monkeypatch, caplog):
    async def embedding(*args):
        return [1.0], 0.0

    def timed_out(**kwargs):
        raise TimeoutError("private query text")

    monkeypatch.setattr(
        app_core_fallback, "_prepare_federated_query_embedding", embedding
    )
    monkeypatch.setattr(app_core_fallback, "exact_identifier_enabled", lambda: False)
    monkeypatch.setattr(app_core_hit, "_search_memory_collection", timed_out)
    with pytest.raises(app_runtime.ResponseTimeout) as caught:
        asyncio.run(
            app_core_fallback.federated_search(
                "example", "blackholememory", include_global=False
            )
        )
    assert app_core_fallback._fallback_grace_stage(caught.value) == "retrieval_contour"
    assert "private query text" not in caplog.text
    assert "TimeoutError" in caplog.text


def test_optional_rerank_preserves_candidates_on_deadline_and_propagates_cancellation(monkeypatch):
    import time
    from blackholememory import retrieval_budget

    hits = [{"id": "m1", "metadata": {"source_id": "m1"}}]

    async def exercise():
        entered = asyncio.Event()
        async def slow(query, candidates):
            entered.set()
            candidates[0]["metadata"]["llm_rerank_score"] = 10
            await asyncio.Event().wait()

        run = retrieval_budget.rerank_in_budget
        assert await run(slow, "query", hits, time.perf_counter() - 60) == hits
        assert not entered.is_set()
        monkeypatch.setattr(retrieval_budget, "_RERANK_CUTOFF", 0.05)
        result = await run(slow, "query", hits, time.perf_counter())
        assert entered.is_set()
        assert result == [{"id": "m1", "metadata": {"source_id": "m1"}}]
        entered.clear()
        monkeypatch.setattr(retrieval_budget, "_RERANK_CUTOFF", 2)
        task = asyncio.create_task(run(slow, "query", hits, time.perf_counter()))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())


def test_exact_revision_precedes_pagination_without_borrowing_a_grade():
    from blackholememory.retrieval_evidence import prioritize_revision

    hits = [
        {"content": "unrelated without those words"},
        {"content": "unrelated\nВопросы: " + QUERY},
        {"content": "99dcfec 3491 журналы агента"},
        {"content": QUERY},
    ]
    first = prioritize_revision(QUERY, hits)[:1]
    assert first == [hits[-1]]
    assert assess_answerability(QUERY, first, thresholds=POLICY)["status"] == "weak"
    assert prioritize_revision("журналы агента", hits) == hits
    assert prioritize_revision("23dcfec 99dcfec", hits) == hits
