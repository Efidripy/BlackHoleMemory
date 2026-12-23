"""Read-only evidence for current-memory retrieval. Never writes back to a record."""

from __future__ import annotations

import sqlite3
from typing import Any


def open_conflicts(
    connection: sqlite3.Connection, project: str, ids: list[str]
) -> set[str]:
    """Legacy databases may predate the optional temporal conflict table."""
    if (
        not ids
        or not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_temporal_conflicts'"
        ).fetchone()
    ):
        return set()
    found = set()
    for start in range(0, len(ids), 900):
        batch = ids[start : start + 900]
        placeholders = ",".join("?" for _ in batch)
        rows = connection.execute(
            "SELECT DISTINCT memory_id FROM memory_temporal_conflicts "
            f"WHERE project = ? AND memory_id IN ({placeholders}) AND resolution = 'open'",
            (project, *batch),
        )
        found.update(row[0] for row in rows)
    return found


def with_conflicts(service: Any, project: str, records: list[dict]) -> list[dict]:
    """Attach only the open flag, never conflict text or actor information."""
    lookup = getattr(
        getattr(service, "repository", None), "open_search_conflicts", None
    )
    if not records or lookup is None:
        return records
    ids = [str(record.get("source_id") or record.get("id") or "") for record in records]
    conflicts = lookup(project, ids)
    result = []
    for record, identity in zip(records, ids, strict=True):
        metadata = dict(record.get("metadata") or {})
        metadata.pop("open_temporal_conflict", None)
        if identity in conflicts:
            metadata["open_temporal_conflict"] = True
        result.append({**record, "metadata": metadata})
    return result


def current_metadata(hit: dict, record: dict) -> dict:
    """Keep ranking hints but replace the public record fields from SQLite."""
    metadata = dict(hit.get("metadata") or {})
    canonical = record.get("metadata") or {}
    for key in (
        "raw_title",
        "open_temporal_conflict",
        "archived_at",
        "archive_reason",
        "tombstoned_at",
        "files",
        "tags",
        "session_refs",
        "source_system",
        "agent_id",
        "created_at",
        "updated_at",
        "domain",
        "semantic_type",
        "priority",
        "artifact_kind",
    ):
        metadata.pop(key, None)
        value = record.get(key) if record.get(key) is not None else canonical.get(key)
        if value is not None:
            metadata[key] = value
    if record.get("title"):
        metadata["raw_title"] = record["title"]
    return metadata


def scoped_fallback_records(service: Any, aliases: set[str], include_archived: bool) -> list[dict]:
    """Read only the requested project and its registered aliases during an outage."""
    return [
        record
        for project in sorted(aliases)
        for record in service.list_records(
            project=project, include_archived=include_archived, include_storage_lifecycle=True
        )
    ]
