"""Offline review contracts. Real records are never read or changed."""

import copy
import json

import pytest

from blackholememory.knowledge_review import conflicting_memory_ids, review_knowledge


def row(identity, body, **kwargs):
    return {
        "source_id": identity,
        "metadata": {"revision_id": "rev-" + identity},
        "content": body,
        "project": "demo",
        **kwargs,
    }


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("API_PORT=8000", "API_PORT=8001"),
        ("BHM API port: 8100", "BHM API port is 8200"),
        ("Search index is enabled.", "Search index is disabled"),
        ("Cache enabled", "Cache is disabled"),
        ("Поиск включён", "Поиск отключен."),
        ("BHM_MODE=active", "BHM_MODE=passive"),
    ],
)
def test_conflicting_claims_are_content_free_and_all_sides_are_visible(a, b):
    records = [row("aa", a), row("bb", b), row("cc", a)]
    before = copy.deepcopy(records)
    result = review_knowledge(records, project="demo")
    assert result["read_only"]
    assert conflicting_memory_ids(records, project="demo") == {"aa", "bb", "cc"}
    assert set(result["conflicts"][0]["member_ids"]) == {"aa", "bb", "cc"}
    assert result["summary"]["conflict_groups"] == 1
    assert not result["groups"]
    encoded = json.dumps(result, ensure_ascii=False)
    assert a not in encoded and b not in encoded
    assert records == before


@pytest.mark.parametrize(
    "excluded",
    [
        {"project": "foreign"},
        {"lifecycle": "tombstoned"},
        {"metadata": {"archived_at": "old"}},
        {"metadata": {"lifecycle": "deleted"}},
        {"event_role": "trace"},
        {"memory_type": "log"},
        {"valid_to": "2020-01-01T00:00:00Z", "open_interval": False},
        {"valid_from": "2999-01-01T00:00:00Z"},
        {"observed_at": "2999-01-01T00:00:00Z"},
        {"valid_from": "bad"},
        {"metadata": {"environment": "staging"}},
        {"metadata": {"branch": "release"}},
        {"supersedes_revision_id": "rev-aa"},
        {"metadata": {"is_historical": True}},
    ],
)
def test_non_current_or_unrelated_rows_never_conflict(excluded):
    records = [row("aa", "API_PORT=8000"), row("bb", "API_PORT=8001", **excluded)]
    assert not conflicting_memory_ids(records, project="demo")
    assert not review_knowledge(records, project="demo")["conflicts"]


@pytest.mark.parametrize(
    "alternate",
    [
        "API_PORT=8000",
        "API_PORT=8001?",
        "API_PORT=8001 if dry",
        "Examples:\nAPI_PORT=8001",
        "Вопросы: API_PORT=8001",
        "Do not change.\nВопросы: API_PORT=8001",
        "Another API port: 8001",
        "API_PORT=8001\nAPI_PORT=8002",
        pytest.param("API_PORT=" + "8" * 33000, id="oversized"),
    ],
)
def test_ambiguous_context_is_not_a_fact(alternate):
    records = [row("aa", "API_PORT=8000"), row("bb", alternate)]
    assert not conflicting_memory_ids(records, project="demo")


def test_search_hit_shape_and_explicit_scope():
    hits = [
        {
            "id": "point-" + key,
            "memory": value,
            "metadata": {"source_id": key, "project": "demo"},
        }
        for key, value in (("x", "Cache enabled"), ("y", "Cache disabled"))
    ]
    assert conflicting_memory_ids(hits, project="demo") == {"x", "y"}
    assert not conflicting_memory_ids(hits, project="other")
    with pytest.raises(ValueError):
        review_knowledge(hits, project="*")


def test_only_distinct_current_identities_support_read_time_consolidation():
    body = "Cache settings must be confirmed."
    first = row(
        "a", body + "\nВопросы: generated text", observed_at="2025-01-01T00:00:00Z"
    )
    last = row(
        "b", body, observed_at="2026-01-01T00:00:00Z", source_uri="private/secret"
    )
    records = [
        first,
        first,
        last,
        row("c", body, project="other"),
        row("d", body, lifecycle="archived"),
        row("e", body, open_temporal_conflict=True),
    ]
    result = review_knowledge(records, project="demo")
    assert result == review_knowledge(reversed(records), project="demo")
    assert result["summary"]["duplicate_records"] == 1
    group = result["groups"][0]
    assert group["canonical_id"] == "b"
    assert [r["revision_id"] for r in group["history"]] == ["rev-a", "rev-b"]
    assert "private/secret" not in json.dumps(result)
    assert body not in json.dumps(result)


def test_same_memory_with_different_versions_is_not_independent_support():
    records = [
        row("x", "API_PORT=8000"),
        row("x", "API_PORT=8001"),
        row("y", "API_PORT=8001"),
    ]
    result = review_knowledge(records, project="demo")
    assert not result["groups"] and not result["conflicts"]


def test_repeated_statement_requires_three_distinct_bodies():
    line = "Restart only after confirming the currently installed version."
    records = [row(str(i), line + "\nDifferent details " + str(i)) for i in range(3)]
    result = review_knowledge(records, project="demo")
    assert result["patterns"][0]["member_count"] == 3
    assert line not in json.dumps(result)
    assert not review_knowledge(
        records[:2] + [row("x", records[0]["content"])], project="demo"
    )["patterns"]


def test_bounded_input_output_and_no_truncated_prefix_merge():
    same = "This is a full statement."
    records = [row(str(i), same) for i in range(5001)]
    report = review_knowledge(iter(records), project="demo", limit=1)
    assert report["summary"]["inspected"] == 5000
    assert report["truncated"]
    assert len(report["groups"][0]["sources"]) == 32
    records = [row(str(i), "prefix " * 9000 + str(i)) for i in range(2)]
    assert not review_knowledge(records, project="demo")["groups"]
    with pytest.raises(ValueError):
        review_knowledge(records, project="demo", limit=0)
