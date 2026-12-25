"""Presentation of source time and verbatim excerpts on visible search pages."""

from datetime import datetime, timezone

from .retrieval_record_time import record_time
from .retrieval_session_passages import session_passage


def annotate_page(response: dict) -> None:
    """Derive annotations only for visible records, after abstention."""
    now = datetime.now(timezone.utc)
    annotated = []
    query = response.get("query") or ""
    for pos, original in enumerate(response.get("memories") or [], 1):
        state = record_time(original, now=now)
        row = dict(original)
        row.pop("record_time", None)
        if state != "unknown" or row.get("content") or row.get("memory"):
            row["record_time"] = state
        row.pop("session_passage", None)
        if pos <= 5 and state not in ("future", "conflict", "expired"):
            if span := session_passage(query, row):
                row["session_passage"] = span
        annotated.append(row)
    if annotated:
        response["memories"] = annotated
