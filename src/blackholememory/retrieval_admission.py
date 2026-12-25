"""Bound the read-only retrieval fan-out across requests and event loops."""

from __future__ import annotations

import asyncio
import functools
import threading
import time
from collections import deque
from concurrent.futures import Future
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field

import httpx

from .resource_limits import BHM_SEARCH_HTTP_TIMEOUT_SECONDS

# Leave time for ranking, hydration and serialization within the 25s HTTP call.
BHM_SEARCH_ADMISSION_SECONDS = 12.0
BHM_SEARCH_PROVIDER_BUDGET_SECONDS = 16.0
_PROVIDER_CUTOFF = BHM_SEARCH_HTTP_TIMEOUT_SECONDS - 3.0
BHM_SEARCH_PROVIDER_QUEUE_LIMIT = 32
# A primary read can fan out to two clause searches. Keep headroom in the
# four-worker provider pool for those reads and for late SDK completions.
BHM_SEARCH_PRIMARY_LIMIT = 2


class _Queue:
    """FIFO tickets are loop independent. No worker thread waits for a slot."""

    def __init__(self, limit):
        self._limit = limit
        self._waiters = deque()
        self._lock = threading.Lock()

    def _notify_head(self):
        # Called under the queue lock, including from SDK completion threads.
        while self._waiters:
            loop, signal = self._waiters[0]
            try:
                loop.call_soon_threadsafe(signal.set)
                return
            except RuntimeError:
                # The event loop may have closed along with its request.
                self._waiters.popleft()

    def release(self, slots):
        with self._lock:
            slots.release()
            self._notify_head()

    def waiting(self):
        with self._lock:
            return bool(self._waiters)

    def depth(self):
        with self._lock:
            return len(self._waiters)

    async def acquire(self, slots, deadline, busy):
        signal = asyncio.Event()
        ticket = (asyncio.get_running_loop(), signal)
        with self._lock:
            if time.monotonic() >= deadline:
                raise busy("retrieval capacity deadline")
            if not self._waiters and slots.acquire(blocking=False):
                return
            if len(self._waiters) >= self._limit:
                raise busy("retrieval wait queue full")
            self._waiters.append(ticket)
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    async with asyncio.timeout(remaining):
                        await signal.wait()
                except TimeoutError:
                    break
                signal.clear()
                with self._lock:
                    if (
                        self._waiters[0] is ticket
                        and time.monotonic() < deadline
                        and slots.acquire(blocking=False)
                    ):
                        return
            raise busy("retrieval capacity deadline")
        finally:
            with self._lock:
                if self._waiters and self._waiters[0] is ticket:
                    self._waiters.popleft()
                    self._notify_head()
                elif ticket in self._waiters:
                    self._waiters.remove(ticket)


_PRIMARY = threading.BoundedSemaphore(BHM_SEARCH_PRIMARY_LIMIT)
# Keep the handoff bounded by the two remaining SDK slots. A third
# finishing request can starve the first pair's complementary lookups.
_FINISHING = threading.BoundedSemaphore(BHM_SEARCH_PRIMARY_LIMIT)
_SEARCH_QUEUE = _Queue(BHM_SEARCH_PROVIDER_QUEUE_LIMIT)
_PROVIDER_QUEUE = _Queue(BHM_SEARCH_PROVIDER_QUEUE_LIMIT)
_FIRST_RELEASE = threading.Event()


@dataclass
class _Search:
    deadline: float
    admitted: bool = False
    finishing: bool = False
    attempts: int = 1
    queue_ms: float = 0
    capacity_wait_ms: float = 0
    embedding_ms: float = 0
    vector_ms: float = 0
    route_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    routes: dict[tuple, Future] = field(default_factory=dict, repr=False)


_SEARCH: ContextVar[_Search | None] = ContextVar("search_admission", default=None)
_STAGE_END: ContextVar[float | None] = ContextVar("provider_end", default=None)


