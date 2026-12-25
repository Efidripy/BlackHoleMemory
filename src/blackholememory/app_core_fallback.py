"""Domain module app_core_fallback: moved out of app.py (FIX-017). Cross-module calls go through module attributes."""

from __future__ import annotations

import time
import asyncio
import json
import logging
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from fastapi import HTTPException
from . import app_runtime as rt
from .app_runtime import ResponseTimeout, _env_float, _env_int
from .config import settings
from .retrieval_authority import current_metadata, with_conflicts
from .retrieval_budget import rerank_in_budget
from .retrieval_corroboration import missing_identifiers, protect_joint_leader
from .retrieval_parts import split_parts
from .retrieval_language import vector_query
from .retrieval_evidence import prioritize_revision
from .retrieval_policy import lookup_parts, merge_parts, order_results, prepare_review, review_pool
from .retrieval_clause_hints import find_suggestions
from .retrieval_trace import rank_receipt, source_positions
from .retrieval_recall import candidate_limit, shortlist
from .retrieval_contours import _TimedRetrievalContour, _federated_contour_trace
from .retrieval_clauses import restore_complements
from .retrieval_review_slots import reserve_work_records, retain_direct_pair
from .resource_limits import BHM_FEDERATED_EMBEDDING_PREPARATION_TIMEOUT_SECONDS, BHM_FEDERATED_RETRIEVAL_CONTOUR_TIMEOUT_SECONDS
from .embedding_cache import EmbeddingCache, embedding_cache_key, embed_query_with_cache
from .mem0_adapter import get_project_mem0_memory, storage_runtime_state
from .project_registry import normalize_project_key
from .retrieval_filters import build_candidate_filters
from .exact_identifier_retrieval import ExactIdentifierIndex, build_exact_identifier_hits, exact_identifier_enabled, exact_identifier_tokens
from .typed_memory_contract import TypedMemoryContractUnavailable, typed_memory_capability_available, require_typed_memory_contract, typed_memory_contract_enabled
from .temporal_contract import TemporalContractUnavailable, TemporalValidationError, normalize_temporal_fields, normalize_temporal_timestamp, require_temporal_contract, temporal_intent_requested
from . import app_core_memory_base as app_core
from . import app_core_graph
from . import app_core_hit
from .retrieval_rank_tuning import (
    cap_checkpoints_in_top,
    demote_near_duplicates,
    length_normalized,
    search_include_checkpoints_enabled,
)

from . import llm_rerank, retrieval_lessons, retrieval_admission as admission
from .search_embedder import search_embedder

_LOGGER = logging.getLogger(__name__)

def _search_candidate_pool() -> int:
    value = _env_int("BHM_SEARCH_CANDIDATE_POOL", 20)
    return value if 10 <= value <= 200 else 20


# Provider SDK calls are synchronous and may outlive the response deadline.
# Never put those calls on asyncio's shared default executor: a few cold or
# wedged embedding/Qdrant requests there can starve health, telemetry and
# recovery probes. Search callers wait in a bounded queue before dispatch.
_RETRIEVAL_PROVIDER_WORKERS = _env_int("BHM_RETRIEVAL_PROVIDER_WORKERS", 4, 1)


_RETRIEVAL_PROVIDER_EXECUTOR = ThreadPoolExecutor(
    max_workers=_RETRIEVAL_PROVIDER_WORKERS,
    thread_name_prefix="bhm-retrieval-provider",
)


_RETRIEVAL_PROVIDER_SLOTS = threading.BoundedSemaphore(_RETRIEVAL_PROVIDER_WORKERS)


_FALLBACK_MODE_ENV = "BHM_FALLBACK_MODE"


_TELEMETRY_INTERVAL_SECONDS = 2.5


_FALLBACK_GRACE_ACTIVE_UNTIL = 0.0


class EmbeddingPreparationTimeout(ResponseTimeout):
    """A bounded federated query embedding did not complete in time."""


class RetrievalProviderCapacityExceeded(ResponseTimeout):
    """All bounded provider slots are occupied by still-running SDK calls."""


_EMBEDDING_CACHE_MAX_ENTRIES = _env_int("BHM_EMBEDDING_CACHE_MAX_ENTRIES", 256, 1)


_EMBEDDING_CACHE_TTL_SECONDS = _env_float("BHM_EMBEDDING_CACHE_TTL_SECONDS", 300.0, 0.1)


_QUERY_EMBEDDING_CACHE = EmbeddingCache(
    max_entries=_EMBEDDING_CACHE_MAX_ENTRIES,
    ttl_seconds=_EMBEDDING_CACHE_TTL_SECONDS,
)


def _configured_fallback_mode() -> str:
    value = os.getenv(_FALLBACK_MODE_ENV, "explicit").strip().lower()
    return value if value in {"explicit", "disabled"} else "disabled"


def _fallback_grace_active() -> bool:
    return time.monotonic() < _FALLBACK_GRACE_ACTIVE_UNTIL


def _mcp_registry_snapshot_path() -> Path:
    configured = os.getenv("BHM_MCP_RUNTIME_DIR", "").strip()
    if configured:
        return Path(configured) / "registry.json"
    return settings.runtime_dir / "mcp" / "registry.json"


def _read_json_snapshot(path: Path) -> Any:
    try:
        if not path.exists():
            return None
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        return json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return None


