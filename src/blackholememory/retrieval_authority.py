"""Read-only evidence for current-memory retrieval. Never writes back to a record."""

from __future__ import annotations

import sqlite3
from typing import Any

from .knowledge_review import review_knowledge, search_view
from .retrieval_policy import order_results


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
    if not records:
        return records
    ids = [str(record.get("source_id") or record.get("id") or "") for record in records]
    conflicts = lookup(project, ids) if lookup is not None else set()
    result = []
    for record, identity in zip(records, ids, strict=True):
        metadata = dict(record.get("metadata") or {})
        for key in (
            "possible_conflict",
            "consolidation",
            "no_direct_answer",
            "reviewed_relevance",
            "time_evidence",
        ):
            metadata.pop(key, None)
        if lookup is not None:
            metadata.pop("open_temporal_conflict", None)
        if identity in conflicts:
            metadata["open_temporal_conflict"] = True
        result.append({**record, "metadata": metadata})
    return result


def current_metadata(hit: dict, record: dict) -> dict:
    """Keep ranking hints but replace the public record fields from SQLite."""
    metadata = dict(hit.get("metadata") or {})
    for key in (
        "possible_conflict",
        "consolidation",
        "no_direct_answer",
        "reviewed_relevance",
        "time_evidence",
    ):
        metadata.pop(key, None)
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


def scoped_fallback_records(
    service: Any, aliases: set[str], include_archived: bool
) -> list[dict]:
    """Read only the requested project and its registered aliases during an outage."""
    return [
        record
        for project in sorted(aliases)
        for record in service.list_records(
            project=project,
            include_archived=include_archived,
            include_storage_lifecycle=True,
        )
    ]


def search_window(
    service_factory,
    project: str | None,
    records: list[dict],
    offset: int,
    limit: int,
    *,
    review: bool,
    query: str = "",
):
    """Review eligible current records before slicing. Preserve history and large result sets."""
    start = max(offset, 0)
    end = start + max(min(limit, 200), 1)
    if not project or not records:
        return records[start:end], len(records)
    if review and len(records) <= 5000:
        current = search_view(
            with_conflicts(service_factory(), project, records), project=project
        )
        if query:
            from .config import settings
            from .retrieval_lessons import lookup, promote

            current = promote(
                current, project, lookup(settings.runtime_dir, project, query)
            )
        return order_results(query, current)[start:end], len(current)
    # Apply temporal ordering before pagination and keep provenance after the
    # authority pass strips any untrusted stored markers.
    if query:
        head = with_conflicts(service_factory(), project, records[:200])
        ordered = order_results(query, head, history=not review)
        page = ordered[start:end]
        if end > len(head):
            tail = records[max(start, len(head)) : end]
            if tail:
                page.extend(with_conflicts(service_factory(), project, tail))
        return page, len(records)
    window = records[start:end]
    return (with_conflicts(service_factory(), project, window) if window else []), len(
        records
    )


def search_filters(request, history) -> dict:
    return {
        "project": request.project,
        "memory_type": request.memory_type,
        "memory_class": request.memory_class.value if request.memory_class else None,
        "event_role": request.event_role.value if request.event_role else None,
        "as_of": request.as_of,
        "valid_from": request.valid_from,
        "valid_to": request.valid_to,
        "include_temporal_unknown": request.include_temporal_unknown,
        "concepts": request.concepts or [],
        "files": request.files or [],
        "include_archived": request.include_archived,
        "include_logs": request.include_logs,
        "include_historical": history.include_historical,
        "domain": request.domain,
        "semantic_type": request.semantic_type,
        "priority": request.priority,
        "freshness_days": history.freshness_days,
        "history_scope": history.scope,
    }


def project_review(service: Any, project: str, limit: int) -> dict:
    """Analyze the latest bounded page, without exporting or altering its contents."""
    if not project or project.strip() == "*":
        raise ValueError("An explicit project is required")
    rows = service.list_records(
        project=project, limit=5001, include_storage_lifecycle=True
    )
    view = review_knowledge(
        with_conflicts(service, project, rows[:5000]),
        project=project,
        limit=min(limit, 100),
    )
    view["scope"] = "current"
    view["input_truncated"] = len(rows) > 5000
    view["truncated"] |= view["input_truncated"]
    return view
