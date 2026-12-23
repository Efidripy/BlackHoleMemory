from __future__ import annotations

from blackholememory.health_contract import (
    bhm_health_payload,
    health_cutover_payload,
    health_live_payload,
    health_ready_payload,
    health_ready_public_payload,
    health_slo_payload,
)


def _dependency_report() -> dict:
    return {"ok": True, "required_ok": True, "optional_ok": True, "dependencies": [{"name": "qdrant", "ok": True}]}


def _storage() -> dict:
    return {"ready": True, "readiness": "ready"}


def _memory_store() -> dict:
    return {"ready": True, "readiness": "ready", "backend": "sqlite-authoritative"}


def test_health_contract_builders_preserve_public_shapes():
    live = health_live_payload(service="BlackHoleMemory", environment="test")
    ready = health_ready_payload(
        dependency_report=_dependency_report(),
        storage=_storage(),
        memory_store=_memory_store(),
        fallback_mode="explicit",
        fallback_active=False,
        mem0_plan={"status": "projection-only"},
        provider_warmup={"ready": True},
    )
    health = bhm_health_payload(
        service="BlackHoleMemory",
        version="bhm-v1.7.1-PURE",
        port=8000,
        attach={"status": "detached"},
        storage=_storage(),
        memory_store=_memory_store(),
        fallback_mode="explicit",
        fallback_active=False,
    )
    cutover = health_cutover_payload(
        dependency_report=_dependency_report(),
        storage=_storage(),
        memory_store=_memory_store(),
        fallback_mode="explicit",
        fallback_active=False,
        mem0_plan={"status": "projection-only"},
    )

    assert live == {"ok": True, "service": "BlackHoleMemory", "env": "test"}
    assert ready["ok"] is True
    assert health_ready_public_payload(ready=ready) == {"ok": True, "status": "ready"}
    assert health["status"] == "healthy"
    assert "observed_at" in health
    assert health["memory_store"]["backend"] == "sqlite-authoritative"
    assert cutover["ok"] is True and cutover["required_ok"] is True


def test_public_readiness_contract_does_not_expose_diagnostics():
    public = health_ready_public_payload(
        ready={
            "ok": True,
            "memory_store": {"database_path": "C:/private/memories.sqlite3"},
            "dependencies": [{"name": "qdrant", "ok": True}],
            "provider_warmup": {"attempts": 3},
        }
    )

    assert public == {"ok": True, "status": "ready"}


def test_health_contract_exposes_streamable_transport_as_the_only_mcp_truth():
    health = bhm_health_payload(
        service="BlackHoleMemory",
        version="bhm-v1.7.1-PURE",
        port=8000,
        transport={
            "status": "attached",
            "authoritative_source": "streamable_http_sessions",
            "attached_count": 1,
        },
        storage=_storage(),
        memory_store=_memory_store(),
        fallback_mode="explicit",
        fallback_active=False,
        observed_at="2026-07-30T16:00:00Z",
    )

    assert health["mcp_transport"]["status"] == "attached"
    assert health["mcp_transport"]["authoritative_source"] == "streamable_http_sessions"
    assert health["observed_at"] == "2026-07-30T16:00:00Z"
    assert "mcp_attach" not in health


def test_authenticated_bhm_health_can_expose_launcher_bound_source_identity():
    health = bhm_health_payload(
        service="BlackHoleMemory",
        version="bhm-test",
        port=8000,
        storage=_storage(),
        memory_store=_memory_store(),
        fallback_mode="explicit",
        fallback_active=False,
        source_identity={"status": "verified", "revision": "a" * 40, "tree_state": "clean"},
    )

    assert health["source_identity"] == {"status": "verified", "revision": "a" * 40, "tree_state": "clean"}


