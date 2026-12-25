"""Protect distinct, scoped work records at the final handoff to the scorer."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .retrieval_clause_sources import identity, same_passage, usable
from .retrieval_corroboration import _separate_endpoints
from .retrieval_parts import _passage, _project, assess_parts, split_parts
from .retrieval_recall import clause_overlap, clause_terms
from .retrieval_references import lookup_keys
from .retrieval_supporting import _flag, _number

_FIELD = re.compile(
    r"(?im)^(title|done|checks?|validation|decisions?|сделано|проверки|решения):[ \t]*([^\r\n]+)"
)
_PHASE = re.compile(r"(?i)(?<![\w.-])[a-z]\d{1,4}(?![\w.-])")
_NON_FACT = re.compile(
    r"(?im)^\s*(?:[-*#>]+\s*)?(?:next(?: steps?)?|risks?(?:/notes)?|plans?|"
    r"to-?do|proposals?|планы?|далее|риски|предложения|files_touched|conversation_notes):"
)
_POST = re.compile(r"(?i)(?<![\w.-])(?:post|after)-(?=[a-z]{2,12}-\d)")
_HINTS = re.compile(
    r"(?im)^\s*(?:synonyms|синонимы|keywords|ключевые слова|questions|вопросы):"
)


def _keys(text, *, query=False):
    # Range endpoints are literal. A phase is useful for ranking only when
    # corroborated by the actual subject. Neither form changes answerability.
    return set(lookup_keys(_separate_endpoints(text), query=query)) | {
        m[0].lower() for m in _PHASE.finditer(text)
    }


def _record(row, *, include_title=True):
    source = _HINTS.split(_passage(row), maxsplit=1)[0]
    if len(source) > 6000:
        source = re.sub(r"\S+$", "", source[:6000])
    fields = _FIELD.findall(source)
    if fields:
        title = next((v for k, v in fields if k.casefold() == "title"), "")
        # A session title can name a follow-up to a task. This is only a
        # review hint and never supplies an absent literal to the answer gate.
        subject = _keys(_POST.sub("", title))
        body = "\n".join(v for k, v in fields if k.casefold() != "title")
        if not body:
            return set(), set(), ""
        return subject, _keys(body), title + "\n" + body if include_title else body
    source = _NON_FACT.split(source, maxsplit=1)[0]
    return set(), _keys(source), source


def reserve_work_records(query, project, rows, batches):
    """Interleave up to two candidates per side, preserving the first three slots."""
    if (
        not project
        or len(rows) < 4
        or not 12 <= len(query) <= 512
        or any(_flag(row, "reviewed_relevance") for row in rows[:3])
    ):
        return rows
    parts = split_parts(query) or [query]
    if len(parts) > 2:
        return rows
    wanted = [_keys(p, query=True) for p in parts]
    if not any(wanted):
        return rows
    now = datetime.now(timezone.utc)
    slots, candidates = [], []
    for i, row in enumerate(rows[:120]):
        if (
            not identity(row)
            or not usable(row, project, now)
            or _number(row, "llm_rerank_score") is not None
        ):
            continue
        if i >= 3:
            slots.append(i)
        owner, body_keys, text = _record(row)
        keys = owner | body_keys
        if not any(keys & group for group in wanted):
            continue
        candidates.append((i, owner, body_keys, clause_terms(text)))
    if not slots or not candidates:
        return rows
    groups = []
    all_terms = clause_terms(query) - set.union(*wanted)
    for part, requested in zip(parts, wanted, strict=True):
        if not requested:
            continue
        focus = clause_terms(part) - requested
        choices = []
        for i, owner, keys, terms in candidates:
            matched = (keys | owner) & requested
            if not matched:
                continue
            local = any(
                identity(hit) == identity(rows[i])
                and same_passage(hit, rows[i])
                and usable(hit, project, now)
                for hit in batches.get(part, [])[:2]
            )
            shared = clause_overlap(focus, terms)
            exact = matched & keys
            if not exact and not (
                owner & matched and (shared or (local and len(matched) >= 2))
            ):
                continue
            if all(_PHASE.fullmatch(k) for k in matched):
                if len(shared) < 2:
                    continue
            elif not (shared or local or len(exact) >= 2):
                continue
            # Prefer an owned task over mentions inside other tasks. Break
            # equal support by the existing rank, never by set iteration.
            extra = (
                clause_overlap(all_terms - focus, terms) if not all(wanted) else set()
            )
            score = (
                len(matched),
                local,
                len(shared) + len(extra),
                bool(owner & matched),
                -i,
            )
            choices.append((score, i))
        # A broad overview may already occupy the lead. Retain the best
        # distinct alternatives from the tail instead of counting it twice.
        groups.append([i for _, i in sorted(choices, reverse=True) if i >= 3][:2])
    picks = list(
        dict.fromkeys(
            group[depth] for depth in (0, 1) for group in groups if len(group) > depth
        )
    )
    if not picks:
        return rows
    order = picks + [i for i in slots if i not in picks]
    result = rows.copy()
    for target, origin in zip(slots, order, strict=True):
        result[target] = rows[origin]
    return result


def retain_direct_pair(query, project, rows):
    """Keep distinct direct work-item answers after diversity and temporal ordering."""
    parts = split_parts(query)
    if not project or len(parts) != 2 or len(rows) < 4 or _project(rows[0]) != project:
        return rows
    keys = [set(lookup_keys(part, query=True)) for part in parts]
    if not all(len(k) == 1 for k in keys) or keys[0] == keys[1]:
        return rows
    now = datetime.now(timezone.utc)
    if any(
        _flag(row, "reviewed_relevance") or _flag(row, "time_evidence")
        for row in rows[:3]
    ):
        return rows
    owners = {}
    for i, row in enumerate(rows[:10]):
        grade = _number(row, "llm_rerank_score")
        if grade is None or not 5 <= grade <= 10 or not usable(row, project, now):
            continue
        _, body_keys, _ = _record(row)
        owners[i] = {j for j, k in enumerate(keys) if k <= body_keys}
    covered = set().union(*(owners.get(i, set()) for i in range(3)))
    if len(covered) != 1:
        return rows
    missing = {0, 1} - covered
    source = next(
        (i for i, labels in owners.items() if i >= 3 and missing <= labels), None
    )
    if source is None:
        return rows
    protected = assess_parts(query, rows[:3], {})["signals"]["parts"]["positions"]
    for target in (2, 1):
        if target + 1 in protected:
            continue
        # A low full-query grade prevents promotion, not displacement.
        if (
            _project(rows[target]) != project
            or (rows[target].get("metadata") or {}).get("project", project) != project
        ):
            continue
        if target in owners and owners[target] != covered:
            continue
        if not any(covered <= owners.get(i, set()) for i in range(3) if i != target):
            continue
        result = rows.copy()
        result[source], result[target] = result[target], result[source]
        return result
    return rows
