"""Bounded, content-free review of current project knowledge.

A group is a read-time view. It neither alters the records nor authorizes a
merge. Only single, complete claims can establish conflicting values.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
import re
from typing import Any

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
_SETTING = re.compile(r"([\w][\w.-]{1,95})\s*=\s*([\w.-]{1,80})")
_PORT = re.compile(
    r"([\w.-]+(?: [\w.-]+){0,4}) (?:port|порт)\s*(?:[:=]|is|—)\s*(\d{1,5})", re.I
)
_STATUS = re.compile(
    r"([\w.-]+(?: [\w.-]+){0,5}) (?:is )?(enabled|disabled|включ[её]н[аоы]?|выключ[её]н[аоы]?|отключ[её]н[аоы]?)",
    re.I,
)
_CAVEAT = re.compile(
    r"\b(?:if|when|was|were|not|until|previously|should|example|если|был[аои]?|ранее|пример|не|когда|нужно)\b",
    re.I,
)
_SWITCHES = {
    "on": "on",
    "off": "off",
    "true": "on",
    "false": "off",
    "enabled": "on",
    "disabled": "off",
}
_GENERIC = {
    "port",
    "порт",
    "version",
    "status",
    "name",
    "project",
    "host",
    "path",
    "id",
    "value",
    "state",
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
    body = strip_questions(raw.replace("\r\n", "\n")).strip()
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
    scope = tuple(str(field(k) or "").strip() for k in _SCOPE)
    return _Entry(
        identity,
        _id(field("revision_id") or field("current_revision_id")),
        _id(field("supersedes_revision_id")),
        observed,
        scope,
        kind,
        body,
        bool(field("open_temporal_conflict")),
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


def _claim(body: str) -> tuple[str, str] | None:
    """No bag-of-words negation or inference from a shared title."""
    if len(body) > 200 or "\n" in body or _CAVEAT.search(body):
        return None
    text = body.removesuffix(".").strip()
    if match := _STATUS.fullmatch(text):
        subject, state = match.groups()
        subject = subject.casefold().removesuffix(" is")
        state = state.casefold()
        return subject.casefold(), "on" if state.startswith(
            "включ"
        ) or state == "enabled" else "off"
    if match := _PORT.fullmatch(text):
        subject, port = match.groups()
        if 0 < int(port) <= 65535:
            return subject.casefold() + "_port", str(int(port))
    if match := _SETTING.fullmatch(text):
        key, value = match.groups()
        if key.casefold() in _GENERIC or not any(c.isalpha() for c in key):
            return None
        if not any(c in key for c in "_.-") and value.casefold() not in _SWITCHES:
            return None
        return key.casefold(), _SWITCHES.get(value.casefold(), value)
    return None


def _conflicts(entries: list[_Entry]) -> list[list[_Entry]]:
    by_subject = defaultdict(lambda: defaultdict(list))
    for item in entries:
        claim = _claim(item.body)
        if claim:
            key, value = claim
            by_subject[item.scope, key][value].append(item)
    return [
        [entry for bucket in values.values() for entry in bucket]
        for values in by_subject.values()
        if len(values) > 1
    ]


def conflicting_memory_ids(
    records: Iterable[Mapping[str, Any]], *, project: str
) -> set[str]:
    """Return all sides of high-precision conflicts in the supplied search pool."""
    entries, _, _ = _collect(records, project)
    return {entry.identity for group in _conflicts(entries) for entry in group}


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
    disputed = {e.identity for group in conflicts for e in group}
    healthy = _ordered(
        [e for e in entries if not e.disputed and e.identity not in disputed]
    )
    by_body = defaultdict(list)
    for item in healthy:
        if (len(item.body) >= 12 and len(item.body.split()) >= 2) or _claim(item.body):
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
    disputed = {e.identity for group in conflicts for e in group}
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
    output = {
        "groups": groups,
        "conflicts": reports(conflicts, "incompatible_explicit_values"),
        "patterns": reports(patterns, "repeated_statement"),
    }
    summary = {
        "inspected": inspected,
        "eligible": len(entries),
        "skipped": inspected - len(entries),
        "duplicate_groups": len(duplicates),
        "duplicate_records": sum(len(group) - 1 for group in duplicates),
        "conflict_groups": len(conflicts),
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