def _safe_fallback_provider_warmup() -> dict[str, Any]:
    status = rt._get_provider_warmup_status()
    return {
        "enabled": bool(status.get("enabled")),
        "ready": bool(status.get("ready")),
        "attempts": int(status.get("attempts") or 0),
        "updated_at": str(status.get("updated_at") or ""),
        "embedding_warmup_enabled": bool(status.get("embedding_warmup_enabled")),
        "embedding_ready": bool(status.get("embedding_ready")),
        "embedding_attempts": int(status.get("embedding_attempts") or 0),
        "embedding_phase": str(status.get("embedding_phase") or ""),
        "memory_warmup_enabled": bool(status.get("memory_warmup_enabled")),
        "memory_ready": bool(status.get("memory_ready")),
        "memory_projects_count": len(status.get("memory_projects") or []),
        "memory_skipped_projects_count": len(status.get("memory_skipped_projects") or []),
        "memory_phase": str(status.get("memory_phase") or ""),
        "error_present": any(
            bool(status.get(key))
            for key in ("last_error", "embedding_last_error", "memory_last_error")
        ),
    }


def _safe_fallback_storage() -> dict[str, Any]:
    state = storage_runtime_state().as_dict()
    return {
        "configured_mode": state.get("configured_mode"),
        "backend": state.get("backend"),
        "readiness": state.get("readiness"),
        "reason": state.get("reason"),
        "database_exists": bool(state.get("database_exists")),
        "database_schema_ready": bool(state.get("database_schema_ready")),
        "parity_confirmed": bool(state.get("parity_confirmed")),
        "writer_offline_confirmed": bool(state.get("writer_offline_confirmed")),
    }


def _fallback_grace_stage(reason: Exception) -> str:
    """Return a bounded, content-free phase for a degraded read response."""

    if isinstance(reason, EmbeddingPreparationTimeout):
        return "embedding_preparation"
    if isinstance(reason, ResponseTimeout):
        return "retrieval_contour"
    if isinstance(reason, ConnectionError):
        return "provider_transport"
    if isinstance(reason, HTTPException):
        return "provider_http"
    return "unknown"


def _fallback_grace_meta(route: str, reason: Exception) -> dict[str, Any]:
    global _FALLBACK_GRACE_ACTIVE_UNTIL
    _FALLBACK_GRACE_ACTIVE_UNTIL = time.monotonic() + (_TELEMETRY_INTERVAL_SECONDS * 2)
    print("[WARN] MCP transport slow, serving data from Fallback Grace disk snapshot", flush=True)
    return {
        "enabled": True,
        "mode": "degraded",
        "policy": _configured_fallback_mode(),
        "read_only": True,
        "route": route,
        "stage": _fallback_grace_stage(reason),
        "reason": type(reason).__name__,
        "registry": _read_json_snapshot(_mcp_registry_snapshot_path()),
        "provider_warmup": _safe_fallback_provider_warmup(),
        "storage": _safe_fallback_storage(),
    }


def _require_typed_memory_boundary(
    *,
    memory_class: app_core_hit.MemoryClass | str | None = None,
    event_role: app_core_hit.MemoryEventRole | str | None = None,
) -> None:
    """Reject typed intent until the additive contract is operator-enabled."""

    if memory_class is None and event_role is None:
        return
    try:
        require_typed_memory_contract(
            capability_available=typed_memory_capability_available(rt._memory_service().path)
        )
    except (TypedMemoryContractUnavailable, OSError, sqlite3.Error) as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "typed_memory_contract_unavailable",
                "feature_flag": "BHM_TYPED_MEMORY_CONTRACT_ENABLED",
                "enabled": typed_memory_contract_enabled(),
                "reason": str(exc),
            },
        ) from exc


def _typed_projection_pushdown_ready() -> bool:
    """Return the explicit operator gate for equality pushdown into Qdrant."""

    raw = str(os.getenv("BHM_TYPED_MEMORY_PROJECTION_READY", "false") or "").strip().casefold()
    if raw not in {"1", "true", "yes", "on"}:
        return False
    if not typed_memory_contract_enabled():
        return False
    try:
        return typed_memory_capability_available(rt._memory_service().repository.path)
    except (OSError, sqlite3.Error):
        return False


def _require_temporal_memory_boundary(
    *,
    as_of: str | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    include_temporal_unknown: bool = False,
    write_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    fields = dict(write_fields or {})
    requested = temporal_intent_requested(
        as_of=as_of,
        valid_from=valid_from,
        valid_to=valid_to,
        include_temporal_unknown=True if include_temporal_unknown else None,
        **fields,
    )
    if not requested:
        return {}
    try:
        require_temporal_contract(
            capability_available=app_core_graph._temporal_capability_available_for_runtime()
        )
        if fields:
            return normalize_temporal_fields({"metadata": fields})
        normalize_temporal_timestamp(as_of, "as_of", allow_none=False) if as_of is not None else None
        normalize_temporal_timestamp(valid_from, "query_valid_from")
        normalize_temporal_timestamp(valid_to, "query_valid_to")
        if valid_from is not None and valid_to is not None and normalize_temporal_timestamp(valid_from, "query_valid_from") >= normalize_temporal_timestamp(valid_to, "query_valid_to"):
            raise TemporalValidationError("query_valid_from must be earlier than query_valid_to")
        return {}
    except (TemporalContractUnavailable, TemporalValidationError, OSError, sqlite3.Error) as exc:
        code = str(exc)
        status = 409 if isinstance(exc, TemporalContractUnavailable) else 422
        raise HTTPException(status_code=status, detail={"code": code}) from exc


def _effective_search_project(project: str | None) -> str:
    """Resolve one fail-closed project scope for public memory search.

    Missing project input means the configured default project, never an
    unscoped search. ``global`` is a reserved storage contour, not a public
    tenant/project selector; global points are queried only as a secondary
    contour and are still filtered by the requested project.
    """

    raw_project = str(project or "").strip()
    candidate = rt._canonical_project(raw_project or settings.qdrant_collection)
    if normalize_project_key(candidate) == "global":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "global_scope_requires_explicit_internal_capability",
                "message": "global is a reserved BHM contour and is not a public project search scope",
            },
        )
    return candidate


