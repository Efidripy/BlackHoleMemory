"""Reuse canonical digests only after checking every SQLite source row again."""

from __future__ import annotations

import hashlib
import marshal
from collections import OrderedDict
from collections.abc import Callable, Sequence
from contextlib import closing
from threading import Lock
from typing import Any

# Values are checksums only. Never keep records, connections, routes or timestamps.
_VALUES: OrderedDict[bytes, str] = OrderedDict()
_LOCK = Lock()
_MAX_GROUPS = 64


def source_digest(
    repository: Any,
    projects: Sequence[str],
    calculate: Callable[[list], str],
    *,
    reuse_verified_rows: bool,
) -> str:
    """Preserve the generation contract including metadata-only and lifecycle changes."""
    if not reuse_verified_rows:
        memories = [
            memory
            for project in projects
            for memory in repository.list_memories(
                project=project,
                include_archived=True,
                include_tombstoned=True,
                limit=10_000,
            )
        ]
        return calculate(memories)

    # Read a consistent snapshot. Always validate the live binding separately.
    # Marshal only encodes SQLite scalar tuples here. No deserialization or persistent data.
    fingerprint = hashlib.sha256()
    rows = []
    query = repository._joined_memory_query(" WHERE m.project = ?") + (
        " ORDER BY m.updated_at DESC, m.memory_id LIMIT 10000"
    )
    with closing(repository._read_connection()) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for project in projects:
            cursor = db.execute(query, (project,))
            fingerprint.update(
                marshal.dumps((project, tuple(c[0] for c in cursor.description)), 2)
            )
            for row in cursor:
                fingerprint.update(marshal.dumps(tuple(row), 2))
                rows.append(row)
    key = fingerprint.digest()
    with _LOCK:
        if key in _VALUES:
            _VALUES.move_to_end(key)
            return _VALUES[key]

    # Reuse the repository decoder and generation planner on a miss. A malformed
    # row must fail closed even when the previous generation was healthy.
    result = calculate([repository._joined_memory_row_to_model(row) for row in rows])
    with _LOCK:
        _VALUES[key] = result
        _VALUES.move_to_end(key)
        while len(_VALUES) > _MAX_GROUPS:
            _VALUES.popitem(last=False)
    return result
