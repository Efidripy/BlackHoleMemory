"""Presentation of source time and verbatim excerpts on visible search pages."""

from collections.abc import Mapping
from datetime import datetime, timezone

from .retrieval_snippets import evidence_snippet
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
        row.pop("confirmed_parts", None)
        spans = _confirmed_spans(
            response.get("answerability") or {},
            pos,
            row.get("content") or row.get("memory"),
        )
        if spans:
            row["confirmed_parts"] = list(spans)
        annotated.append(row)
    if annotated:
        response["memories"] = annotated


def _confirmed_spans(answerability, position, content):
    """Only mark clauses with a verified slice of this exact visible record."""
    signals = answerability.get("signals") or {}
    parts = signals.get("parts") or {}
    if (
        answerability.get("status") not in {"weak", "confident"}
        or parts.get("status") not in {"partial", "complete"}
        or signals.get("possible_conflict")
        or signals.get("open_temporal_conflict")
        or not isinstance(content, str)
    ):
        return {}
    positions = parts.get("positions") or []
    spans = {}
    for ref in (signals.get("part_evidence") or [])[:6]:
        if not isinstance(ref, Mapping) or ref.get("position") != position:
            continue
        part, start, end = ref.get("part"), ref.get("start"), ref.get("end")
        if (
            type(part) is int
            and 1 <= part <= len(positions)
            and positions[part - 1] == position
            and type(start) is int
            and type(end) is int
            and 0 <= start < end <= len(content)
        ):
            spans[part] = (start, end)
    return spans


def annotated_snippet(response, item, content, query, limit, position):
    """Mark only those confirmed clauses actually visible in this excerpt."""
    signals = (response.get("answerability") or {}).get("signals") or {}
    refs = signals.get("part_evidence") or signals.get("local_evidence") or []
    passage = item.get("session_passage")
    selected = refs
    if passage and not any(
        isinstance(r, Mapping) and r.get("position") == position for r in refs
    ):
        selected = [dict(passage, position=position)]
    snippet, has_more = evidence_snippet(content, query, limit, selected, position)
    spans = _confirmed_spans(response.get("answerability") or {}, position, content)
    if len(set(spans.values())) > 1:
        # Distant sentences can both fit even when their intervening text cannot.
        excerpts = " … ".join(content[a:b] for a, b in sorted(set(spans.values())))
        if len(excerpts) <= limit and any(
            content[a:b] not in snippet for a, b in spans.values()
        ):
            snippet, has_more = excerpts, True
    visible = [part for part, (a, b) in spans.items() if content[a:b] in snippet]
    return snippet, has_more, visible
