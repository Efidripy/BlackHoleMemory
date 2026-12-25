"""Regression tests for bounded search under concurrent demand."""

import asyncio
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from blackholememory import retrieval_admission as admission
from blackholememory import retrieval_references as refs
from blackholememory import sqlite_exact_search as exact
from blackholememory.retrieval_policy import lookup_parts, split_parts
from blackholememory.retrieval_trace import _clause_stage


def test_only_backlogged_waiters_borrow_from_the_response_reserve(monkeypatch):
    deadlines = []
    clock = 0.0
    queue = admission._Queue(32)

    async def acquire(slots, deadline, busy):
        nonlocal clock
        deadlines.append(deadline)
        clock += 2
        assert slots.acquire(False)

    async def read():
        await admission.admit(RuntimeError)
        return admission._SEARCH.get().deadline

    started = threading.Event()
    started.set()
    monkeypatch.setattr(admission, "_FIRST_RELEASE", started)
    monkeypatch.setattr(admission, "_SEARCH_QUEUE", queue)
    monkeypatch.setattr(admission, "_PRIMARY", threading.BoundedSemaphore(1))
    monkeypatch.setattr(admission, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(queue, "acquire", acquire)
    monkeypatch.setattr(queue, "depth", lambda: 6)
    assert asyncio.run(admission.search_scope(read)()) == 18
    assert deadlines == [15]


def hit(key, content, **metadata):
    return {
        "id": key,
        "content": content,
        "metadata": {"source_id": key, "project": "demo", **metadata},
    }


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"project": "foreign"},
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"valid_to": "2000-01-01T00:00:00Z"},
    ],
)
def test_pressure_reuses_only_an_authorized_verified_tail(meta):
    q = "What port does Relay1 use? What port does Relay2 use?"
    left, right = split_parts(q)
    pool = [hit("left", "Relay1 uses port 8101.")]
    pool.extend(hit(str(i), "Unrelated overview.") for i in range(28))
    pool.append(hit("right", "Relay2 uses port 8102.", **meta))
    calls = []
    diagnostics = []

    async def search(part, project, **kwargs):
        calls.append(part)
        assert not kwargs["include_global"] and kwargs["files"] == ["demo.py"]
        return [], 0

    @admission.search_scope
    async def go():
        admission._SEARCH.get().queue_ms = 1200
        return await lookup_parts(
            q,
            "demo",
            pool,
            {"files": ["demo.py"]},
            search,
            time.perf_counter(),
            diagnostics=diagnostics,
        )

    batches = asyncio.run(go())
    assert left not in calls
    assert calls == ([right] if meta else [])
    assert batches[right] == ([] if meta else [pool[-1]])
    trace = _clause_stage(
        dict(
            schema_version="bhm.retrieval-contour-trace.v1", clause_searches=diagnostics
        )
    )
    assert trace["results"][0]["status"] == ("completed" if meta else "reused")


def test_combined_read_retries_one_interrupted_commit_only(monkeypatch):
    calls = []

    def interrupt(*args):
        exc = sqlite3.OperationalError("interrupted")
        exc.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
        raise exc

    def read(repo, project, key):
        calls.append((project, key))
        return ["current"]

    monkeypatch.setattr(refs, "_current_matches", interrupt)
    monkeypatch.setattr(exact, "_lookup_ids", read)
    assert refs._reference_candidates(None, "demo", ("ab-22", "da29fac")) == ["current"]
    for tokens in [("da29fac",), ("ab-22", "cd-12"), ("da29fac", "ef07dad")]:
        with pytest.raises(sqlite3.OperationalError):
            refs._reference_candidates(None, "demo", tokens)
    assert calls == [("demo", "da29fac")]


def test_busy_connection_is_not_retried(monkeypatch):
    def busy(*args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(refs, "_current_matches", busy)
    monkeypatch.setattr(
        exact, "_lookup_ids", lambda *a: pytest.fail("unexpected retry")
    )
    with pytest.raises(sqlite3.OperationalError):
        refs._reference_candidates(None, "demo", ("ab-22", "da29fac"))