def _cached_query_embedding(memory: Any, query: str) -> Any:
    model_key = f"{settings.mem0_embedding_model}:{settings.mem0_embedding_dims}"
    remaining = admission.remaining()
    embedder = memory.embedding_model if remaining is None else search_embedder(memory.embedding_model, remaining)
    vector, _cache_hit = embed_query_with_cache(
        embedder,
        f"{os.environ.get('BHM_QUERY_EMBED_PREFIX', '')}{query}",
        model_key=model_key,
        cache=_QUERY_EMBEDDING_CACHE,
    )
    return vector


def _consume_late_read_worker(task: asyncio.Task[Any]) -> None:
    """Consume a detached read worker so its eventual exception is not lost."""

    try:
        task.result()
    except (asyncio.CancelledError, Exception):  # broad: consume late timed-out worker completion
        pass


async def _run_bounded_provider_call(worker: Any, /, *args: Any, **kwargs: Any) -> Any:
    return await admission.submit(
        _RETRIEVAL_PROVIDER_EXECUTOR, _RETRIEVAL_PROVIDER_SLOTS,
        RetrievalProviderCapacityExceeded, worker, *args, **kwargs,
    )


async def _prepare_federated_query_embedding(project_name: str, query: str) -> tuple[Any, float]:
    """Prepare one reusable embedding without letting a cold provider block search.

    The provider is synchronous, so a timed-out thread cannot be stopped safely.
    The caller detaches from it after the bounded response deadline and follows
    the established explicit fallback-grace route.  The late read result is
    consumed and is never used to alter storage, ranking, or the response.
    """

    started = time.perf_counter()

    model_key = f"{settings.mem0_embedding_model}:{settings.mem0_embedding_dims}"
    prefixed_query = f"{os.environ.get('BHM_QUERY_EMBED_PREFIX', '')}{query}"
    key = embedding_cache_key(prefixed_query, model_key)

    def prepare() -> Any:
        # A concurrent worker may have filled the cache while we queued.
        if (cached := _QUERY_EMBEDDING_CACHE.get(key)) is not None:
            return cached
        memory = get_project_mem0_memory(project_name)
        return _cached_query_embedding(memory, query)

    async def dispatch() -> Any:
        # Keep the stage deadline and timing even when no SDK slot is needed.
        if (cached := _QUERY_EMBEDDING_CACHE.get(key)) is not None:
            return cached
        return await _run_bounded_provider_call(prepare)

    embedding = await admission.call(
        "embedding_preparation", BHM_FEDERATED_EMBEDDING_PREPARATION_TIMEOUT_SECONDS,
        dispatch, _consume_late_read_worker, EmbeddingPreparationTimeout,
    )
    return embedding, (time.perf_counter() - started) * 1000.0


