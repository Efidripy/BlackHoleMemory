"""Bounded, content-free review of current project knowledge.

A group is a read-time view. It neither alters the records nor authorizes a
merge. Review compares explicit assertions within one scope and records the
chronology of disagreements without endorsing either side.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
import re
from typing import Any

from .knowledge_claims import Claim, extract_claims
from .retrieval_evidence import strip_questions
from .temporal_contract import (
    TemporalValidationError,
    temporal_matches,
    temporal_timestamp,
)

_MAX_RECORDS = 5000
_MAX_CHARS = 32768
_MAX_REFS = 32
_MAX_LINES = 24
_ID = re.compile(r"[\w.:-]{1,160}")
_IGNORED = {
    "log",
    "error",
    "trace",
    "session-record",
    "question",
    "qa",
    "draft",
    "historical",
}
_SCOPE = (
    "environment",
    "env",
    "scope",
    "branch",
    "tenant",
    "region",
    "host",
    "version",
    "component",
    "domain",
)

_DECISIONS = {
    "architecture",
    "architectural-decision",
    "decision-log",
    "decision",
    "adr",
}


@dataclass(frozen=True)
class _Entry:
    identity: str
    revision: str | None
    supersedes: str | None
    observed: datetime | None
    scope: tuple[str, ...]
    kind: tuple[str, ...]
    body: str
    disputed: bool
    dated: bool
    claims: tuple[Claim, ...]

    def reference(self) -> dict[str, Any]:
        return {
            "memory_id": self.identity,
            "revision_id": self.revision,
            "observed_at": self.observed.isoformat() if self.observed else None,
        }


def _id(value: Any) -> str | None:
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def _entry(record: Mapping[str, Any], project: str, now: datetime) -> _Entry | None:
    meta = record.get("metadata")
    meta = meta if isinstance(meta, Mapping) else {}

    def field(name: str) -> Any:
        return record.get(name) if record.get(name) is not None else meta.get(name)

    identity = _id(record.get("source_id") or meta.get("source_id") or record.get("id"))
    if (
        not identity
        or field("project") != project
        or meta.get("project", project) != project
    ):
        return None
    for layer in (record, meta):
        if str(layer.get("lifecycle") or "active").lower() not in {
            "active",
            "validated",
        }:
            return None
        if any(
            layer.get(k)
            for k in (
                "archived_at",
                "tombstoned_at",
                "superseded_by",
                "superseded_by_revision_id",
                "historical",
                "is_historical",
            )
        ):
            return None
    kind = tuple(
        str(field(k) or "").casefold()
        for k in ("memory_type", "semantic_type", "event_role", "artifact_kind")
    )
    if _IGNORED.intersection(kind) or str(field("type") or "").casefold() in _IGNORED:
        return None
    raw = record.get("content") or record.get("memory")
    if not isinstance(raw, str) or len(raw) > _MAX_CHARS:
        return None
    source = strip_questions(raw.replace("\r\n", "\n"))
    body = source.strip()
    if not body:
        return None
    try:
        if not temporal_matches(record, as_of=now, include_temporal_unknown=True):
            return None
        observed = temporal_timestamp(
            field("observed_at") or field("updated_at") or field("created_at")
        )
    except (TemporalValidationError, ValueError, OverflowError):
        return None
    if observed and observed > now:
        return None
    # Do not silently override an explicit local scope with a different tag.
    if any(
        record.get(k) is not None and meta.get(k) is not None and record[k] != meta[k]
        for k in _SCOPE
    ):
        return None
    scope = tuple(str(field(k) or "").strip() for k in _SCOPE)
    dated = (
        observed is not None
        and bool(field("observed_at"))
        and field("observed_at_source")
        in (
            None,
            "explicit",
            "imported",
        )
    )
    return _Entry(
        identity,
        _id(field("revision_id") or field("current_revision_id")),
        _id(field("supersedes_revision_id")),
        observed,
        scope,
        kind,
        body,
        bool(field("open_temporal_conflict")),
        dated,
        extract_claims(source),
    )


def _collect(
    records: Iterable[Mapping[str, Any]], project: str
) -> tuple[list[_Entry], int, bool]:
    if not isinstance(project, str) or not project.strip() or project.strip() == "*":
        raise ValueError("explicit project required")
    now = datetime.now(timezone.utc)
    unique: dict[str, _Entry] = {}
    ambiguous: set[str] = set()
    count = 0
    for count, record in enumerate(islice(records, _MAX_RECORDS + 1), 1):
        if count > _MAX_RECORDS:
            break
        item = _entry(record, project, now)
        if item and unique.setdefault(item.identity, item) != item:
            ambiguous.add(item.identity)
    current = [item for key, item in unique.items() if key not in ambiguous]
    superseded = {item.supersedes for item in current if item.supersedes}
    eligible = [item for item in current if item.revision not in superseded]
    return eligible, min(count, _MAX_RECORDS), count > _MAX_RECORDS


@dataclass(frozen=True)
class _Conflict:
    kind: str
    members: list[_Entry]
    claims: dict[str, Claim]


def _conflicts(entries: list[_Entry]) -> list[_Conflict]:
    by_subject = defaultdict(list)
    for item in entries:
        for claim in item.claims:
            by_subject[item.scope, claim.kind, claim.subject].append((item, claim))
    result = []
    for (_, kind, _), rows in by_subject.items():
        positive = {c.value for _, c in rows if not c.denied}
        opposed = {c.value for _, c in rows if c.denied} & positive
        if not opposed and len(positive) < 2:
            continue
        members = [(e, c) for e, c in rows if not c.denied or c.value in opposed]
        result.append(
            _Conflict(
                kind, [e for e, _ in members], {e.identity: c for e, c in members}
            )
        )
    return result


def _disputed(conflicts: list[_Conflict]) -> set[str]:
    return {entry.identity for group in conflicts for entry in group.members}


def _opposed(a: Claim, b: Claim) -> bool:
    if a.denied != b.denied:
        return a.value == b.value
    return not a.denied and a.value != b.value


def _conflict_report(group: _Conflict) -> dict:
    entries = group.members
    claims = group.claims
    # Timestamps of edits and imports with unknown provenance do not date a decision.
    ordered = sorted(
        entries,
        key=lambda e: (
            e.observed if e.dated else datetime.min.replace(tzinfo=timezone.utc),
            e.identity,
        ),
    )
    latest = ordered[-1]
    claim = claims[latest.identity]
    selected = ordered[-_MAX_REFS:]
    if not any(_opposed(claim, claims[e.identity]) for e in selected):
        selected[0] = next(
            e for e in reversed(ordered) if _opposed(claim, claims[e.identity])
        )
    # A later assertion is evidence for review only. Ties, unverified dates
    # and open temporal disputes prevent even a tentative staleness label.
    dated = all(
        e.dated and not e.disputed and _DECISIONS.intersection(e.kind) for e in entries
    )
    outdated = []
    if dated and all(
        claims[e.identity].value == claim.value
        and claims[e.identity].denied == claim.denied
        for e in entries
        if e.observed == latest.observed
    ):
        outdated = [
            e.identity
            for e in selected
            if e.observed < latest.observed and _opposed(claim, claims[e.identity])
        ]
    timeline = [
        {
            **e.reference(),
            "observed_at": e.observed.isoformat() if e.dated else None,
            "line": claims[e.identity].line,
        }
        for e in selected
    ]
    return {
        "reason": "incompatible_explicit_values",
        "claim_type": group.kind,
        "review_required": True,
        "member_count": len(entries),
        "member_ids": [e.identity for e in reversed(selected)],
        "sources": list(reversed(timeline)),
        "timeline": timeline,
        "possible_outdated_ids": outdated,
        "truncated": len(entries) > _MAX_REFS,
    }


def conflicting_memory_ids(
    records: Iterable[Mapping[str, Any]], *, project: str
) -> set[str]:
    """Return all sides of high-precision conflicts in the supplied search pool."""
    entries, _, _ = _collect(records, project)
    return _disputed(_conflicts(entries))


def _ordered(group: list[_Entry]) -> list[_Entry]:
    return sorted(
        group,
        key=lambda x: (
            x.observed or datetime.min.replace(tzinfo=timezone.utc),
            x.identity,
        ),
    )


def _summary(group: list[_Entry], reason: str) -> dict[str, Any]:
    newest = list(reversed(_ordered(group)))[:_MAX_REFS]
    return {
        "reason": reason,
        "member_count": len(group),
        "member_ids": [e.identity for e in newest],
        "sources": [e.reference() for e in newest],
        "truncated": len(group) > _MAX_REFS,
    }


def _patterns(entries: list[_Entry]) -> list[list[_Entry]]:
    shared = defaultdict(dict)
    for entry in entries:
        for line in entry.body.splitlines()[:_MAX_LINES]:
            line = line.strip()
            if (
                32 <= len(line) <= 240
                and len(line.split()) >= 5
                and not line.endswith(("?", ":"))
            ):
                shared[entry.scope, line][entry.body] = entry
    # Identical copies count once. Multiple repeated lines from the same
    # supporting records yield one review item.
    unique = {}
    for bodies in shared.values():
        if len(bodies) >= 3:
            members = list(bodies.values())
            unique[tuple(sorted(e.identity for e in members))] = members
    return list(unique.values())


def _duplicate_groups(entries, conflicts):
    disputed = _disputed(conflicts)
    healthy = _ordered(
        [e for e in entries if not e.disputed and e.identity not in disputed]
    )
    by_body = defaultdict(list)
    for item in healthy:
        if (len(item.body) >= 12 and len(item.body.split()) >= 2) or item.claims:
            by_body[item.scope, item.kind, item.body].append(item)
    duplicates = [bucket for bucket in by_body.values() if len(bucket) > 1]
    return healthy, duplicates


def search_view(
    records: list[dict], *, project: str, hydrated: bool = False
) -> list[dict]:
    """Group current duplicates and qualify disagreements before pagination.

    Keep the first group's position and the newest member's identity. Records
    outside the conservative review policy pass through without consolidation.
    """
    if len(records) < 2:
        return records
    source = (item["_review_record"] for item in records) if hydrated else records
    entries, _, _ = _collect(source, project)
    conflicts = _conflicts(entries)
    disputed = _disputed(conflicts)
    _, duplicates = _duplicate_groups(entries, conflicts)
    canonical = {}
    groups = {}
    for group in duplicates:
        key = _ordered(group)[-1].identity
        groups[key] = _summary(group, "same_current_content")
        for entry in group:
            canonical[entry.identity] = key
    if not canonical and not disputed:
        return records

    def identity(item):
        return (
            item.get("source_id")
            or (item.get("metadata") or {}).get("source_id")
            or item.get("id")
        )

    indexed = {identity(item): item for item in records}
    result = []
    emitted = set()
    for item in records:
        key = identity(item)
        if key in canonical:
            key = canonical[key]
            if key in emitted:
                continue
            emitted.add(key)
            item = indexed[key]
            item = {
                **item,
                "metadata": {
                    **(item.get("metadata") or {}),
                    "consolidation": groups[key],
                },
            }
        elif key in disputed:
            item = {
                **item,
                "metadata": {**(item.get("metadata") or {}), "possible_conflict": True},
            }
        result.append(item)
    return result


def review_knowledge(
    records: Iterable[Mapping[str, Any]], *, project: str, limit: int = 50
) -> dict[str, Any]:
    """Return a review-only consolidation view without texts, values or source URIs."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    entries, inspected, truncated = _collect(records, project)
    conflicts = _conflicts(entries)
    healthy, duplicates = _duplicate_groups(entries, conflicts)
    patterns = _patterns(healthy)

    def reports(groups: list[list[_Entry]], reason: str) -> list[dict[str, Any]]:
        groups.sort(key=lambda group: (-len(group), min(e.identity for e in group)))
        return [_summary(group, reason) for group in groups[:limit]]

    groups = reports(duplicates, "same_current_content")
    for group in groups:
        group["canonical_id"] = group["member_ids"][0]
        group["history"] = list(reversed(group["sources"]))
    conflicts.sort(key=lambda c: (-len(c.members), c.kind, sorted(c.claims)))
    evidence = [_conflict_report(group) for group in conflicts[:limit]]
    output = {
        "groups": groups,
        "conflicts": evidence,
        "patterns": reports(patterns, "repeated_statement"),
    }
    summary = {
        "inspected": inspected,
        "eligible": len(entries),
        "skipped": inspected - len(entries),
        "duplicate_groups": len(duplicates),
        "duplicate_records": sum(len(group) - 1 for group in duplicates),
        "conflict_groups": len(conflicts),
        "reported_outdated_candidates": len(
            {key for group in evidence for key in group["possible_outdated_ids"]}
        ),
        "pattern_groups": len(patterns),
    }
    return {
        "schema_version": "bhm.knowledge-review.v1",
        "project": project,
        "summary": summary,
        "read_only": True,
        **output,
        "truncated": truncated
        or any(len(groups) > limit for groups in (duplicates, conflicts, patterns))
        or any(
            item["truncated"] for collection in output.values() for item in collection
        ),
    }
