"""Bounded compound-query coverage over already authorized retrieval results."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .retrieval_record_time import record_time
from .temporal_contract import temporal_timestamp
from .retrieval_language import (
    _GENERIC,
    _PART,
    _concepts,
    _words,
    compare_language,
    has_answer_focus,
)
from .retrieval_evidence import strip_questions
from .retrieval_event_intent import _NAME, _PAST, _completed_predicate, future_date
from .retrieval_binding import _BREAK, assertion_matches
from .retrieval_readings import check_request, check_span, inherit_metric
from .retrieval_supporting import (
    _APPENDIX as _SEARCH_TERMS,
    _HEADER,
    _QUOTED,
    _WORD,
    _anchors,
    _literal,
    _terms,
)

_WINDOW = 24
_MAX_PARTS = 6
_QUESTION = (
    r"(?:как(?:ой|ая|ое|ие|ую|их|им|ими|ом|ого|ому|ов[аоы]?)?|где|что|чем|чего|чему|кто|когда|"
    r"почему|зачем|куда|откуда|сколько|"
    r"how|where|when|who|why|what|which|whose|can|does|did|is|are|do(?=\s+(?:I|we|you|they)\b))\b"
)
_BOUNDARY = re.compile(
    rf"(?:\?\s+|;\s*|\n+)(?:(?:и|а|and)\s+)?|"
    r"(?:,\s*|\s+)(?:и|а)\s+(?=(?:насколько|[а-яё]{3,}(?:ли|ла|ло|ет|ют|ит|ат|ят)\s+ли)\b)|"
    rf"(?:,\s*(?:(?:и|а|and)\s+)?|\s+(?:и|а|and)\s+)"
    rf"(?=(?:(?:в|на|из|от|для|с|по|при|to|in|from|for|under)\s+)?{_QUESTION})",
    re.I,
)
_APPENDIX = re.compile(
    r"(?im)^[ \t]*(?:вопросы|questions|синонимы|synonyms|generated questions)\s*:"
)
_EXCLUDED = ("open_temporal_conflict", "possible_conflict", "no_direct_answer")
_METHOD = re.compile(r"(?i)^(?:как\b|каким способом\b|how\b(?! (?:long|much|many)\b))")
_PAST_METHOD = re.compile(r"(?i)\b(?:did|was|were|[а-яё]{3,}л[аио]?)\b")
_CONDITION = re.compile(
    rf"^(?:if|when|after|in|for|under|если|когда|после)\b[^,;?]{{2,200}},\s*(?={_QUESTION})",
    re.I,
)
_TIME_HEADER = re.compile(
    rf"^(?:in|during|at the (?:time|close|end|start) of)\b[^,;?\n]{{2,200}},\s*(?={_QUESTION})",
    re.I,
)


def question_body(query: str) -> str:
    """Keep a time header only with the first independent past question."""
    header = _TIME_HEADER.match(query)
    if not header:
        return query
    first = _BOUNDARY.search(query)
    if not first or first.end() != header.end():
        return query
    body = query[header.end() :]
    wording = _NAME.sub(" ", _BOUNDARY.split(body, maxsplit=1)[0].casefold())
    if not (_PAST.search(wording) or _completed_predicate(wording)) or future_date(query):
        return query
    return body


def split_parts(query: str) -> list[str]:
    """Require explicit clause boundaries. Bare conjunctions may join names."""
    if not query or len(query) > 1024:
        return []
    # Keep reported facts attached to the verb ("verify that ...").
    query = re.sub(
        r"(?i)\b((?:убед|убежда|провер|подтверд|выясн|сообщ|сказа|указа)\w+),\s+(?=что\b)|"
        r"\b(после того|до того|перед тем),\s+(?=как\b)",
        r"\1\2 ",
        query,
    )
    parts = [
        part.strip(" \t\r\n.,?!;")
        for part in _BOUNDARY.split(query.strip().rstrip("?;"), maxsplit=_MAX_PARTS)
    ]
    # "If the service stops, how do I restart it?" has one question.
    # Keep introductory conditions attached rather than counting them as answers.
    if len(parts) >= 2 and (
        _CONDITION.match(query.strip()) or question_body(query.strip()) != query.strip()
    ):
        parts[:2] = [parts[0] + ", " + parts[1]]
    if len(parts) == 2 and parts[1].casefold() in {
        "что делать",
        "как это починить",
        "what to do",
    }:
        return []
    if not 2 <= len(parts) <= _MAX_PARTS:
        return []
    if any(len(part) > 512 or not _concepts(_words(part)) for part in parts):
        return []
    if len({part.casefold() for part in parts}) != len(parts):
        return []
    return parts


_PRONOUN = re.compile(
    r"(?i)(?<![\w.-])(?:it|its|them|their|он[аои]?|его|е[её]|их|ему|ей|"
    r"н[её]м|него|не[её]|ней|ними|них|нему|ним)(?![\w-]|\.\w)"
)


def _subject(part: str) -> str | None:
    """Only inherit one contiguous name, never a choice between entities."""
    words = _WORD.findall(part)
    required, quoted = _anchors(part, words)
    required = {word for word in required if not word.isdecimal()}
    if quoted:
        if len(quoted) != 1 or required.difference(quoted[0]):
            return None
        return _QUOTED.search(part)[0]
    matches = [m for m in _WORD.finditer(part) if _literal(m[0]) in required]
    if not matches or len(matches) > 5:
        return None
    phrase = part[matches[0].start() : matches[-1].end()]
    if phrase.split() != [m[0] for m in matches]:
        return None
    return phrase


def resolved_parts(parts: list[str]) -> list[str]:
    """Resolve unambiguous follow-ups without changing original evidence keys."""
    result = parts.copy()
    for i, part in enumerate(parts[1:], 1):
        if not _PRONOUN.search(part) or any(_anchors(part, _WORD.findall(part))):
            continue
        subject = _subject(result[i - 1])
        if subject and len(_PRONOUN.findall(part)) == 1:
            resolved = _PRONOUN.sub(lambda _: subject, part)
            if len(resolved) <= 512:
                result[i] = resolved
    return result


def _project(record: dict) -> str:
    return record.get("project") or (record.get("metadata") or {}).get("project") or ""


def _source(record: dict) -> str:
    value = record.get("content") or record.get("memory") or ""
    return value[:12289] if isinstance(value, str) else ""


def _passage(record: dict) -> str:
    metadata = record.get("metadata") or {}
    if any(record.get(key) or metadata.get(key) for key in _EXCLUDED):
        return ""
    source = strip_questions(_source(record))
    if len(source) > 12288:
        source = source[: max(0, source.rfind("\n"), source.rfind(". ") + 1)]
    source = _APPENDIX.split(source, maxsplit=1)[0]
    return _SEARCH_TERMS.split(source, maxsplit=1)[0]


_NON_FACT = re.compile(
    r"(?i)^\s*(?:[-*#>]+\s*)?(?:\*\*)?(?:next(?: steps?)?|to[- ]?do|plans?|"
    r"proposals?|checks|risks?|questions?|tags|intent|scope|validation|"
    r"summary of tasks|task id|requested|request|цель|запрос|задача|"
    r"дальше|далее|следующи[ей] шаги?|планы?|предложени[ея]|проверки|риски|"
    r"вопросы?|теги)\s*(?::|$|\*\*)"
)
_FUTURE = re.compile(
    r"(?i)\b(?:propos(?:e|es|ed|al)|suggest(?:ed|s)?|plan(?:s|ned|ning)?|will|would|"
    r"should|might|todo|планиру\w*|запланир\w*|предлага\w*|предлож\w*|"
    r"намечен\w*|будет|будут|следует|предстоит|нужно|надо)\b"
)
_FACT_LABEL = re.compile(
    r"(?i)^\s*(?:done|decisions?|facts?|results?|сделано|решени[ея]|итог|факт|результат):"
)
_CHECK_LABEL = re.compile(r"(?i)^\s*(?:checks|validation|проверки)\s*:\s*")
_OUTCOME = re.compile(
    r"(?i)\b(?:passed|failed|pass|fail|verified|validated|observed|measured|"
    r"пройдены?|прошл[аио]|провален[аы]?|подтвержден[оаы]?|измерен[оаы]?|"
    r"ok\s*=\s*(?:true|false)|\d+\s*/\s*\d+|\d+(?:[.,]\d+)?\s*(?:ms|мс))\b"
)
_UNVERIFIED = re.compile(
    r"(?i)\b(?:if|unless|expect(?:ed|ing)?|target|pending|scheduled|must|"
    r"next|todo|not|never|would|may|could|or|если|не|либо|или|ожида\w*|"
    r"долж\w*|план\w*|цель|проверить|запустить)\b"
)
_FOLLOWING_FACT = re.compile(r"(?i)\r?\n[ \t]*(?:done|сделано):[ \t]*")


def _truncated_lead(passage: str, end: int, text: str) -> bool:
    """Some checkpoints repeat a clipped subject line as a complete fact."""
    label = _FOLLOWING_FACT.match(passage, end)
    if not label:
        return False
    body = passage[label.end() : label.end() + 1600].split("\n", 1)[0].strip()
    prefix = text.strip()
    start = prefix.find(body[:32])
    return (
        start >= 0
        and len(body) > len(prefix) - start >= 32
        and body.startswith(prefix[start:])
    )


def _sentences(passage: str):
    """Keep offsets through filtering, even for repeated text in a heading."""
    skip_section = False
    for line in re.finditer(r"[^\n]+", passage):
        text = line[0]
        if line.start() == 0 and _truncated_lead(passage, line.end(), text):
            continue
        checks = _CHECK_LABEL.match(text)
        if checks:
            # Only the labeled line can report results. A following unlabeled
            # checklist is still untrusted, even after a successful run.
            skip_section = True
            if _UNVERIFIED.search(text) or _FUTURE.search(text):
                continue
        elif _NON_FACT.match(text):
            skip_section = True
            continue
        if _FACT_LABEL.match(text) or re.match(r"^\s*#{1,6}\s", text):
            skip_section = False
        if (skip_section and not checks) or _HEADER.match(text) or len(text) > 1600:
            continue
        start = checks.end() if checks else 0
        for boundary in _PART.finditer(text + "\n"):
            end = boundary.start() + (boundary[0][0] in ".!")
            raw = text[start:end]
            offset = line.start() + start + len(raw) - len(raw.lstrip())
            start = boundary.end()
            sentence = raw.strip()
            if (
                not sentence
                or len(sentence) > 1024
                or boundary[0].startswith("?")
                or "?" in sentence
                or sentence.endswith(":")
                or _HEADER.match(sentence)
                or _NON_FACT.match(sentence)
                or _FUTURE.search(sentence)
                or (
                    checks
                    and (not _OUTCOME.search(sentence) or _BREAK.search(sentence))
                )
            ):
                continue
            yield offset, offset + len(sentence)


_SIZE_QUERY = re.compile(
    r"\b(?:сколько строк|какого размера|число строк|количество строк|how many lines|what size)\b",
    re.I,
)
_SIZE_VALUE = re.compile(
    r"\b\d+\s+(?:lines?|строк[аи]?|bytes?|байт\w*|[kmgt]i?b)\b", re.I
)
_PORT_QUERY = re.compile(r"(?i)\b(?:како[йм]|what|which)\s+(?:порт[уе]?|port)\b")
_PORT_VALUE = re.compile(r"(?i)\b(?:порт[уе]?|port)\s*(?:[:=]|is|—)?\s*(\d{1,5})\b")
_LOCATION = re.compile(r"(?i)\b(?:где|where)\b")
_PLACE = re.compile(
    r"(?i)(?:\b(?:в|во|на|под|у|in|on|under|at|inside|within|into)\s+\S+"
    r"|[/\\]\w+|\b(?:folder|directory|каталог\w*|папк\w*)\s+\S+)"
)


def _mixed_ids(terms) -> set[str]:
    return {
        term
        for term in terms
        if any(c.isdigit() for c in term) and any(c.isalpha() for c in term)
    }


def release_size(part: str, passage: str) -> bool:
    return _measurement(part, passage) is not None


def _measurement(part: str, passage: str) -> tuple[int, int] | None:
    """A version in a release lead can scope an adjacent measured assertion."""
    if not _SIZE_QUERY.search(part) or any(c in part for c in '"«“`'):
        return None
    from .retrieval_time import _versions, _VERSION

    wanted = _versions(part.casefold())
    if len(wanted) != 1:
        return None
    subject = _VERSION.sub(" ", part)
    if any(c.isdigit() for c in subject):
        return None
    sentences = [span for span in _sentences(passage[:3000]) if span[1] <= 1400][:4]
    if not sentences:
        return None
    lead, lead_end = sentences[0]
    if _versions(passage[lead:lead_end].casefold()) != wanted:
        return None
    terms = _concepts(_words(subject)).keys()
    topics = terms - _GENERIC - {"line", "main", "release"}
    previous = lead
    for start, end in sentences:
        if passage[previous:start].strip():
            break
        previous = end
        sentence = passage[start:end]
        if set(_versions(sentence.casefold())) - set(wanted):
            break
        for clause in re.split(r",\s+", sentence):
            if not _SIZE_VALUE.search(clause):
                continue
            present = _concepts(_words(clause)).keys()
            overlap = topics & present
            if "line" in terms and "line" not in present:
                continue
            if not (len(overlap) >= 2 or (overlap and "line" in terms)):
                continue
            if compare_language(subject, clause).safe and assertion_matches(
                subject, clause
            ):
                return lead, end
    return None


def _coverage(
    parts: list[str], records: list[dict], *, as_of=None
) -> list[dict[int, tuple[int, int]]]:
    """One source must support a clause, including what distinguishes it."""
    original = inherit_metric(parts)
    parts = resolved_parts(original)
    ambiguous = {
        i for i in range(1, len(parts))
        if parts[i] == original[i] and _PRONOUN.search(parts[i])
        and not any(_anchors(parts[i], _WORD.findall(parts[i])))
        and any(_anchors(parts[i - 1], _WORD.findall(parts[i - 1])))
    }
    strict = [check_request(p) for p in parts]
    terms = [set(_concepts(_words(part))) for part in parts]
    actions = [
        words & {"restore", "restart"} if _METHOD.match(part) else set()
        for part, words in zip(parts, terms, strict=True)
    ]
    differences = [[row - other for other in terms if row - other] for row in terms]
    support = []
    try:
        now = temporal_timestamp(as_of) if as_of else datetime.now(timezone.utc)
    except (ValueError, TypeError):
        return [{} for _ in records[:_WINDOW]]
    if now is None:
        return [{} for _ in records[:_WINDOW]]
    for record in records[:_WINDOW]:
        covered = {}
        support.append(covered)
        if _project(record) != _project(records[0]):
            continue
        meta = record.get("metadata") or {}
        if any(
            layer.get("lifecycle") not in (None, "active") or layer.get("archived_at")
            for layer in (record, meta)
        ) or record_time(record, now=now) in ("conflict", "expired", "future"):
            continue
        grade = (record.get("metadata") or {}).get("llm_rerank_score")
        if grade is None:
            grade = record.get("llm_rerank_score")
        if grade is not None and (
            type(grade) not in (int, float) or not 5 <= grade <= 10
        ):
            continue
        passage = _passage(record)
        if not passage:
            continue
        # strip_questions may have removed one leading prompt and whitespace.
        source = _source(record)
        origin = (
            0
            if source.startswith(passage)
            else source.find(passage, source.find("\n") + 1)
        )
        if origin < 0:
            continue
        for i, part in enumerate(parts):
            if i in ambiguous:
                continue
            span = _measurement(part, passage) or check_span(part, passage)
            if span:
                covered[i] = origin + span[0], origin + span[1]
        for start, end in _sentences(passage):
            sentence = passage[start:end]
            present = _concepts(_words(sentence)).keys()
            for index, part in enumerate(parts):
                if index in ambiguous or strict[index] or index in covered or not (terms[index] & present):
                    continue
                if part != original[index]:
                    focus = _concepts(_words(_PRONOUN.sub(" ", original[index]))).keys()
                    if not (focus & present) or not present - terms[index] - _GENERIC:
                        continue
                if not all(delta & present for delta in differences[index]):
                    continue
                if actions[index] and (
                    not actions[index] <= present
                    or (_PAST_METHOD.search(part) and not present - terms[index] - _GENERIC)
                ):
                    continue
                if not has_answer_focus(part, sentence) or not assertion_matches(
                    part, sentence
                ):
                    continue
                if _LOCATION.search(part) and "log" in terms[index] and not _PLACE.search(sentence):
                    continue
                if _SIZE_QUERY.search(part) and (
                    not _SIZE_VALUE.search(sentence)
                    or ("line" in terms[index] and "line" not in present)
                ):
                    continue
                named_port = False
                if _PORT_QUERY.search(part):
                    # The identifier and the measured port must describe the
                    # same subject. Do not mix values across a list of hosts.
                    ports = _PORT_VALUE.findall(sentence)
                    ids = _mixed_ids(terms[index])
                    if (
                        len(ports) != 1
                        or not 1 <= int(ports[0]) <= 65535
                        or (ids and _mixed_ids(present) != ids)
                        or re.search(r",\s+|\s+(?:but|но|а)\s+", sentence, re.I)
                    ):
                        continue
                    named_port = bool(ids)
                match = compare_language(part, sentence)
                # Long natural questions include introductory words. Permit a
                # lower fraction only with multiple distinct concepts, a
                # translation/inflection and a new fact in the same sentence.
                aligned = (
                    match.safe
                    and match.matched >= 4
                    and match.expanded >= 2
                    and match.coverage >= 0.4
                    and len((terms[index] & present) - _GENERIC) >= 3
                    and bool(present - terms[index])
                )
                # Technical questions often include incidental words that
                # never occur in the assertion. Require new information in
                # the same sentence as the named subject and two other terms.
                named_fact = (
                    match.safe
                    and match.matched >= 3
                    and match.coverage >= 0.4
                    and bool(
                        _mixed_ids(terms[index]) or any("_" in w for w in terms[index])
                    )
                    and len((terms[index] & present) - _GENERIC) >= 3
                    and len(present - terms[index]) >= 2
                    and not re.search(r"(?i)\b(?:why|почему|зачем)\b", part)
                )
                if (
                    match.supported
                    or aligned
                    or named_fact
                    or (
                        named_port
                        and match.safe
                        and match.matched >= 2
                        and match.coverage >= 0.4
                    )
                    or (match.safe and match.total == 1 and terms[index] - _GENERIC)
                ):
                    covered[index] = origin + start, origin + end
            if len(covered) == len(parts):
                break
    return support


def _anchor_positions(parts, records, positions):
    """Distinguish a located passage from a fully supported answer.

    Long questions with technical nouns often have little surface overlap
    with a terse statement. Locate names and identifiers in the body without
    allowing a heading, the generated appendix or another project to supply them.
    """
    parts = resolved_parts(parts)
    concepts = [set(_concepts(_words(part))) - _GENERIC for part in parts]
    anchors = []
    for part in parts:
        words = _WORD.findall(part)
        required, quoted = _anchors(part, words)
        required -= {"если", "после", "при", "when", "after", "the"}
        anchors.append((required, quoted, _terms(words)))
    located = list(positions)
    for index, row in enumerate(records[:_WINDOW], 1):
        if all(located):
            break
        if _project(row) != _project(records[0]):
            continue
        passage = _passage(row)
        for start, end in _sentences(passage):
            line = passage[start:end]
            if len(line) < 20:
                continue
            words = _WORD.findall(line)
            tokens = list(map(_literal, words))
            found = _terms(words)
            translated = _concepts(_words(line)).keys()
            for i, (required, quoted, terms) in enumerate(anchors):
                if located[i] or len(terms) < 3 or not required.issubset(tokens):
                    continue
                if any(
                    not any(
                        tuple(tokens[j : j + len(q)]) == q for j in range(len(tokens))
                    )
                    for q in quoted
                ):
                    continue
                common = terms & found
                # Unique mixed identifiers can locate a passage even across
                # languages. They are never proof that every clause was answered.
                mixed = bool(_mixed_ids(required))
                distinct = all(
                    common - other for j, (_, _, other) in enumerate(anchors) if j != i
                )
                if distinct and (
                    mixed or len(common) >= 3 or (required and len(common) >= 2)
                ):
                    located[i] = index
                    continue
                # Cross-language support can locate a useful passage even
                # when the requested parameter or value is missing. Do not
                # promote it into the array of confirmed positions.
                shared = translated & concepts[i]
                if (
                    len(shared) >= 3
                    and all(
                        shared - other for j, other in enumerate(concepts) if i != j
                    )
                    and compare_language(parts[i], line).safe
                ):
                    located[i] = index
    return located


def _ranked_indices(parts, records, support):
    indices = list(range(len(support)))
    if len(indices) < 3:
        return indices
    slots = [
        i
        for i in range(1, len(support))
        if _project(records[i]) == _project(records[0])
    ]
    order = slots.copy()
    covered = set(support[0])
    for pos, slot in enumerate(slots):
        if slot > len(parts) or len(covered) == len(parts):
            break
        best = max(order[pos:], key=lambda i: len(support[i].keys() - covered))
        if not support[best].keys() - covered:
            break
        order.remove(best)
        order.insert(pos, best)
        covered.update(support[best])
    for slot, index in zip(slots, order):
        indices[slot] = index
    return indices


def rank_parts(query: str, records: list[dict]) -> list[dict]:
    """Reserve one slot per independent clause in addition to the lead."""
    parts = split_parts(query)
    if not parts or len(records) < 3:
        return records
    indices = _ranked_indices(parts, records, _coverage(parts, records))
    return [records[i] for i in indices] + records[len(indices) :]


def initial_coverage(query: str, hits: list[dict]) -> dict:
    """Reuse the ranking proof when inspecting the first candidate per clause."""
    parts = split_parts(query)
    if not parts:
        return {}
    support = _coverage(parts, hits)
    prefix = _ranked_indices(parts, hits, support)[: len(parts) + 1]
    return _part_detail(parts, [hits[i] for i in prefix], [support[i] for i in prefix])


def supported_tail(query, result, memories):
    """Recheck a five-record subject miss against exact, in-window assertions."""
    from .retrieval_corroboration import missing_subjects

    signals = result["signals"]
    parts = signals.get("parts") or {}
    if (
        result.get("reason") != "missing_named_subjects"
        or parts.get("status") != "complete"
        or not 5 < max(parts["positions"]) <= 7
        or any(
            signals.get(k)
            for k in ("open_temporal_conflict", "possible_conflict", "time_intent")
        )
    ):
        return False
    assertions = []
    for part, ref in zip(split_parts(query), signals["part_evidence"], strict=True):
        source = _source(memories[ref["position"] - 1])
        citation = source[ref["start"] : ref["end"]]
        if missing_subjects(part, [{"content": citation}]):
            return False
        assertions.append(citation)
    return not missing_subjects(query, [{"content": "\n".join(assertions)}])


def verified_refusal(query, result, memories):
    """Revisit a soft refusal only with distinct cited answers on this page."""
    from .retrieval_corroboration import missing_subjects
    from .retrieval_references import lookup_keys
    from .retrieval_supporting import _flag

    signals = result["signals"]
    detail = signals.get("parts") or {}
    if (
        result.get("status") != "none"
        or result.get("reason") not in {"low_query_coverage", "context_only"}
        or detail.get("status") != "complete"
        or max(detail["positions"]) > 7
        or any(signals.get(k) for k in ("open_temporal_conflict", "possible_conflict", "time_intent"))
    ):
        return False
    sources = set()
    parts = split_parts(query)
    proofs = signals.get("part_evidence", [])
    if not parts or len(proofs) != len(parts):
        return False
    for part, ref in zip(parts, proofs, strict=True):
        row = memories[ref["position"] - 1]
        identity = (row.get("metadata") or {}).get("source_id") or row.get("id")
        if not isinstance(identity, str) or not identity.strip() or identity in sources or _flag(row, "reviewed_relevance"):
            return False
        quote = _source(row)[ref["start"]:ref["end"]]
        keys = set(lookup_keys(part, query=True))
        if not keys or not keys <= set(lookup_keys(quote)) or missing_subjects(part, [{"content": quote}]):
            return False
        terms = _concepts(_words(quote)).keys() - _GENERIC
        asked = _concepts(_words(part)).keys()
        if len(terms - asked) < 2 or len(terms & asked) < 2:
            return False
        sources.add(identity)
    return True


def _additional_context(query, memories):
    """Only spend a larger window on evidence tied to a requested clause."""
    from .retrieval_recall import clause_overlap, clause_terms
    from .retrieval_references import lookup_keys

    if not query:
        # Older callers may only have a precomputed assessment.
        return True
    if len(memories) <= 5:
        return False
    now = datetime.now(timezone.utc)
    keys = set(lookup_keys(query, query=True))
    lead = _project(memories[0])
    clauses = split_parts(query)
    pool = None
    for row in memories[5:7]:
        if not lead or _project(row) != lead or record_time(row, now=now) in (
            "future", "expired", "conflict"
        ):
            continue
        if any(layer.get("lifecycle") not in (None, "active") or layer.get("archived_at")
               for layer in (row, row.get("metadata") or {})):
            continue
        text = _passage(row)[:3000]
        if not text:
            continue
        if keys.intersection(lookup_keys(text)):
            return True
        if pool is None:
            pool = set().union(*(clause_terms(_passage(h)[:3000]) for h in memories[:5]))
        extra = clause_terms(text)
        for clause in clauses:
            if lookup_keys(clause, query=True):
                # With a named task, novel vocabulary from another ticket
                # cannot extend this clause's evidence window.
                continue
            terms = clause_terms(clause)
            if len(clause_overlap(terms, extra) - clause_overlap(terms, pool)) >= 2:
                return True
    return False


def evidence_window(result: dict, memories: list[dict], *, query: str = "") -> dict:
    """Describe the smallest useful reader prefix. Never alter the API page."""
    signals = result.get("signals") or {}
    parts = signals.get("parts")
    flags = ("open_temporal_conflict", "possible_conflict")
    conflict = any(signals.get(k) for k in flags)
    if (not parts and not conflict) or result.get("status") == "none":
        return result
    available = min(len(memories), 7)
    parts = parts or {}
    positions = parts.get("positions", [])
    # A passage located by a name is a reason to read further, not proof.
    # Never label a clause verified from a source outside the visible prefix.
    located = parts.get("candidate_positions", positions)
    required = max((p for p in located if p), default=0)
    if not all(positions):
        # Additional topical material can distract from the evidence.
        # Never treat extra rows as verification of missing clauses.
        ungraded_pair = len(positions) == 2 and not any(positions) and all(
            row.get("llm_rerank_score") is None
            and (row.get("metadata") or {}).get("llm_rerank_score") is None
            for row in memories[:available]
        )
        expand = ungraded_pair and _additional_context(query, memories)
        required = max(required, 7 if expand or len(positions) != 2 else 5)
    if conflict:
        # A single marked record does not locate the opposing account.
        # In that case read the whole bounded prefix, even for a simple query.
        marked = [
            i for i, row in enumerate(memories[:available], 1)
            if any(row.get(k) or (row.get("metadata") or {}).get(k) for k in flags)
        ]
        required = max(required, marked[-1] if len(marked) >= 2 else available)
    size = min(available, 3 if required <= 3 else 5 if required <= 5 else 7)
    missing = [i for i, pos in enumerate(positions, 1) if not pos or pos > size]
    window = {
        "size": size,
        "missing_parts": missing,
        "complete": not missing and not conflict,
    }
    return {**result, "signals": {**signals, "evidence_window": window}}


def _part_detail(parts, memories, support):
    positions = [
        next((i for i, row in enumerate(support, 1) if part in row), None)
        for part in range(len(parts))
    ]
    covered = sum(position is not None for position in positions)
    complete = covered == len(parts)
    detail = {
        "total": len(parts),
        "covered": covered,
        "status": "complete" if complete else "partial" if covered else "unsupported",
        "positions": positions,
    }
    if not complete:
        located = _anchor_positions(parts, memories, positions)
        if located != positions:
            detail["candidate_positions"] = located
            detail["located"] = sum(pos is not None for pos in located)
            if not covered:
                detail["status"] = "context_only"
    return detail


def assess_parts(query: str, memories: list[dict], base: dict, *, as_of=None) -> dict:
    """Expose only source positions on this page. Never increase confidence."""
    parts = split_parts(query)
    if not parts:
        return base
    support = _coverage(parts, memories, as_of=as_of)
    detail = _part_detail(parts, memories, support)
    evidence = []
    for part, position in enumerate(detail["positions"]):
        if position is not None:
            start, end = support[position - 1][part]
            evidence.append(
                {"part": part + 1, "position": position, "start": start, "end": end}
            )
    signals = {
        **(base.get("signals") or {}),
        "parts": detail,
        "part_evidence": evidence,
    }
    result = {**base, "signals": signals}
    if detail["status"] != "complete" and base.get("status") == "confident":
        result.update(status="weak", reason="incomplete_parts")
    return result
