"""Bounded fast path for a single explicit revision in current project memory."""

from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing
from typing import Any

from .memory_search_compact import finalize_search_response
from .memory_search_service import read_only_side_effects
from .retrieval_authority import search_filters, with_conflicts
from .retrieval_scope import resolve_history_scope
from .retrieval_time import parse_time
from .retrieval_confidence import assess_answerability
from .retrieval_evidence import _record_tokens, _tokens, readable_query
from .retrieval_references import revisions

_LOGGER = logging.getLogger(__name__)
_MAX_ACTIVE = 5000
_MAX_MATCHES = 24
_LOOKUP_CPU_SECONDS = 0.25
_LOOKUP_WALL_SECONDS = 1.0


def _lookup_deadline():
    # A busy desktop may deschedule the reader while SQLite is mid-scan.
    # Count actual work separately, but never let contention remove the wall cap.
    wall = time.monotonic() + _LOOKUP_WALL_SECONDS
    cpu = time.thread_time() + _LOOKUP_CPU_SECONDS

    def expired() -> int:
        return int(time.monotonic() >= wall or time.thread_time() >= cpu)

    return expired


def revision_terms(request: Any) -> tuple[str, set[str]] | None:
    """Leave pagination, historical comparisons and every filter on the general path."""
    if (
        not request.project
        or request.project.strip() in {"", "*"}
        or request.limit != 1
        or request.offset
        or request.history_scope not in (None, "current")
        or len(request.query) > 512
        or not readable_query(request.query)
        or any(
            getattr(request, name, None)
            for name in (
                "projects",
                "memory_type",
                "memory_class",
                "event_role",
                "as_of",
                "valid_from",
                "valid_to",
                "include_temporal_unknown",
                "concepts",
                "files",
                "include_archived",
                "include_logs",
                "include_historical",
                "freshness_days",
                "domain",
                "semantic_type",
                "priority",
            )
        )
    ):
        return None
    terms = _tokens(request.query)
    requested = revisions(request.query, query=True)
    if len(requested) != 1 or len(terms) < 2 or parse_time(request.query) is not None:
        return None
    return requested[0], terms


def _lookup_ids(repository: Any, project: str, token: str) -> list[str]:
    """Use only the current revision; don't trust a lagging projection or create a new index."""
    with closing(repository._read_connection()) as db:
        db.set_progress_handler(_lookup_deadline(), 1000)
        db.execute("PRAGMA busy_timeout=100")
        size = db.execute(
            "SELECT count(*) FROM (SELECT 1 FROM memories WHERE project=? AND lifecycle='active' LIMIT ?)",
            (project, _MAX_ACTIVE + 1),
        ).fetchone()[0]
        if size > _MAX_ACTIVE:
            return []
        rows = db.execute(
            "SELECT m.memory_id FROM memories m JOIN memory_revisions r "
            "ON r.revision_id=m.current_revision_id AND r.memory_id=m.memory_id "
            "WHERE m.project=? AND m.lifecycle='active' "
            "AND (instr(lower(m.title),?) OR instr(lower(r.content),?)) LIMIT ?",
            (project, token, token, _MAX_MATCHES + 1),
        ).fetchall()
        return [row[0] for row in rows] if len(rows) <= _MAX_MATCHES else []


def exact_response(request, terms, project, service, matches, serialize):
    token, words = terms
    repository = getattr(service, "repository", None)
    if not callable(getattr(repository, "_read_connection", None)):
        return None
    try:
        ids = _lookup_ids(repository, project, token)
    except sqlite3.OperationalError as exc:
        _LOGGER.info("Revision shortcut unavailable (%s)", type(exc).__name__)
        return None
    if not ids:
        return None
    records = service.get_records(ids, project=project, include_storage_lifecycle=True)
    eligible = [
        record
        for record in records
        if matches(record, project=project, include_logs=False, include_archived=False)
        and token in _record_tokens(record)
    ]
    # A revision mentioned by several current records needs full ranking and conflict checks.
    if len(eligible) != 1 or not words <= _record_tokens(eligible[0]):
        return None
    record = with_conflicts(service, project, eligible)[0]
    memory = serialize(record)
    assessment = assess_answerability(request.query, [memory])
    if assessment["reason"] in {"missing_named_subjects", "revision_not_found"}:
        return None
    if not assessment["signals"].get("open_temporal_conflict"):
        assessment.update(status="confident", reason="unique_current_revision")
    else:
        assessment.update(status="weak", reason="open_temporal_conflict")
    return finalize_search_response(
        {
            "query": request.query,
            "total": 1,
            "limit": 1,
            "offset": 0,
            "memories": [memory],
            "filters": search_filters(request, resolve_history_scope("current")),
            "retrieval": {
                "mode": "sqlite-exact-revision",
                "semantic_projection_used": False,
            },
            "answerability": assessment,
            "side_effects": read_only_side_effects(),
        },
        request,
    )