def _strict_retrieval_hits(
    hits: list[dict],
    *,
    project_name: str,
    memory_type: str | None = None,
    memory_class: app_core_hit.MemoryClass | str | None = None,
    event_role: app_core_hit.MemoryEventRole | str | None = None,
    concepts: list[str] | None = None,
    files: list[str] | None = None,
    domain: str | None = None,
    semantic_type: str | None = None,
    priority: str | None = None,
    as_of: str | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    include_temporal_unknown: bool = False,
    include_archived: bool = False,
    include_logs: bool = False,
    include_historical: bool = False,
    freshness_days: int | None = None,
    limit: int = 10,
    review_scope: bool = False,
) -> list[dict]:
    """Only SQLite owns content, lifecycle, project and typed-filter decisions."""
    hit_ids: dict[int, str] = {}
    for index, hit in enumerate(hits):
        metadata = hit.get("metadata") if isinstance(hit.get("metadata"), Mapping) else {}
        source_id = str(
            metadata.get("source_id")
            or hit.get("source_id")
            or hit.get("id")
            or ""
        ).strip()
        if source_id:
            hit_ids[index] = source_id
    source_ids = list(dict.fromkeys(hit_ids.values()))
    if not source_ids:
        return []

    service = rt._memory_service()
    project = rt._canonical_project(project_name)
    records = service.get_records(source_ids, project=project)
    authoritative = {
        str(record.get("source_id") or record.get("id") or ""): record
        for record in with_conflicts(service, project, records)
    }
    accepted: list[dict] = []
    for index, hit in enumerate(hits):
        source_id = hit_ids.get(index)
        record = authoritative.get(source_id or "")
        if record is None or not app_core_hit._memory_matches_filters(
            record,
            project=project_name,
            memory_type=memory_type,
            memory_class=memory_class,
            event_role=event_role,
            concepts=concepts,
            files=files,
            domain=domain,
            semantic_type=semantic_type,
            priority=priority,
            as_of=as_of,
            valid_from=valid_from,
            valid_to=valid_to,
            include_temporal_unknown=include_temporal_unknown,
            include_archived=include_archived,
            include_logs=include_logs,
            include_historical=include_historical,
            freshness_days=freshness_days,
        ):
            continue
        enriched = dict(hit)
        if review_scope:
            enriched["_review_record"] = record
        metadata = current_metadata(hit, record)
        enriched.pop("title", None)
        authoritative_metadata = dict(record.get("metadata") or {})
        metadata.update(
            {
                "source_id": source_id,
                "project": record.get("project"),
                "memory_type": record.get("memory_type"),
                "memory_class": app_core._effective_memory_class(record),
                "memory_class_source": record.get("memory_class_source")
                or authoritative_metadata.get("memory_class_source"),
                "memory_class_confidence": record.get("memory_class_confidence")
                if record.get("memory_class_confidence") is not None
                else authoritative_metadata.get("memory_class_confidence"),
                "event_role": app_core._effective_event_role(record),
                "event_role_version": record.get("event_role_version")
                or authoritative_metadata.get("event_role_version")
                or app_core.EVENT_ROLE_SCHEMA_VERSION,
                "lifecycle": app_core._memory_lifecycle(record),
                "revision_id": record.get("revision_id") or authoritative_metadata.get("revision_id"),
                "content_sha256": record.get("content_sha256")
                or authoritative_metadata.get("content_sha256"),
                "observed_at": record.get("observed_at") or authoritative_metadata.get("observed_at"),
                "observed_at_source": record.get("observed_at_source")
                or authoritative_metadata.get("observed_at_source"),
                "valid_from": record.get("valid_from") or authoritative_metadata.get("valid_from"),
                "valid_to": record.get("valid_to") or authoritative_metadata.get("valid_to"),
                "open_interval": record.get("open_interval")
                if record.get("open_interval") is not None
                else authoritative_metadata.get("open_interval"),
                "supersedes_revision_id": record.get("supersedes_revision_id")
                or authoritative_metadata.get("supersedes_revision_id"),
                "source_episode_id": record.get("source_episode_id")
                or authoritative_metadata.get("source_episode_id"),
                "source_uri": record.get("source_uri") or authoritative_metadata.get("source_uri"),
                "source_digest": record.get("source_digest") or authoritative_metadata.get("source_digest"),
                "upsert_key": record.get("upsert_key") or authoritative_metadata.get("upsert_key"),
            }
        )
        enriched["metadata"] = metadata
        enriched["source_id"] = source_id
        enriched["content"] = record.get("content")
        enriched["memory"] = record.get("content")
        accepted.append(enriched)
    return accepted[: max(int(limit), 1)]


def _attach_upsert_keys(hits: list[dict], project_name: str) -> list[dict]:
    """Fill metadata.upsert_key for a result page; the projection payload does not carry it."""

    missing: dict[str, dict] = {}
    for hit in hits:
        metadata = hit.get("metadata") if isinstance(hit.get("metadata"), Mapping) else {}
        source_id = str(metadata.get("source_id") or hit.get("source_id") or hit.get("id") or "").strip()
        if source_id and not metadata.get("upsert_key"):
            missing[source_id] = hit
    if not missing:
        return hits
    try:
        records = rt._memory_service().get_records(list(missing), project=rt._canonical_project(project_name))
    except Exception:  # best effort: the key is informational and must not fail a search
        return hits
    for record in records:
        key = (record.get("metadata") or {}).get("upsert_key") or record.get("upsert_key")
        hit = missing.get(str(record.get("source_id") or record.get("id") or ""))
        if key and hit is not None:
            hit["metadata"] = {**(hit.get("metadata") or {}), "upsert_key": key}
    return hits


def _attach_titles(hits: list[dict], project_name: str) -> list[dict]:
    """Fill the output title from SQLite; after ranking, since titles in ranking lost 6 eval questions."""

    by_source_id: dict[str, list[dict]] = {}
    for hit in hits:
        metadata = hit.get("metadata") if isinstance(hit.get("metadata"), Mapping) else {}
        source_id = str(metadata.get("source_id") or hit.get("source_id") or hit.get("id") or "").strip()
        if source_id:
            by_source_id.setdefault(source_id, []).append(hit)
    if not by_source_id:
        return hits
    try:
        records = rt._memory_service().get_records(list(by_source_id), project=rt._canonical_project(project_name))
    except Exception:  # best effort: a missing title lowers ranking quality but must not fail a search
        return hits
    for record in records:
        title = record.get("title") or (record.get("metadata") or {}).get("raw_title")
        if title:
            for hit in by_source_id.get(str(record.get("source_id") or record.get("id") or ""), []):
                hit["metadata"] = {**(hit.get("metadata") or {}), "raw_title": title}
                hit["title"] = title
    return hits


@dataclass(frozen=True)
class FederatedSearchOutcome:
    """Backward-compatible federated result plus content-free contour timing."""

    hits: list[dict]
    total: int
    contour_trace: dict[str, Any]

    def __iter__(self):
        """Preserve the established ``hits, total = await federated_search`` API."""

        yield self.hits
        yield self.total