def timings():
    state = _SEARCH.get()
    if state is None:
        return {}
    return {
        "attempts": state.attempts,
        **{
            key: round(getattr(state, key), 3)
            for key in ("queue_ms", "capacity_wait_ms", "embedding_ms", "vector_ms")
        },
    }


def tag(exc, stage):
    exc.bhm_search_stage = stage
    exc.bhm_search_timings = timings()
    return exc


def search_scope(fn):
    @functools.wraps(fn)
    async def scoped(*args, **kwargs):
        parent = _SEARCH.get()
        # Clause lookups run under their parent's reservation and retry budget.
        if parent is not None:
            return await fn(*args, **kwargs)
        deadline = time.monotonic() + min(BHM_SEARCH_PROVIDER_BUDGET_SECONDS, _PROVIDER_CUTOFF)
        token = _SEARCH.set(_Search(deadline))
        try:
            return await fn(*args, **kwargs)
        finally:
            release()
            _SEARCH.reset(token)

    return scoped


async def admit(busy):
    state = _SEARCH.get()
    if state is None or state.admitted or state.finishing:
        return
    start = time.monotonic()
    # Cold start and sustained backlog have separate, non-additive limits.
    # Do not extend the HTTP clock or grant unused queue time to a provider.
    grace = 0.0
    if not _FIRST_RELEASE.is_set():
        grace = max(0.0, _PROVIDER_CUTOFF - BHM_SEARCH_PROVIDER_BUDGET_SECONDS)
    elif (depth := _SEARCH_QUEUE.depth()) >= 3 * BHM_SEARCH_PRIMARY_LIMIT:
        # A long FIFO tail can borrow one extra second. Leave at least
        # six seconds after admission before the shared scorer cutoff.
        extension = 4.0 if depth >= 5 * BHM_SEARCH_PRIMARY_LIMIT else 3.0
        grace = min(extension, max(0.0, _PROVIDER_CUTOFF - BHM_SEARCH_PROVIDER_BUDGET_SECONDS))
    try:
        await _SEARCH_QUEUE.acquire(
            _PRIMARY, min(state.deadline, start + BHM_SEARCH_ADMISSION_SECONDS) + grace, busy
        )
        state.admitted = True
    except busy as exc:
        state.queue_ms = (time.monotonic() - start) * 1000
        raise tag(exc, "search_queue")
    waited = time.monotonic() - start
    state.queue_ms = waited * 1000
    state.deadline += min(grace, waited)


def primary_complete():
    """Hand off a FIFO slot only under pressure. No second waiting queue."""
    state = _SEARCH.get()
    if state is None or not state.admitted or not _SEARCH_QUEUE.waiting():
        return
    if _FINISHING.acquire(blocking=False):
        state.finishing = True
        state.admitted = False
        _FIRST_RELEASE.set()
        _SEARCH_QUEUE.release(_PRIMARY)


def under_pressure() -> bool:
    state = _SEARCH.get()
    return bool(state and (_SEARCH_QUEUE.waiting() or state.finishing or state.queue_ms >= 1000))


def clause_allowance(budget: float, elapsed: float) -> float:
    """Limit optional fan-out under contention, preserving time for the scorer."""
    state = _SEARCH.get()
    if not state or not under_pressure():
        return budget
    # Charge actual queueing to the HTTP clock but do not spend the entire
    # lookup window waiting in line. Give late requests one bounded chance.
    waited = min(elapsed, state.queue_ms / 1000)
    remaining = min(state.deadline - time.monotonic(), _PROVIDER_CUTOFF - elapsed - 9)
    allowance = 4.0 if _SEARCH_QUEUE.waiting() else 5.0
    return max(0.0, min(allowance, remaining, budget + waited))


def release():
    state = _SEARCH.get()
    if state is not None and state.finishing:
        state.finishing = False
        _FINISHING.release()
    if state is not None and state.admitted:
        state.admitted = False
        if not _FIRST_RELEASE.is_set():
            _FIRST_RELEASE.set()
        _SEARCH_QUEUE.release(_PRIMARY)


