"""Exercise the same SQLite authority, pagination and serialization as the search API."""

import asyncio
import copy
import json

import pytest
from fastapi import HTTPException

from blackholememory import app_core, app_core_hit, app_retrieval as api
from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.caller_auth import caller_project_scope_requires_explicit
from blackholememory.knowledge_review import search_view
from blackholememory.memory_search_compact import compact_search_response
from blackholememory.memory_service import SQLiteMemoryService
from blackholememory.retrieval_confidence import assess_answerability
from blackholememory.sqlite_exact_search import exact_response, revision_terms

PROJECT = "blackholememory"
QUERY = "23dcfec 3491 журналы агента"


def record(index, content=QUERY, **metadata):
    return dict(
        source_id=f"mem_bhm_test_{index}",
        project=PROJECT,
        content=content,
        memory_type="architecture",
        source_system="bhm",
        agent_id="workspace",
        tags=[],
        session_refs=[],
        created_at="2025-01-01T10:00:00Z",
        updated_at=f"2025-01-0{index}T11:00:00Z",
        metadata=metadata,
    )


@pytest.fixture
def service(tmp_path, monkeypatch):
    db = SQLiteMemoryService(tmp_path / "memories.sqlite3", allow_create=True)
    db.upsert_records([record(1)])
    monkeypatch.setattr(api.rt, "_memory_service", lambda: db)
    return db


def request(**changes):
    return Request(
        **{
            "query": QUERY,
            "project": PROJECT,
            "limit": 1,
            "detail": "compact",
            **changes,
        }
    )


def test_exact_route_checks_live_sqlite_without_embedding(service, monkeypatch):
    async def unavailable():
        pytest.fail("A unique exact revision does not need the vector provider")

    monkeypatch.setattr(api.rt, "_ensure_provider_warmup_ready", unavailable)
    result = asyncio.run(api.bhm_search(request()))
    assert result["retrieval"]["mode"] == "sqlite-exact-revision"
    assert result["memories"][0]["id"] == record(1)["source_id"]
    assert result["answerability"]["status"] == "confident"
    monkeypatch.setattr(
        service.repository, "open_search_conflicts", lambda project, ids: set(ids)
    )
    assert asyncio.run(api.bhm_search(request()))["answerability"]["status"] == "weak"


@pytest.mark.parametrize(
    "changes",
    [
        {"limit": 2},
        {"offset": 1},
        {"projects": ["other"]},
        {"history_scope": "recent"},
        {"domain": "backend"},
        {"include_archived": True},
        {"include_logs": True},
        {"as_of": "2021-01-01T00:00:00Z"},
        {"freshness_days": 4},
        {"project": None},
        {"query": "abcdef1 23dcfec"},
        {"query": "23dcfec"},
        {"query": "plain query"},
    ],
)
def test_specific_scope_or_ambiguous_revision_keeps_regular_search(changes):
    assert revision_terms(request(**changes)) is None


def test_reserved_contour_never_uses_shortcut(service):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(api.bhm_search(request(project="global")))
    assert exc.value.status_code == 403


def test_ambiguous_or_replaced_revision_requires_normal_ranking(service):
    def lookup(query):
        req = request(query=query)
        return exact_response(
            req,
            revision_terms(req),
            PROJECT,
            service,
            app_core_hit._memory_matches_filters,
            app_core._serialize_memory_record,
        )

    assert lookup(QUERY + " missing") is None
    service.upsert_records([record(2, QUERY + " another")])
    assert lookup(QUERY) is None
    service.upsert_records([record(1, "changed"), record(2, "changed again")])
    assert lookup(QUERY) is None


def test_review_api_is_project_bound_and_does_not_change_storage(service):
    assert caller_project_scope_requires_explicit("/bhm/memory/knowledge-review", "GET")
    service.upsert_records(
        [record(2), record(3, "API_PORT=7777"), record(4, "API_PORT=8888")]
    )
    before = service.load_records()
    review = asyncio.run(api.bhm_knowledge_review(PROJECT, 10))
    assert (
        review["summary"]["duplicate_groups"]
        == review["summary"]["conflict_groups"]
        == 1
    )
    assert review["groups"][0]["canonical_id"] == record(2)["source_id"]
    assert "7777" not in json.dumps(review) and "23dcfec" not in json.dumps(review)
    assert service.load_records() == before
    for invalid in ("*", " ", "global"):
        with pytest.raises(HTTPException):
            asyncio.run(api.bhm_knowledge_review(invalid, 10))


def test_review_before_paging_preserves_history_and_sources(service, monkeypatch):
    service.upsert_records([record(2)])
    monkeypatch.setattr(api.rt, "_load_live_memories", lambda: service.load_records())
    rows, total = api._advanced_search_live_memories(request())
    assert total == len(rows) == 1
    compact = compact_search_response({"memories": rows})
    assert compact["memories"][0]["consolidation"]["member_ids"] == [
        record(i)["source_id"] for i in [2, 1]
    ]
    assert api._advanced_search_live_memories(request(offset=1)) == ([], 1)
    assert api._advanced_search_live_memories(request(history_scope="all"))[1] == 2


def test_conflict_downgrades_even_a_single_returned_hit_without_mutation():
    rows = [record(1, "SEARCH_PORT=8000"), record(2, "SEARCH_PORT=9000")]
    rows[0]["score"] = 0.99
    original = copy.deepcopy(rows)
    view = search_view(rows, project=PROJECT)
    assert rows == original and len(view) == 2
    assert compact_search_response({"memories": view})["memories"][0][
        "possible_conflict"
    ]
    assessment = assess_answerability("SEARCH_PORT=8000", view[:1])
    assert (
        assessment["status"] == "weak" and assessment["reason"] == "possible_conflict"
    )


def test_vector_review_uses_only_hydrated_records():
    hits = [
        {
            "source_id": record(i)["source_id"],
            "metadata": {"project": PROJECT},
            "_review_record": record(i, environment=env),
        }
        for i, env in [(1, "test"), (2, "prod")]
    ]
    assert len(search_view(hits, project=PROJECT, hydrated=True)) == 2


def test_context_only_does_not_turn_partial_overlap_into_an_answer():
    sample = {
        "score": 0.5,
        "content": "shared details",
        "metadata": {"no_direct_answer": True},
    }
    assert (
        assess_answerability("shared other words", [sample])["reason"] == "context_only"
    )
    assert assess_answerability("shared details", [sample])["status"] != "none"


def test_revision_lookup_budgets_cpu_and_wall_time_separately(monkeypatch):
    from types import SimpleNamespace
    from blackholememory import sqlite_exact_search as exact

    wall = cpu = 0.0
    monkeypatch.setattr(
        exact, "time", SimpleNamespace(monotonic=lambda: wall, thread_time=lambda: cpu)
    )
    expired = exact._lookup_deadline()
    wall, cpu = 0.55, 0.06
    assert not expired()
    wall = 1.01
    assert expired()
    wall, cpu = 0.30, 0.26
    assert expired()


def test_interrupted_sqlite_scan_defers_to_normal_search(service, monkeypatch):
    import sqlite3
    from blackholememory import sqlite_exact_search as exact

    def interrupted(*args):
        raise sqlite3.OperationalError("interrupted")

    monkeypatch.setattr(exact, "_lookup_ids", interrupted)
    req = request()
    assert (
        exact_response(
            req,
            revision_terms(req),
            PROJECT,
            service,
            app_core_hit._memory_matches_filters,
            app_core._serialize_memory_record,
        )
        is None
    )