async def _run_timed_retrieval_contour(name: str, worker: Any, /, *args: Any, **kwargs: Any) -> _TimedRetrievalContour:
    """Run one read-only contour with a bounded response deadline.

    The Mem0/Qdrant client is synchronous and an in-flight SDK call cannot be
    forcefully cancelled from this async boundary.  The deadline therefore
    protects the caller and lets the sibling contour/fallback proceed; a late
    worker result is deliberately consumed without becoming a response.
    """

    started = time.perf_counter()
    try:
        result = await admission.call(
            name, BHM_FEDERATED_RETRIEVAL_CONTOUR_TIMEOUT_SECONDS,
            lambda: _run_bounded_provider_call(worker, *args, **kwargs),
            _consume_late_read_worker, TimeoutError,
        )
        return _TimedRetrievalContour(
            name=name,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            result=result,
        )
    except TimeoutError as exc:
        return _TimedRetrievalContour(
            name=name,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            error=exc,
            timed_out=True,
        )
    except Exception as exc:  # broad: retrieval contour reports failures as data
        _LOGGER.warning("Retrieval contour failed (%s)", type(exc).__name__)
        return _TimedRetrievalContour(
            name=name,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            error=exc,
        )


def _build_exact_identifier_hits(
    *,
    query: str,
    project_name: str,
    candidate_count: int,
    memory_type: str | None,
    memory_class: app_core_hit.MemoryClass | str | None,
    event_role: app_core_hit.MemoryEventRole | str | None,
    domain: str | None,
    semantic_type: str | None,
    priority: str | None,
    as_of: str | None,
    valid_from: str | None,
    valid_to: str | None,
    include_temporal_unknown: bool,
    include_archived: bool,
    include_logs: bool,
    include_historical: bool,
) -> tuple[list[dict], str]:
    """Build and hydrate the opt-in exact lane from bounded SQLite candidates.

    The SQLite route is an operator-migrated project/token access index only.
    Hydration and Python token/filter checks remain authoritative, so a stale
    candidate or cross-project ID cannot become a result.
    This synchronous local worker overlaps its SQLite work with independent
    embedding/vector contours instead of extending their end-to-end tail.
    """

    service = rt._memory_service()
    candidate_ids: list[str] = []
    for token in exact_identifier_tokens(query, query=True):
        for source_id in service.find_exact_identifier_candidate_ids(
            project_name,
            token,
            limit=candidate_count - len(candidate_ids),
        ):
            if source_id not in candidate_ids:
                candidate_ids.append(source_id)
            if len(candidate_ids) >= candidate_count:
                break
        if len(candidate_ids) >= candidate_count:
            break
    authoritative_records = service.get_records(candidate_ids, project=project_name)
    exact_index = ExactIdentifierIndex.build(
        authoritative_records,
        include_record=lambda record: app_core_hit._memory_matches_filters(
            record,
            project=project_name,
            memory_type=memory_type,
            memory_class=memory_class,
            event_role=event_role,
            include_archived=include_archived,
            include_logs=include_logs,
            include_historical=include_historical,
            domain=domain,
            semantic_type=semantic_type,
            priority=priority,
            as_of=as_of,
            valid_from=valid_from,
            valid_to=valid_to,
            include_temporal_unknown=include_temporal_unknown,
        ),
    )
    exact_source_ids = exact_index.lookup(query, project=project_name, limit=candidate_count)
    hits = build_exact_identifier_hits(
        authoritative_records,
        exact_source_ids,
        project=project_name,
    )
    snapshot_digest = exact_index.snapshot_digest
    for hit in hits:
        hit.setdefault("metadata", {})["exact_identifier_snapshot_digest"] = snapshot_digest
    return hits, snapshot_digest


def _build_alias_hits(*, query: str, project_name: str, candidate_count: int, **filters) -> tuple[list[dict], str]:
    from .alias_index import alias_tokens

    service = rt._memory_service()
    ids = service.find_alias_candidate_ids(project_name, alias_tokens(query), limit=candidate_count)
    records = service.get_records(ids, project=project_name, include_storage_lifecycle=True)
    accepted = [record for record in records
                if str(record.get("lifecycle") or "active").casefold() == "active"
                and str(record.get("project") or "") == project_name
                and str(record.get("semantic_type") or (record.get("metadata") or {}).get("semantic_type") or "").casefold() not in {"log", "error"}
                and app_core_hit._memory_matches_filters(record, project=project_name, **filters)]
    hits = build_exact_identifier_hits(accepted, ids, project=project_name)
    for hit in hits:
        metadata = hit.setdefault("metadata", {})
        metadata.pop("exact_identifier_snapshot_digest", None)
        metadata["alias_lane"] = True
        metadata["retrieval_route"] = "alias"
    return hits, ""