def test_authenticated_bhm_health_exposes_redacted_qdrant_probe_receipt():
    diagnostic = {
        "schema_version": "bhm.qdrant-health-diagnostic.v1",
        "last_failure_class": "connection_refused",
        "last_http_status": None,
        "private_endpoint": "http://127.0.0.1:6333/healthz",
    }
    health = bhm_health_payload(
        service="BlackHoleMemory",
        version="bhm-v1.7.1-PURE",
        port=8000,
        storage=_storage(),
        memory_store=_memory_store(),
        fallback_mode="explicit",
        fallback_active=False,
        mem0_plan={"status": "projection-only", "qdrant_health": {key: value for key, value in diagnostic.items() if key != "private_endpoint"}},
    )

    assert health["mem0"]["qdrant_health"] == {
        key: value for key, value in diagnostic.items() if key != "private_endpoint"
    }
    assert "private_endpoint" not in str(health)


def test_health_slo_builder_fails_closed_on_budget_breach():
    result = health_slo_payload(
        budgets={
            "hook_queue_pending": 0,
            "hook_queue_failed": 0,
            "hook_queue_oldest_age_ms": 0,
            "projection_pending": 0,
            "projection_failed": 0,
            "require_provider_ready": True,
        },
        ready={"ok": True, "storage": {"ready": True}},
        cutover={"ok": True},
        provider_warmup={"ready": True},
        queue_status={"pending": 1, "counts": {"failed": 0}, "oldestQueuedAgeMs": 10},
        outbox={"pending": 0, "processing": 0, "failed": 0, "dead_letter": 0},
        service="BlackHoleMemory",
        generated_at="2026-07-14T00:00:00Z",
    )

    assert result["ok"] is False
    assert result["status"] == "breached"
    assert result["checks"]["hook_queue_pending_within_budget"] is False


def test_health_slo_ages_old_terminal_hook_failures_without_deleting_history():
    result = health_slo_payload(
        budgets={
            "hook_queue_pending": 100,
            "hook_queue_failed": 0,
            "hook_queue_oldest_age_ms": 30_000,
            "projection_pending": 0,
            "projection_failed": 0,
            "require_provider_ready": True,
        },
        ready={"ok": True, "storage": {"ready": True}},
        cutover={"ok": True},
        provider_warmup={"ready": True},
        queue_status={
            "pending": 0,
            "counts": {"failed": 7},
            "failedRecent": 0,
            "failedHistorical": 7,
            "failureGraceSeconds": 86400,
            "oldestQueuedAgeMs": 0,
        },
        outbox={"pending": 0, "processing": 0, "failed": 0, "dead_letter": 0},
        service="BlackHoleMemory",
        generated_at="2026-12-21T00:00:00Z",
    )

    assert result["status"] == "healthy"
    assert result["observed"]["hook_queue_failed"] == 0
    assert result["observed"]["hook_queue_failed_total"] == 7
    assert result["observed"]["hook_queue_failed_historical"] == 7


def test_health_slo_ages_old_projection_dead_letters_and_exposes_warn_metadata():
    result = health_slo_payload(
        budgets={
            "hook_queue_pending": 100,
            "hook_queue_failed": 0,
            "hook_queue_oldest_age_ms": 30_000,
            "projection_pending": 0,
            "projection_failed": 0,
            "require_provider_ready": True,
        },
        ready={"ok": True, "storage": {"ready": True}},
        cutover={"ok": True},
        provider_warmup={"ready": True},
        queue_status={"pending": 0, "counts": {"failed": 0}, "oldestQueuedAgeMs": 0},
        outbox={
            "pending": 0,
            "processing": 0,
            "failed": 0,
            "dead_letter": 4,
            "dead_letter_recent": 0,
            "dead_letter_historical": 4,
            "dead_letter_failure_grace_seconds": 3600,
            "oldest_dead_letter_age_ms": 28_800_000,
        },
        service="BlackHoleMemory",
        generated_at="2026-12-23T08:00:00Z",
    )

    assert result["status"] == "healthy"
    assert result["observed"]["projection_failed"] == 0
    assert result["observed"]["projection_failed_total"] == 4
    assert result["observed"]["projection_failed_historical"] == 4
    assert result["warnings"][0]["code"] == "historical_projection_dead_letters"
