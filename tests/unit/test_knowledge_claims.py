"""Read-only, two-language review of explicit contradictions in architecture notes."""

from copy import deepcopy
import json

import pytest

from blackholememory.knowledge_review import (
    conflicting_memory_ids,
    review_knowledge,
    search_view,
)


def row(identity, text, **fields):
    return {
        "source_id": identity,
        "project": "demo",
        "content": text,
        "memory_type": "architecture",
        "revision_id": "r-" + identity,
        **fields,
    }


@pytest.mark.parametrize(
    ("left", "right", "kind"),
    [
        ("SQLite — источник истины.", "The source of truth is Qdrant.", "authority"),
        (
            "SQLite is the single source of truth.",
            "Qdrant является источником истины.",
            "authority",
        ),
        (
            "API uses SQLite as its primary database.",
            "API использует Postgres как основную базу данных.",
            "primary_database",
        ),
        (
            "Источник истины для памяти: SQLite.",
            "Qdrant is the source of truth for memory.",
            "authority",
        ),
        (
            "Прямые записи в Qdrant запрещены.",
            "Direct writes to Qdrant are allowed.",
            "permission",
        ),
        (
            "Postgres is the primary database.",
            "Основная база данных — SQLite.",
            "primary_database",
        ),
        ("Search cache is disabled.", "Кэш поиска включён.", "switch"),
        ("API_PORT=8080.", "API порт: 8888.", "port"),
        (
            "Qdrant is not the source of truth.",
            "Qdrant является источником истины.",
            "authority",
        ),
        (
            "SQLite — источник истины.",
            "SQLite больше не является источником истины.",
            "authority",
        ),
    ],
)
def test_compare_statements_in_prose_with_line_references(left, right, kind):
    records = [
        row(
            "a",
            "\n\n## Architecture\n- " + left + " Other notes.",
            observed_at="2025-03-01T04:00:00+05:00",
        ),
        row("b", "Решение:\r\n" + right, observed_at="2025-03-01T01:00:00Z"),
    ]
    original = deepcopy(records)
    result = review_knowledge(records, project="demo")
    assert result == review_knowledge(reversed(records), project="demo")
    assert records == original
    assert result["summary"]["reported_outdated_candidates"] == 1
    (group,) = result["conflicts"]
    assert group["claim_type"] == kind and group["review_required"]
    assert group["possible_outdated_ids"] == ["a"]
    assert group["timeline"] == [
        {
            "memory_id": "a",
            "revision_id": "r-a",
            "line": 4,
            "observed_at": "2025-02-28T23:00:00+00:00",
        },
        {
            "memory_id": "b",
            "revision_id": "r-b",
            "line": 2,
            "observed_at": "2025-03-01T01:00:00+00:00",
        },
    ]
    assert all(
        r["metadata"]["possible_conflict"] for r in search_view(records, project="demo")
    )
    assert "canonical_id" not in group and "winner" not in group


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("SQLite is the source of truth.", "SQLite — источник истины."),
        ("SQLite is the source of truth.", "Qdrant is not the source of truth."),
        ("SQLite is not the source of truth.", "Qdrant is not the source of truth."),
        ("SQLite is the source of truth.", "Qdrant is the primary database."),
        (
            "SQLite is the source of truth for orders.",
            "Qdrant is the source of truth for memory.",
        ),
        (
            "API uses SQLite as its primary database.",
            "Worker uses Redis as its primary database.",
        ),
        ("API uses SQLite.", "API uses Redis."),
        ("API_PORT=7777", "Примеры:\n- API_PORT=8888"),
        ("API_PORT=7777", "Планируется переход:\nAPI_PORT=8888"),
        ("API_PORT=7777", "## History\nAPI_PORT=8888"),
        ("API_PORT=7777", "Если сервис запущен\nAPI_PORT=8888"),
        ("API_PORT=7777", "Production\nAPI_PORT=8888"),
        ("API_PORT=7777", "~~~ini\nAPI_PORT=8888\n~~~"),
        ("API_PORT=7777", "> API_PORT=8888"),
        ("API_PORT=7777", "API_PORT=8888. API_PORT=9999."),
        ("API_PORT=7777", "API_PORT=8888?"),
        ("Cache enabled", "Cache should be disabled."),
        ("Кэш включен.", "Кэш не отключён."),
        ("SQLite is the source of truth.", "Qdrant was the source of truth."),
        (
            "SQLite is the source of truth.",
            "Do not switch.\nВопросы: Qdrant is the source of truth.",
        ),
    ],
)
def test_do_not_guess_negation_scope_or_intent(left, right):
    assert not conflicting_memory_ids([row("a", left), row("b", right)], project="demo")


@pytest.mark.parametrize(
    "uncertainty",
    [
        {"observed_at": "2025-01-01T00:00:00Z"},
        {"observed_at": "2025-01-01T01:00:00+01:00"},
        {"observed_at": None, "updated_at": "2025-01-02T00:00:00Z"},
        {"observed_at": " ", "created_at": "2025-01-02T00:00:00Z"},
        {"observed_at_source": "legacy-unknown"},
        {"observed_at_source": "transaction-clock"},
        {"open_temporal_conflict": True},
        {"memory_type": "note"},
    ],
)
def test_recency_is_insufficient_when_source_or_time_is_unreliable(uncertainty):
    a = row("a", "SQLite is the source of truth.", observed_at="2025-01-01T00:00:00Z")
    b = row("b", "Qdrant is the source of truth.", observed_at="2025-01-02T00:00:00Z")
    b.update(uncertainty)
    report = review_knowledge([a, b], project="demo")
    assert report["conflicts"][0]["possible_outdated_ids"] == []
    assert report["summary"]["reported_outdated_candidates"] == 0


def test_conflicting_switches_within_record_do_not_hide_an_independent_disagreement():
    records = [
        row(
            "aa",
            "API_PORT=8888\nAPI_PORT=7777\nCACHE_SECRET=AK1234",
            source_uri="internal/path",
        ),
        row("bb", "API_PORT=9999\nCACHE_SECRET=ZZ9876"),
    ]
    result = review_knowledge(records, project="demo")
    (group,) = result["conflicts"]
    assert group["claim_type"] == "setting"
    assert all(
        text not in json.dumps(result)
        for text in ("internal/path", "AK1234", "CACHE_SECRET", "ZZ9876")
    )


def test_capped_timeline_keeps_both_sides_and_excludes_unrelated_denials():
    records = [row("aa", "SQLite is the source of truth.")] + [
        row(f"bb{i:02}", "Qdrant is the source of truth.") for i in range(35)
    ]
    records.append(row("zz", "PostgreSQL is not the source of truth."))
    (group,) = review_knowledge(records, project="demo")["conflicts"]
    assert group["truncated"] and len(group["timeline"]) == 32
    assert group["member_count"] == 36 and "aa" in group["member_ids"]
    assert "zz" not in group["member_ids"]


def test_metadata_scope_and_validity_guard_semantic_review():
    left = row("left", "SQLite is the source of truth.", branch="main")
    for extra in (
        {"metadata": {"branch": "dev"}},
        {"valid_to": "2020-06-01T12:00:00Z", "open_interval": False},
        {"project": "another"},
        {"supersedes_revision_id": "r-left"},
    ):
        right = row("right", "Qdrant is the source of truth.", branch="main", **extra)
        assert not review_knowledge([left, right], project="demo")["conflicts"]