@admission.search_scope
async def federated_search(
    query: str,
    project_name: str,
    limit: int = 5,
    offset: int = 0,
    *,
    memory_type: str | None = None,
    memory_class: app_core_hit.MemoryClass | str | None = None,
    event_role: app_core_hit.MemoryEventRole | str | None = None,
    concepts: list[str] | None = None,
    files: list[str] | None = None,
    domain: str | None = None,
    semantic_type: str | None = None,
    priority: str | None = None,
    as_of: str | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    include_temporal_unknown: bool = False,
    include_archived: bool = False,
    include_logs: bool = False,
    include_historical: bool = False,
    include_graph_expansion: bool = True,
    include_global: bool = True,
    include_rerank: bool = True,
) -> FederatedSearchOutcome:
    started = time.perf_counter()
    _require_typed_memory_boundary(memory_class=memory_class, event_role=event_role)
    _require_temporal_memory_boundary(
        as_of=as_of,
        valid_from=valid_from,
        valid_to=valid_to,
        include_temporal_unknown=include_temporal_unknown,
    )
    project_name = _effective_search_project(project_name)
    include_historical = include_historical or (
        (event_role.value if isinstance(event_role, app_core_hit.MemoryEventRole) else str(event_role or "").strip().casefold())
        == app_core_hit.MemoryEventRole.TRACE.value
    )
    page_limit = max(min(limit, 200), 1)
    page_offset = max(offset, 0)
    typed_filter_requested = memory_class is not None or event_role is not None
    temporal_filter_requested = (
        as_of is not None
        or valid_from is not None
        or valid_to is not None
        or include_temporal_unknown
    )
    # Typed/temporal retrieval is an authoritative memory query.  Do not fan
    # it out through the code-graph JSON (which is a separate, rebuildable
    # surface and can be very large); graph expansion is reserved for the
    # normal unfiltered context path.
    if typed_filter_requested or temporal_filter_requested or include_historical:
        include_graph_expansion = False
    pushdown_ready = _typed_projection_pushdown_ready() if typed_filter_requested else False
    # Legacy projections may lack typed payload fields.  Keep a bounded wide
    # pool until an operator has proven V2 parity; final filtering remains
    # SQLite-authoritative and therefore cannot silently lose rare classes.
    candidate_count = max(
        page_limit + page_offset,
        (
            max(_search_candidate_pool(), 50)
            if search_include_checkpoints_enabled()
            else _search_candidate_pool()
        )
        if (pushdown_ready or not typed_filter_requested) and not temporal_filter_requested
        else 200,
    )
    candidate_filters = build_candidate_filters(
        user_id=settings.mem0_user_id,
        project_values=rt._project_aliases(project_name),
        memory_type=memory_type,
        memory_class=(
            memory_class.value if isinstance(memory_class, app_core_hit.MemoryClass) and pushdown_ready else
            str(memory_class).strip().lower() if memory_class is not None and pushdown_ready else None
        ),
        event_role=(
            event_role.value if isinstance(event_role, app_core_hit.MemoryEventRole) and pushdown_ready else
            str(event_role).strip().lower() if event_role is not None and pushdown_ready else None
        ),
        concepts=concepts or [],
        files=files or [],
        domain=domain,
        semantic_type=semantic_type,
        priority=priority,
        include_archived=include_archived,
        include_logs=include_logs,
        include_historical=include_historical or search_include_checkpoints_enabled(),
    )
    if search_include_checkpoints_enabled() and not include_historical:
        candidate_filters.setdefault("NOT", []).append({"artifact_kind": "session-record"})
    await admission.admit(RetrievalProviderCapacityExceeded)
    exact_task: asyncio.Task[_TimedRetrievalContour] | None = None
    if query.strip() and exact_identifier_enabled() and exact_identifier_tokens(query, query=True):
        exact_task = asyncio.create_task(
            _run_timed_retrieval_contour(
                "exact_identifier", _build_exact_identifier_hits, query=query, project_name=project_name,
                candidate_count=candidate_count, memory_type=memory_type, memory_class=memory_class,
                event_role=event_role, domain=domain, semantic_type=semantic_type, priority=priority,
                as_of=as_of, valid_from=valid_from, valid_to=valid_to,
                include_temporal_unknown=include_temporal_unknown, include_archived=include_archived,
                include_logs=include_logs, include_historical=include_historical,
            )
        )

    from .alias_index import alias_retrieval_enabled, alias_tokens
    from .paid_llm import paid_ready
    alias_task = None
    if query.strip() and alias_retrieval_enabled() and paid_ready() and alias_tokens(query):
        alias_task = asyncio.create_task(_run_timed_retrieval_contour(
            "alias", _build_alias_hits, query=query, project_name=project_name,
            candidate_count=candidate_count, memory_type=memory_type, memory_class=memory_class,
            event_role=event_role, domain=domain, semantic_type=semantic_type, priority=priority,
            as_of=as_of, valid_from=valid_from, valid_to=valid_to,
            include_temporal_unknown=include_temporal_unknown, include_archived=include_archived,
            include_logs=include_logs, include_historical=include_historical))

    # Exact/alias work starts before embedding and can outlive a cancelled
    # sub-query. Observe late completions even on an early return.
    for background in (exact_task, alias_task):
        if background is not None:
            background.add_done_callback(_consume_late_read_worker)
    vector_text = vector_query(query)
    query_embedding = None
    embedding_duration_ms = 0.0
    if query.strip():
        try:
            query_embedding, embedding_duration_ms = await _prepare_federated_query_embedding(project_name, vector_text)
        except Exception as exc:  # broad: embedding failure must cancel late workers before propagating
            admission.tag(exc, "provider_capacity" if isinstance(exc, RetrievalProviderCapacityExceeded) else "embedding_preparation")
            raise

    local_limit = candidate_limit(
        query, candidate_count, enabled=include_rerank and not temporal_filter_requested
        and not typed_filter_requested and not os.getenv("BHM_SEARCH_CANDIDATE_POOL"),
    )
    local_task = asyncio.create_task(
        _run_timed_retrieval_contour(
            "local_vector",
            app_core_hit._search_memory_collection,
            query=vector_text,
            project_name=project_name,
            context_origin=app_core_hit._VECTOR_CONTEXT_LOCAL,
            limit=local_limit,
            candidate_filters=candidate_filters,
            query_embedding=query_embedding,
        )
    )
    tasks: list[asyncio.Task] = [local_task]
    if include_global:
        tasks.append(
            asyncio.create_task(
                _run_timed_retrieval_contour(
                    "global_vector",
                    app_core_hit._search_memory_collection,
                    query=vector_text,
                    project_name=project_name,
                    context_origin=app_core_hit._VECTOR_CONTEXT_GLOBAL,
                    limit=candidate_count,
                    candidate_filters=candidate_filters,
                    query_embedding=query_embedding,
                )
            )
        )

    # Title nominations depend only on the query and project. Overlap the
    # bounded SQLite read with vector I/O, then hydrate all nominees together.
    titles_task = None
    if include_rerank and not temporal_filter_requested and len(query) <= 512:
        titles_task = asyncio.create_task(rt._run_bounded_read(
            "bhm.search.titles", find_suggestions, rt._memory_service(), project_name, query,
        ))
        titles_task.add_done_callback(_consume_late_read_worker)
    results = await asyncio.gather(*tasks)
    local_hits: list[dict] = []
    global_hits: list[dict] = []
    errors: list[Exception] = []
    contours = (app_core_hit._VECTOR_CONTEXT_LOCAL, app_core_hit._VECTOR_CONTEXT_GLOBAL) if include_global else (app_core_hit._VECTOR_CONTEXT_LOCAL,)
    for context_origin, contour in zip(contours, results, strict=True):
        if contour.error is not None:
            errors.append(contour.error)
            _LOGGER.warning("Federated search %s failed: %s after %.0f ms",
                            context_origin, type(contour.error).__name__, contour.duration_ms)
            continue
        if context_origin == app_core_hit._VECTOR_CONTEXT_LOCAL:
            local_hits = contour.result
        else:
            global_hits = contour.result
    now = datetime.now(timezone.utc)
    local_hits = app_core_hit._apply_decay_to_vector_hits(local_hits, now)
    global_hits = app_core_hit._apply_decay_to_vector_hits(global_hits, now)
    async def optional_hits(task):
        if task is None:
            return [], None
        contour = await task
        if contour.error is not None:
            if not (admission.transient(contour.error) or isinstance(contour.error, ResponseTimeout)):
                raise admission.tag(contour.error, contour.name)
            errors.append(contour.error)
            return [], contour
        return app_core_hit._apply_decay_to_vector_hits(contour.result[0], now), contour

    exact_hits, exact_contour = await optional_hits(exact_task)
    alias_hits, alias_contour = await optional_hits(alias_task)
    if include_rerank:
        admission.primary_complete()
    combined_results = [*local_hits, *exact_hits, *alias_hits, *global_hits]
    if errors and not combined_results:
        failure = errors[0]
        stage = next(c.name for c in (*results, exact_contour, alias_contour)
                     if c is not None and c.error is failure)
        if isinstance(failure, RetrievalProviderCapacityExceeded):
            stage = "provider_capacity"
        if isinstance(failure, TimeoutError):
            raise admission.tag(ResponseTimeout("retrieval contour timed out"), stage) from failure
        raise admission.tag(failure, stage)
    filters = dict(
        memory_type=memory_type, memory_class=memory_class, event_role=event_role,
        concepts=concepts, files=files, domain=domain, semantic_type=semantic_type, priority=priority,
        as_of=as_of, valid_from=valid_from, valid_to=valid_to, include_temporal_unknown=include_temporal_unknown,
        include_archived=include_archived, include_logs=include_logs, include_historical=include_historical,
    )
    # Reject foreign projection payloads before looking up IDs. SQLite owns
    # content, lifecycle and temporal eligibility, even for an unfiltered query.
    projects = rt._project_aliases(project_name)
    candidates = [
        hit for hit in combined_results
        if not projects or (hit.get("metadata") or {}).get("project") in projects
    ]

    async def hydrate(items: list[dict]) -> list[dict]:
        if not items:
            return []
        return await rt._run_bounded_read(
            "bhm.search.hydrate", _strict_retrieval_hits, items,
            project_name=project_name, limit=len(items), review_scope=True, **filters,
        )

    # Deduplication compares content. A revoked, stale point must not displace
    # a different live ID whose projected text happened to be identical.
    suggested = await titles_task if titles_task is not None else []
    existing = source_positions(candidates)
    suggestions = [hit for hit in suggested if hit["id"] not in existing]
    hydrated = await hydrate(candidates + suggestions)
    filtered = app_core_hit.merge_and_sort_hits(hydrated, [], by_source=True)
    eligible = source_positions(filtered)
    if local_limit > candidate_count and len(local_hits) > candidate_count:
        # A match already in the vector tail needs no duplicate hydration,
        # but it still has to survive the vector shortlist.
        retained = set(source_positions([*local_hits[:candidate_count], *exact_hits, *alias_hits, *global_hits, *suggested]))
        filtered = shortlist(query, project_name, filtered, retained)
    selected = source_positions(filtered)
    if include_graph_expansion and filtered:
        expanded = await app_core_hit._augment_hits_with_graph_expansion(filtered, project_name, now)
        if expanded is not filtered:
            filtered = await hydrate(expanded)
    lesson = None
    if not (include_historical or temporal_filter_requested or include_archived):
        lesson, filtered = await rt._run_bounded_read(
            "bhm.search.lessons", retrieval_lessons.review_candidates, settings.runtime_dir, project_name,
            query, filtered, _strict_retrieval_hits, filters,
        )
    # No permutation of the eligible pool can supply an absent identifier.
    # A compound request can still obtain it through a separate clause lookup.
    from .retrieval_inflection import display_name_query

    absent = (
        include_rerank and not temporal_filter_requested and not lesson
        and 0 < len(filtered) <= 200 and not split_parts(query)
        and missing_identifiers(display_name_query(query, filtered), filtered)
    )
    # Titles are display data. Feeding them into ranking changes the lexical order.
    titles = {}
    for hit in filtered:
        hit.pop("_review_record", None)
        metadata = hit["metadata"]
        titles[metadata["source_id"]] = metadata.pop("raw_title", None)
    added_ids = source_positions(suggestions)
    additions = [h for h in filtered if h["metadata"]["source_id"] in added_ids]
    original = [h for h in filtered if h["metadata"]["source_id"] not in added_ids]
    ranked_hits = protect_joint_leader(length_normalized(app_core_hit._rank_hybrid_vector_hits(query, original)))
    stages = {"hybrid": source_positions(ranked_hits), "eligible": eligible, "selected": selected}
    if include_rerank and not temporal_filter_requested:
        ranked_hits = prepare_review(query, project_name, ranked_hits, additions, lesson)
    rerank_trace = {}
    clause_trace = []
    batches = {}
    if include_rerank and not temporal_filter_requested and not absent:
        batches = await lookup_parts(
            query, project_name, ranked_hits, filters, federated_search, started, diagnostics=clause_trace,
        )
        if batches and not lesson:
            from .retrieval_references import reserve_reference_pairs

            ranked_hits = review_pool(query, project_name, ranked_hits, batches)
            ranked_hits = reserve_reference_pairs(query, project_name, ranked_hits)
        if not lesson:
            from .retrieval_measurement_hints import reserve_measurements

            ranked_hits = reserve_work_records(query, project_name, ranked_hits, batches)
            ranked_hits = reserve_measurements(query, project_name, ranked_hits)
    if include_rerank:
        admission.release()
    stages["model_input"] = source_positions(ranked_hits)
    if absent:
        rerank_trace.update(enabled=True, status="skipped", reason="missing_identifier",
                            cached=False, duration_ms=0.0, deadline_ms=0.0)
    elif include_rerank:
        # A single scoring call reviews complementary sources together.
        ranked_hits = await rerank_in_budget(
            llm_rerank.rerank_hits, query, ranked_hits, started, diagnostics=rerank_trace,
        )
    stages["reranked"] = source_positions(ranked_hits)
    ranked_hits = retrieval_lessons.promote(ranked_hits, project_name, lesson)
    reviewed = prioritize_revision(query, demote_near_duplicates(ranked_hits))
    ranked_hits = cap_checkpoints_in_top(reviewed)
    stages["filtered"] = source_positions(ranked_hits)
    if include_rerank and not temporal_filter_requested:
        ranked_hits = restore_complements(query, project_name, reviewed, ranked_hits)
    trace_contours = [*results]
    if exact_contour is not None:
        trace_contours.append(exact_contour)
    if alias_contour is not None:
        trace_contours.append(alias_contour)
    for hit in ranked_hits:
        title = titles.get(hit["metadata"]["source_id"])
        if title:
            hit["title"] = hit["metadata"]["raw_title"] = title
    if not temporal_filter_requested:
        if batches:
            ranked_hits = merge_parts(query, project_name, ranked_hits, batches)
        ranked_hits = order_results(query, ranked_hits, history=include_historical, hydrated=True)
        if include_rerank and not lesson:
            ranked_hits = retain_direct_pair(query, project_name, ranked_hits)
    page = ranked_hits[page_offset : page_offset + page_limit]
    stages["merged"] = source_positions(ranked_hits)
    trace = _federated_contour_trace(
        contour_timeout=BHM_FEDERATED_RETRIEVAL_CONTOUR_TIMEOUT_SECONDS,
        embedding_timeout=BHM_FEDERATED_EMBEDDING_PREPARATION_TIMEOUT_SECONDS,
        started=started, embedding_duration_ms=embedding_duration_ms,
        embedding_enabled=bool(query.strip()), contours=trace_contours,
        exact_enabled=exact_task is not None, rerank=rerank_trace,
    )
    trace["provider"] = admission.timings()
    if include_rerank:
        trace["candidate_flow"] = dict(authorized=len(hydrated), unique=len(eligible), shortlisted=len(selected),
                                       hybrid=len(stages["hybrid"]), merged=len(stages["merged"]))
        trace["source_ranks"] = rank_receipt(page, stages, batches)
        trace["clause_searches"] = clause_trace
    return FederatedSearchOutcome(
        hits=page,
        total=len(ranked_hits),
        contour_trace=trace,
    )
