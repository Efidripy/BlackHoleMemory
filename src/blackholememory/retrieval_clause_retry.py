"""Bounded recovery of a missing clause within the original project and budget."""

from __future__ import annotations

from datetime import datetime, timezone

from .retrieval_clause_sources import identity, same_passage, usable
from .retrieval_parts import _coverage


def supporting_rows(parts, part, rows, project):
    """Keep local evidence distinct from a lexical or vector nomination."""
    now = datetime.now(timezone.utc)
    eligible = [row for row in rows[:8] if identity(row) and usable(row, project, now)]
    index = parts.index(part)
    return [
        row
        for row, proof in zip(eligible, _coverage(parts, eligible), strict=True)
        if index in proof
    ]


def retry_target(parts, missing, results, project, supported):
    """Visit one more page only if another clause already has a verified answer."""
    eligible = []
    for part, (rows, status, total) in zip(missing, results, strict=True):
        if status != "completed":
            continue
        if supporting_rows(parts, part, rows, project):
            supported = True
        elif len(rows) == 8 and type(total) is int and total > 8:
            eligible.append(part)
    return eligible[0] if eligible and supported else None


def extend_batch(parts, part, project, first, second, existing):
    """Only add a new verified source. Never replace a passage with a stale copy."""
    seen = {identity(row) for row in first}
    originals = {identity(row): row for row in existing}
    now = datetime.now(timezone.utc)
    for row in supporting_rows(parts, part, second, project):
        original = originals.get(identity(row))
        if original is not None and (
            not usable(original, project, now) or not same_passage(original, row)
        ):
            continue
        if identity(row) not in seen:
            return [row, *first[:7]]
    return first


def bounded_additions(parts, rows):
    """Keep the first proof per clause even across six eight-hit batches."""
    if len(rows) <= 16:
        return rows
    preferred = {}
    for start in range(0, len(rows), 8):
        page = rows[start : start + 8]
        for index, support in enumerate(_coverage(parts, page), start):
            for part in support:
                preferred.setdefault(part, index)
    positions = set(preferred.values())
    return [row for i, row in enumerate(rows) if i in positions] + [
        row for i, row in enumerate(rows) if i not in positions
    ][: 16 - len(positions)]
