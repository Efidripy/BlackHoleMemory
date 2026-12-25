from copy import deepcopy
from datetime import datetime, timezone

import pytest

from blackholememory.retrieval_record_time import record_time

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)
BEFORE = "2026-12-24T23:59:59.999999Z"
POINT = "2026-12-25T03:00:00+03:00"
AFTER = "2026-12-25T00:00:00.000001Z"


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"valid_from": POINT, "valid_to": AFTER, "open_interval": 0}, "current"),
        ({"valid_from": BEFORE, "open_interval": True}, "current"),
        ({"valid_to": AFTER}, "current"),
        ({"valid_to": POINT}, "expired"),
        ({"valid_to": BEFORE, "event_role": "trace"}, "expired"),
        ({"valid_from": AFTER}, "future"),
        ({"observed_at": AFTER, "valid_from": BEFORE}, "future"),
        ({"observed_at": POINT, "valid_from": POINT}, "current"),
        ({"valid_from": POINT, "valid_to": POINT}, "conflict"),
        ({"valid_from": AFTER, "valid_to": BEFORE}, "conflict"),
        ({"valid_to": BEFORE, "open_interval": True}, "conflict"),
        ({"valid_from": BEFORE, "open_interval": False}, "conflict"),
        ({"metadata": {"possible_conflict": True}, "valid_from": BEFORE}, "conflict"),
        ({"event_role": "trace", "open_temporal_conflict": 1}, "conflict"),
        ({"valid_from": BEFORE, "supersedes_revision_id": "old"}, "current"),
        (
            {"metadata": {"temporal_valid_to": POINT, "temporal_open_interval": 0}},
            "expired",
        ),
        ({"metadata": {"metadata": {"temporal_valid_from": AFTER}}}, "future"),
        ({"valid_from": None, "metadata": {"valid_from": POINT}}, "current"),
        ({"valid_from": POINT, "metadata": {"valid_from": AFTER}}, "current"),
    ],
)
def test_validity(record, expected):
    original = deepcopy(record)
    assert record_time(record, now=NOW) == expected
    assert record == original


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"metadata": ["invalid"]},
        {"metadata": {"event_role": "fact", "open_interval": True}},
        {"supersedes_revision_id": "old"},
        {"updated_at": BEFORE, "created_at": BEFORE, "observed_at": BEFORE},
        {"valid_from": "2026-01-01"},
        {"valid_to": "2025-01-01T12:00:00"},
        {"valid_to": "yesterday", "valid_from": BEFORE},
        {"valid_from": "0001-01-01T00:00:00+01:00"},
        {"metadata": {"artifact_kind": "session-record"}, "checks": "task_open"},
        {"status": "closed"},
        {"content": "done: closed a session", "event_role": "decision"},
    ],
)
def test_no_assumption_from_age_or_imprecise_information(record):
    assert record_time(record, now=NOW) == "unknown"


@pytest.mark.parametrize(
    "record",
    [
        {"event_role": "trace", "valid_from": BEFORE},
        {"metadata": {"event_role": "trace", "artifact_kind": "checkpoint"}},
        {"metadata": {"metadata": {"event_role": "trace"}}},
        {"metadata": {"artifact_kind": "session-record"}, "done": "Checked"},
        {
            "metadata": {"upsert_key": "session-record:task:example:42"},
            "done": "Checked",
        },
        {"status": "closed", "task_id": "42", "closed_at": BEFORE},
    ],
)
def test_history_is_not_expiry(record):
    assert record_time(record, now=NOW) == "historical"


def test_naive_reference_clock_cannot_establish_validity():
    assert record_time({"valid_to": BEFORE}, now=NOW.replace(tzinfo=None)) == "unknown"
