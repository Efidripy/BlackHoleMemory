"""Response and fallback policy for the canonical project-scoped memory search path."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .retrieval_query_plan import build_retrieval_query_plan
from .retrieval_policy import evaluate, finalize_scope, plan_scope
from .retrieval_history_retry import search_with_history
from .retrieval_scope import resolve_history_scope
from .memory_search_compact import apply_abstain, finalize_search_response
from .memory_search_multiproject import execute_multiproject_search
from .retrieval_rank_tuning import search_include_global_enabled
from .search_degradation import partial_degradations, read_fallback


def read_only_side_effects() -> dict[str, Any]:
    """Retrieval may emit local pulses but must not mutate SQLite or Qdrant."""
    return {
        "read_only": True,
        "sqlite_mutation": False,
        "qdrant_mutation": False,
        "projection_mutation": False,
    }


@dataclass(frozen=True)
class MemorySearchDependencies:
    """Runtime callbacks kept at the adapter boundary for parity and tests."""

    ensure_provider_warmup_ready: Callable[[], Awaitable[None]]
    effective_search_project: Callable[[str | None], str]
    federated_search: Callable[..., Awaitable[tuple[list[dict], int]]]
    advanced_search: Callable[[Any], Awaitable[dict[str, Any]]]
    serialize_vector_hit: Callable[[dict], dict]
    emit_memory_pulses: Callable[[list[dict]], None]
    is_fallback_grace_error: Callable[[Exception], bool]
    fallback_grace_memories_response: Callable[..., dict[str, Any]]
    local_collection_name: Callable[[str], str]
    global_collection_name: Callable[[], str]
    resolve_projects: Callable[[list[str] | None], Any] | None = None
    authorize_projects: Callable[[Any], Any] | None = None
    run_fallback_read: Callable[..., Awaitable[dict]] = asyncio.to_thread


class MemorySearchService:
    """Execute the canonical federated memory-search use case."""

    def __init__(self, dependencies: MemorySearchDependencies) -> None:
        self._dependencies = dependencies

    @staticmethod
    def _add_default_project_hint(response: dict[str, Any], request: Any, project_name: str) -> None:
        """Tell callers how to widen a low-confidence default-project search."""

        requested_project = getattr(request, "project", None)
        if (requested_project and str(requested_project).strip()) or (
            response.get("answerability") or {}
        ).get("status") == "confident":
            return
        hint = f'Поиск шёл только в проекте {project_name}; другой проект указывается через project, все проекты через projects=["*"].'
        existing = response.get("hint")
        response["hint"] = f"{existing}; {hint}" if existing else hint

    def _finish_federated(self, response, request, project_name, degradations):
        response = apply_abstain(response, request)
        self._add_default_project_hint(response, request, project_name)
        result = finalize_search_response(response, request)
        if degradations:
            result["retrieval"]["degradations"] = degradations
            if result.get("detail") == "compact" and result["retrieval"]["mode"] == "federated-fallback-grace":
                event = degradations[0]
                result["fallback_grace"] = {"stage": event["stage"], "reason": event["error_class"]}
        return result

    async def execute(self, request: Any) -> dict[str, Any]:
        """Return a stable search response without changing storage state."""

        request, history, inferred = plan_scope(request)
        response = await self._execute_scoped(request, history, inferred)
        return finalize_scope(response, history, inferred)

    async def _execute_scoped(self, request, history, inferred):
        if not request.query.strip():
            response = await self._dependencies.advanced_search(request)
            response.setdefault("side_effects", read_only_side_effects())
            return finalize_search_response(response, request)

        # Structured filters use SQLite without any semantic projection.
        typed_or_temporal = any(
            getattr(request, field, None) is not None
            for field in ("memory_class", "event_role", "as_of", "valid_from", "valid_to")
        ) or bool(getattr(request, "include_temporal_unknown", False)) or history.freshness_days is not None
        if typed_or_temporal:
            response = await self._dependencies.advanced_search(request)
            response.setdefault("retrieval", {})
            response["retrieval"].update(
                {
                    "mode": (
                        "authoritative-freshness"
                        if history.freshness_days is not None
                        else "authoritative-typed"
                    ),
                    "provider": "sqlite",
                    "semantic_projection_used": False,
                }
            )
            response.setdefault("side_effects", read_only_side_effects())
            response["answerability"] = evaluate(request, response.get("memories") or [])
            return finalize_search_response(apply_abstain(response, request), request)

        if getattr(request, "projects", None):
            return await execute_multiproject_search(request, history, self._dependencies)

        project_name = self._dependencies.effective_search_project(request.project)
        started, warmup = time.perf_counter(), True
        try:
            await self._dependencies.ensure_provider_warmup_ready()
            warmup = False
            federated_kwargs = {
                "limit": request.limit,
                "offset": request.offset,
                "memory_type": request.memory_type,
                "memory_class": getattr(request, "memory_class", None),
                "event_role": getattr(request, "event_role", None),
                "as_of": getattr(request, "as_of", None),
                "valid_from": getattr(request, "valid_from", None),
                "valid_to": getattr(request, "valid_to", None),
                "include_temporal_unknown": getattr(request, "include_temporal_unknown", False),
                "concepts": request.concepts,
                "files": request.files,
                "domain": request.domain,
                "semantic_type": request.semantic_type,
                "priority": request.priority,
                "include_archived": request.include_archived,
                "include_logs": request.include_logs,
                "include_historical": history.include_historical, "include_global": not inferred and search_include_global_enabled(),
            }
            federated_result, retry = await search_with_history(
                self._dependencies, request, project_name, federated_kwargs, started
            )
            extra = {"history_retry": retry} if retry else {}
            if retry and retry["status"] == "selected":
                history, inferred = resolve_history_scope("all"), True
                request = request.model_copy(update={"history_scope": "all", "include_historical": True})
                extra["history"] = {"scope": "all", "inferred": True}
                retry["continuation"] = {"history_scope": "all", "project": project_name}
            hits, total = federated_result
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            trace = getattr(federated_result, "contour_trace", None)
            degradations = partial_degradations(trace, elapsed_ms)
            query_plan = build_retrieval_query_plan(
                requested_limit=request.limit,
                offset=request.offset,
                total_candidates=total,
                returned_hits=hits,
                duration_ms=elapsed_ms,
                include_global=not inferred and search_include_global_enabled(),
                include_graph_expansion=not history.include_historical,
                # Typed and temporal requests already returned through SQLite.
                typed_filter_requested=False,
                temporal_filter_requested=False,
                contour_trace=trace,
            )
            memories = [self._dependencies.serialize_vector_hit(item) for item in hits]
            self._dependencies.emit_memory_pulses(memories)
            if total == 0:
                response = await self._dependencies.advanced_search(request)
                response.setdefault("side_effects", read_only_side_effects())
                response["answerability"] = evaluate(request, response.get("memories") or [])
                response["retrieval"] = {
                    "mode": "federated-empty-live-fallback",
                    **extra,
                    "local_collection": self._dependencies.local_collection_name(project_name),
                    "global_collection": self._dependencies.global_collection_name(),
                }
                return self._finish_federated(response, request, project_name, degradations)
            response = {
                "memories": memories,
                "total": total,
                "limit": max(min(request.limit, 200), 1),
                "offset": max(request.offset, 0),
                "query": request.query,
                "filters": {
                    "project": request.project,
                    "memory_type": request.memory_type,
                    "memory_class": (
                        getattr(request.memory_class, "value", None)
                        if getattr(getattr(request, "memory_class", None), "value", None)
                        else getattr(request, "memory_class", None)
                    ),
                    "event_role": (
                        getattr(request.event_role, "value", None)
                        if getattr(getattr(request, "event_role", None), "value", None)
                        else getattr(request, "event_role", None)
                    ),
                    "as_of": getattr(request, "as_of", None),
                    "valid_from": getattr(request, "valid_from", None),
                    "valid_to": getattr(request, "valid_to", None),
                    "include_temporal_unknown": getattr(request, "include_temporal_unknown", False),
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
                },
                "retrieval": {
                    "mode": "federated",
                    **extra,
                    "ranking": "rrf-hybrid",
                    "local_collection": self._dependencies.local_collection_name(project_name),
                    "global_collection": self._dependencies.global_collection_name(),
                    "query_plan": query_plan,
                },
                "side_effects": read_only_side_effects(),
                "answerability": evaluate(request, memories, inferred_history=inferred),
            }
            return self._finish_federated(response, request, project_name, degradations)
        except Exception as exc:
            if not self._dependencies.is_fallback_grace_error(exc):
                raise
            response, degradations = await read_fallback(
                self._dependencies.run_fallback_read,
                self._dependencies.fallback_grace_memories_response,
                "bhm.search.federated",
                exc, started=started, warmup=warmup,
                project=project_name,
                memory_type=request.memory_type,
                memory_class=getattr(request, "memory_class", None),
                event_role=getattr(request, "event_role", None),
                as_of=getattr(request, "as_of", None),
                valid_from=getattr(request, "valid_from", None),
                valid_to=getattr(request, "valid_to", None),
                include_temporal_unknown=getattr(request, "include_temporal_unknown", False),
                concepts=request.concepts,
                files=request.files,
                query=request.query,
                include_logs=request.include_logs,
                include_historical=history.include_historical,
                domain=request.domain,
                semantic_type=request.semantic_type,
                priority=request.priority,
                freshness_days=history.freshness_days,
                include_archived=request.include_archived,
                limit=request.limit,
                offset=request.offset,
            )
            response["query"] = request.query
            response["retrieval"] = {
                "mode": "federated-fallback-grace",
                "local_collection": self._dependencies.local_collection_name(project_name),
                "global_collection": self._dependencies.global_collection_name(),
            }
            response.setdefault("side_effects", read_only_side_effects())
            response.setdefault("answerability", evaluate(request, response.get("memories") or []))
            return self._finish_federated(response, request, project_name, degradations)
