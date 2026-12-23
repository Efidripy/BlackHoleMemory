"""Search may reuse a digest, never the decision to trust a collection."""

from __future__ import annotations

import sqlite3

import pytest

from blackholememory.memory_service import SQLiteMemoryService
from blackholememory.projection_reconciliation_generation import (
    _generation_source_basis_digest,
)
from blackholememory.projection_search_basis import source_digest


@pytest.fixture
def store(tmp_path, monkeypatch):
    from collections import OrderedDict
    from blackholememory import projection_search_basis

    monkeypatch.setattr(projection_search_basis, "_VALUES", OrderedDict())
    service = SQLiteMemoryService(tmp_path / "basis.sqlite3", allow_create=True)
    service.upsert_records(
        [
            dict(
                source_id=f"mem_{i}",
                project=project,
                content=f"body {i}",
                memory_type="note",
                source_system="fixture",
                created_at="2025-01-01T10:00:00Z",
                updated_at="2025-01-01T10:00:00Z",
            )
            for i, project in enumerate(("demo", "other"))
        ]
    )
    return service


def digest(store, *, reuse=True, projects=("demo", "other")):
    return source_digest(
        store.repository,
        projects,
        _generation_source_basis_digest,
        reuse_verified_rows=reuse,
    )


def test_identical_snapshots_reuse_canonical_digest_without_rehydrating(
    store, monkeypatch
):
    expected = digest(store, reuse=False)
    assert digest(store) == expected
    assert digest(store, projects=("demo",)) != expected
    monkeypatch.setattr(
        store.repository,
        "_joined_memory_row_to_model",
        lambda row: pytest.fail("unnecessary hydration"),
    )
    assert digest(store) == expected


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE memories SET title='new title' WHERE project='other'",
        "UPDATE memories SET metadata_json='{\"custom\":\"changed\"}' WHERE project='demo'",
        "UPDATE memories SET lifecycle='archived' WHERE project='demo'",
        "UPDATE memories SET lifecycle='tombstoned' WHERE project='demo'",
        "UPDATE memory_revisions SET metadata_json='{\"custom\":\"new\"}' WHERE memory_id='mem_1'",
        "DELETE FROM memories WHERE project='demo'",
    ],
)
def test_changes_even_without_new_timestamp_or_revision_invalidate_digest(
    store, change
):
    previous = digest(store)
    with sqlite3.connect(store.path) as db:
        db.execute(change)
    actual = digest(store)
    assert actual != previous
    assert actual == digest(store, reuse=False)


def test_bad_row_cannot_reuse_previously_valid_snapshot(store):
    digest(store)
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE memories SET current_revision_id='absent' WHERE project='demo'"
        )
    from blackholememory.memory_repository_base import MemoryRepositoryIntegrityError

    with pytest.raises(MemoryRepositoryIntegrityError):
        digest(store)
