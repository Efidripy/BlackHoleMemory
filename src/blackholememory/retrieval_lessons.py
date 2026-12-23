"""Learn narrow, revision-bound retrieval hints from adjudicated misses.

Only the offline operator command writes a local artifact. Search never trains on
its own predictions, changes memory, or treats a relevance vote as a truth vote.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .filesystem_boundaries import read_bytes_safely, replace_bytes_safely
from .retrieval_evidence import strip_questions
from .retrieval_metrics import measurement_contract

_LOG = logging.getLogger(__name__)
_SCHEMA = "bhm.retrieval-lessons.v1"
_MAX_RULES = 256
_MAX_BYTES = 512 * 1024
_WORD = re.compile(r"[\w]+", re.UNICODE)
_STOP = set(
    "как что почему когда через чтобы можно нужно имени память какой какие запись записи для при where what when this that from with how does the".split()
)
_NEGATION = {"не", "без", "кроме", "никогда", "not", "without", "except", "never"}
_HEX = re.compile("[0-9a-f]{64}")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _features(text: str) -> set[str]:
    terms = set()
    for word in _WORD.findall(text.casefold().replace("ё", "е")):
        if word in _STOP or len(word) > 96:
            continue
        if not word.isdecimal() and len(word) < 3:
            continue
        # Fold long Russian case endings, never identifiers or version numbers.
        if len(word) >= 8 and re.fullmatch("[а-я]+", word):
            word = re.sub("(ами|ями|ого|ему|ому|ов|ах|ях|а|у|е|ы|и|ом)$", "", word)
        terms.add(word)
    return terms


def _query_terms(query: str) -> set[str]:
    if len(query) > 512 or _NEGATION.intersection(_WORD.findall(query.casefold())):
        return set()
    terms = _features(query)
    return terms if 2 <= len(terms) <= 24 else set()


def _identity(record):
    meta = record.get("metadata") or {}
    return record.get("source_id") or meta.get("source_id") or record.get("id")


def _version(record):
    meta = record.get("metadata") or {}
    revision = record.get("revision_id") or meta.get("revision_id")
    content = record.get("content") or record.get("memory")
    if not revision or not content:
        return None
    return _digest(str(revision) + "\0" + content)


def _eligible(record, project):
    meta = record.get("metadata") or {}
    return record.get("project", meta.get("project")) == project and all(
        str(layer.get("lifecycle") or "active") in {"active", "validated"}
        and not any(
            layer.get(k)
            for k in (
                "archived_at",
                "tombstoned_at",
                "open_temporal_conflict",
                "possible_conflict",
                "superseded_by_revision_id",
            )
        )
        and layer.get("event_role") != "trace"
        and layer.get("semantic_type") not in {"log", "error"}
        for layer in (record, meta)
    )


def learn_rule(
    query: str, positive: dict, misses: list[dict], project: str
) -> dict | None:
    """Contrast the missed source against the actual wrong candidates."""
    terms = _query_terms(query)
    if (
        not terms
        or not misses
        or not _eligible(positive, project)
        or not _version(positive)
    ):
        return None
    body = strip_questions(positive["content"])
    shared = terms & _features(body)
    negatives = Counter()
    for row in misses:
        if row.get("project") == project:
            negatives.update(terms & _features(strip_questions(row["content"])))
    anchors = {t for t in shared if "_" in t or any(c.isdigit() for c in t)}
    distinct = {t for t in shared if len(t) >= 5 and not negatives[t]} - anchors
    if not anchors:
        anchors = {t for t in shared if len(t) >= 6 and negatives[t]}
    if not anchors or not distinct or len(shared) < 3:
        return None
    # Reject scattered matches in long summaries and text that only occurs
    # in the generated question appendix.
    if not any(
        (part & anchors and part & distinct)
        for part in (_features(body[i : i + 400]) for i in range(0, len(body), 200))
    ):
        return None
    # Require the most specific discriminant while allowing a paraphrased verb.
    discriminator = max(distinct, key=lambda t: (len(t), t))
    required = (
        anchors | {discriminator} | {t for t in terms if any(c.isdigit() for c in t)}
    )
    if not required <= shared:
        return None
    return {
        "id": _identity(positive),
        "version": _version(positive),
        "required": sorted(map(_digest, required)),
        "shared": sorted(map(_digest, shared)),
    }


def train(service: Any, project: str, corpus: dict, report: dict) -> list[dict]:
    items = corpus["items"]
    contract = report["measurement"]
    if (
        not project.strip()
        or project in {"*", "global"}
        or corpus.get("schema") != "bhm.memory-golden.v1"
    ):
        raise ValueError("Invalid training scope")
    verified = measurement_contract(
        items,
        top=contract["top_k"],
        limit=contract["limit"],
        abstain=contract["abstain"],
        detail=contract["detail"],
        timeout=contract["timeout"],
    )
    if contract != verified or len(items) > 2000:
        raise ValueError("Mismatched or oversized training corpus")
    scores = {row["id"]: row for row in report["items"]}
    if len(scores) != len(report["items"]) or set(scores) != {i["id"] for i in items}:
        raise ValueError("Invalid report IDs")
    rules = []
    for item in items:
        result = scores[item["id"]]
        expected = set(item.get("expected_ids") or [])
        if (
            item.get("project") != project
            or item.get("projects")
            or not expected
            or result.get("passed") is not False
            or result.get("error")
            or result.get("degraded")
            or str(item.get("set") or "").strip().casefold()
            not in {"", "dev", "train", "development"}
        ):
            continue
        wrong = {
            row["id"]
            for row in result["top_details"][: contract["top_k"]]
            if row.get("id")
        }
        if not wrong or expected & wrong or len(expected) > 32:
            continue
        records = service.get_records(
            sorted(expected | wrong), project=project, include_storage_lifecycle=True
        )
        negatives = [r for r in records if _identity(r) in wrong]
        learned = [
            rule
            for r in records
            if _identity(r) in expected
            if (
                rule := learn_rule(
                    item.get("q") or item["query"], r, negatives, project
                )
            )
        ]
        if len(learned) == 1 and learned[0] not in rules:
            rules.append(learned[0])
    if len(rules) > _MAX_RULES:
        raise ValueError("Too many lessons")
    return rules


def artifact_path(runtime: Path, project: str) -> Path:
    return runtime / "retrieval-lessons" / (_digest(project) + ".json")


def _valid(rule):
    if (
        not isinstance(rule, dict)
        or not isinstance(rule.get("id"), str)
        or not re.fullmatch(r"[\w.:-]{1,160}", rule["id"])
    ):
        return False
    if not isinstance(rule.get("version"), str) or not _HEX.fullmatch(rule["version"]):
        return False
    for name in ("shared", "required"):
        values = rule.get(name)
        if (
            not isinstance(values, list)
            or not 2 <= len(values) <= 24
            or not all(isinstance(v, str) and _HEX.fullmatch(v) for v in values)
        ):
            return False
    return (
        len(set(rule["required"])) >= 2
        and len(set(rule["shared"])) >= 3
        and set(rule["required"]) <= set(rule["shared"])
    )


def lookup(runtime: Path, project: str, query: str) -> dict | None:
    """Select one unambiguous hint. Treat damaged or missing artifacts as absent."""
    terms = _query_terms(query)
    path = artifact_path(runtime, project)
    if not terms:
        return None
    try:
        if not path.is_file():
            return None
        data = json.loads(read_bytes_safely(path, max_bytes=_MAX_BYTES))
        if (
            not isinstance(data, dict)
            or data.get("schema") != _SCHEMA
            or data.get("project") != project
        ):
            return None
        rules = data["rules"]
        if not isinstance(rules, list) or len(rules) > _MAX_RULES:
            return None
        hashed = set(map(_digest, terms))
        strict = {_digest(t) for t in terms if "_" in t or any(c.isdigit() for c in t)}
        selected = {}
        for rule in rules:
            if not _valid(rule):
                return None
            shared = set(rule["shared"])
            if (
                set(rule["required"]) <= hashed
                and strict <= shared
                and len(shared & hashed) >= max(3, len(terms) * 0.6, len(shared) * 0.65)
            ):
                selected[rule["id"], rule["version"]] = rule
        return next(iter(selected.values())) if len(selected) == 1 else None
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        _LOG.info("Optional retrieval lesson unavailable (%s)", type(exc).__name__)
        return None


def review_candidates(runtime, project, query, records, hydrate, filters):
    from .knowledge_review import search_view

    # Execute both disk access and text review in the bounded worker, outside
    # the event loop. Never mutate the caller's list after cancellation.
    candidates = list(records)
    lesson = add_candidate(runtime, project, query, candidates, hydrate, filters)
    return lesson, search_view(candidates, project=project, hydrated=True)


def add_candidate(runtime, project, query, records, hydrate, filters):
    """Offer one reviewed candidate, subject to all ordinary SQLite filters."""
    lesson = lookup(runtime, project, query)
    if not lesson:
        return None
    for hit in records:
        if _identity(hit) == lesson["id"]:
            return (
                lesson if _eligible(hit.get("_review_record", hit), project) else None
            )
    candidate = {
        "id": lesson["id"],
        "score": 0.0,
        "metadata": {
            "source_id": lesson["id"],
            "project": project,
            "retrieval_route": "lesson",
        },
    }
    found = hydrate(
        [candidate], project_name=project, limit=1, review_scope=True, **filters
    )
    if (
        found
        and _version(found[0]) == lesson["version"]
        and _eligible(found[0]["_review_record"], project)
    ):
        records.extend(found)
        return lesson
    return None


def promote(records: list[dict], project: str, lesson: dict | None) -> list[dict]:
    if not lesson:
        return records
    for i, record in enumerate(records):
        if (
            _identity(record) != lesson["id"]
            or _version(record) != lesson["version"]
            or not _eligible(record, project)
        ):
            continue
        current = set(
            map(
                _digest,
                _features(
                    strip_questions(record.get("content") or record.get("memory"))
                ),
            )
        )
        if not set(lesson["shared"]) <= current:
            continue
        meta = {**(record.get("metadata") or {}), "reviewed_relevance": True}
        return [{**record, "metadata": meta}, *records[:i], *records[i + 1 :]]
    return records


def main():
    from .config import settings
    from .memory_service import SQLiteMemoryService
    from .runtime_storage import resolve_runtime_storage_config

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    runtime = settings.runtime_dir
    db = resolve_runtime_storage_config(runtime_dir=runtime).database_path
    service = SQLiteMemoryService(db)
    corpus = json.loads(read_bytes_safely(args.golden, max_bytes=4_000_000))
    report = json.loads(read_bytes_safely(args.report, max_bytes=32_000_000))
    rules = train(service, args.project, corpus, report)
    dest = artifact_path(runtime, args.project)
    applied = False
    if rules and args.apply:
        # Keep previous independent lessons, replacing a matching learned intent.
        if dest.exists():
            previous = json.loads(read_bytes_safely(dest, max_bytes=_MAX_BYTES))
            if (
                previous.get("schema") != _SCHEMA
                or previous.get("project") != args.project
                or not all(_valid(r) for r in previous["rules"])
            ):
                raise ValueError("Invalid previous artifact")
            replaced = {tuple(r["required"]) for r in rules}
            rules = [
                r for r in previous["rules"] if tuple(r["required"]) not in replaced
            ] + rules
        if len(rules) > _MAX_RULES or not all(_valid(r) for r in rules):
            raise ValueError("Invalid or oversized lesson set")
        data = {"schema": _SCHEMA, "project": args.project, "rules": rules}
        payload = json.dumps(data, sort_keys=True).encode()
        if len(payload) > _MAX_BYTES:
            raise ValueError("Lesson artifact exceeds limit")
        if dest.exists():
            old = read_bytes_safely(dest, max_bytes=_MAX_BYTES)
            if old != payload:
                replace_bytes_safely(dest.with_suffix(".previous.json"), old)
        replace_bytes_safely(dest, payload)
        applied = True
    print(json.dumps({"rules": len(rules), "applied": applied}))


if __name__ == "__main__":
    main()