def remaining():
    deadline = _STAGE_END.get()
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def resolve_local_route(resolve, **params):
    """Share only a live SQLite route read between sibling SDK workers.

    The owner already runs on a provider thread. No work is queued behind
    the joining worker. Vector searches and authoritative hydration remain
    independent, and later pages must resolve the binding afresh.
    """
    state = _SEARCH.get()
    if state is None or _STAGE_END.get() is None:
        return resolve(**params)
    key = tuple(sorted(params.items()))
    with state.route_lock:
        active = state.routes.get(key)
        if active is None:
            owner = state.routes[key] = Future()
    if active is not None:
        return active.result(timeout=remaining())
    try:
        route = resolve(**params)
    except BaseException as exc:
        owner.set_exception(exc)
        raise
    else:
        owner.set_result(route)
        return route
    finally:
        with state.route_lock:
            del state.routes[key]


async def submit(executor, slots, busy, worker, *args, **kwargs):
    """The underlying concurrent future owns the slot, even after cancellation."""
    state = _SEARCH.get()
    end = _STAGE_END.get()
    if end is None:
        # Non-search callers such as warmup retain fail-fast admission.
        if not slots.acquire(blocking=False):
            raise busy("retrieval provider capacity is busy")
    else:
        start = time.monotonic()
        try:
            await _PROVIDER_QUEUE.acquire(slots, end, busy)
        finally:
            if state is not None:
                state.capacity_wait_ms += (time.monotonic() - start) * 1000
    try:
        if end is not None and end <= time.monotonic():
            raise busy("retrieval provider deadline before dispatch")
        future = executor.submit(copy_context().run, worker, *args, **kwargs)
    except BaseException:
        _PROVIDER_QUEUE.release(slots)
        raise
    future.add_done_callback(lambda _: _PROVIDER_QUEUE.release(slots))
    return await asyncio.wrap_future(future)


def transient(exc):
    transport_errors = (ConnectionError, TimeoutError, httpx.TimeoutException, httpx.NetworkError)
    if isinstance(exc, transport_errors):
        return True
    # Qdrant wraps both transport errors and decoding failures. Do not retry
    # arbitrary SDK errors, invalid payloads or HTTP status responses.
    from openai import APIConnectionError
    from qdrant_client.http.exceptions import ResponseHandlingException

    return isinstance(exc, APIConnectionError) or (
        isinstance(exc, ResponseHandlingException) and isinstance(exc.source, transport_errors)
    )


async def call(stage, timeout, dispatch, consume, deadline_error):
    """Retry one completed transient failure per search, never a late SDK worker."""
    start = time.monotonic()
    state = _SEARCH.get()
    end = min(start + timeout, state.deadline) if state else start + timeout
    token = _STAGE_END.set(end)
    try:
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise deadline_error("retrieval stage deadline")
            task = asyncio.create_task(dispatch())
            try:
                # The underlying SDK call is protected by submit's completion
                # callback. The admission wait itself must remain cancellable.
                async with asyncio.timeout(left):
                    return await task
            except asyncio.CancelledError:
                task.add_done_callback(consume)
                raise
            except Exception as exc:
                if task.cancelled():
                    raise deadline_error("retrieval stage deadline") from exc
                if (
                    state is None
                    or state.attempts != 1
                    or not transient(exc)
                    or end - time.monotonic() < 0.25
                ):
                    raise
                state.attempts = 2
                await asyncio.sleep(0.05)
    finally:
        _STAGE_END.reset(token)
        if state is not None:
            elapsed = (time.monotonic() - start) * 1000
            if stage == "embedding_preparation":
                state.embedding_ms = max(state.embedding_ms, elapsed)
            elif stage in ("local_vector", "global_vector"):
                state.vector_ms = max(state.vector_ms, elapsed)
