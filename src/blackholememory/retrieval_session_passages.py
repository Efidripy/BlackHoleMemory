"""Locate verbatim completed work in one already authorized session record."""

from __future__ import annotations

import re

from .retrieval_parts import _FUTURE, _OUTCOME, _sentences
from .retrieval_recall import clause_overlap, clause_terms
from .retrieval_references import references
from .retrieval_supporting import _APPENDIX, _WORD, _anchors, _literal, _valid_grade

_HEADER = re.compile(
    r"(?i)(?:[\w.-]+ )?(?:hybrid session record|(?:workflow )?checkpoint):"
)
_FIELD = re.compile(
    r"(?i)(title|заголовок|done|сделано|выполнено|итог|результат|decisions?|решени[ея]|"
    r"checks?|validation|проверк[аи]|валидация):[ \t]*(.*)"
)
_END = re.compile(
    r"(?i)^(?:[-*#]+\s*)?(?:files_touched|conversation_notes|transcript_ref|generated\b|"
    r"сгенерирован\w*\b|вопросы\b|questions?\b|\x60{3}|~~~)"
)
_INLINE = re.compile(
    r"(?i)\b(?:next(?: steps?)?|risks?(?:/notes)?|checks?|decisions?|done|"
    r"план[ы]?|риски|далее|проверки|решени[ея]|сделано|questions?|вопросы|"
    r"generated questions|keywords|synonyms|синонимы|ключевые слова)\s*:"
)
_OPEN = re.compile(
    r"(?i)\b(?:task_open|in[ _-]progress|ongoing|wip|(?:still|currently|is) running|"
    r"в работе|в процессе|продолжается|выполняется|не заверш[её]н\w*)\b"
)
_UNSAFE = re.compile(
    r"(?i)\?|\b(?:if|unless|must|pending|maybe|unknown|unconfirmed|not yet|"
    r"scheduled|expected|to[ -]?do|risks?|conflicts?|generated|not run|not tested|"
    r"consider|later|tomorrow|to be|если|возможно|позже|завтра|ожида\w*|"
    r"долж\w*|предлага\w*|план\w*|предполож\w*|"
    r"риск\w*|конфликт\w*|неизвест\w*|не подтвержд\w*|сгенерирован\w*|ли)\b"
)
_COMPLETED = re.compile(
    r"(?i)\b(?:[a-z]{3,}ed|done|built|rebuilt|chose|chosen|kept|set|wrote|written|ran|"
    r"готово|[а-яё]{3,}(?:[ияыу]л|ли|ла|ло|[еёая]н[аоы]?|ят[аоы]?))\b"
)
_CHOICE = re.compile(
    r"(?i)\b(?:decided|chosen|chose|adopted|selected|rejected|agreed|"
    r"решили|выбрали|выбран[аыо]?|отказались|утвердили|согласовали|приняли)\b"
)
_POLICY = re.compile(
    r"(?i)\b(?:remains?|requires?|uses?|retains?|preserves?|is the|keep|retain|"
    r"оста[её]тся|является|использу[ею]\w*|сохраня[ею]\w*|оставляем|"
    r"принято|решено)\b|\s[—=]\s"
)
_OBSERVED = re.compile(
    r"(?i)\b(?:ok|green|succeeded|successful|checked|tested|подтвердили|"
    r"проверил[аи]?|проверен[аоы]?|успешн[аоы]?|пройд[её]н[аоы]?)\b"
)
_VERIFY = re.compile(
    r"(?i)\b(?:checks?|checked|tests?|tested|verification|verified|validation|"
    r"проверк\w*|проверил\w*|тест\w*|подтвердил\w*|валидаци\w*)\b"
)
_DECIDE = re.compile(r"(?i)\b(?:decisions?|choose|choice|adopt|решени\w*|выбор\w*)\b")
_WHY = re.compile(r"(?i)\b(?:why|reason|rationale|почему|зачем|причин\w*)\b")
_COUNT = re.compile(r"(?i)\b(?:how many|how much|сколько|количеств\w*)\b")
_CAUSE = re.compile(
    r"(?i)\b(?:because|reason|due to|so that|to avoid|since|потому что|"
    r"так как|поскольку|чтобы|из-за|причин\w*)\b"
)
_FILLER = set(
    "decision pass check test validation verification acceptance session task outcome "
    "result chose choose chosen selected reason rationale made about happened adopt "
    "про завершилась закончилось закончилась работа сделали сделано выполнили выполнены "
    "провели внесли выполнили выполнена получили стало итогом подтвердила "
    "какова выбора cause".split()
)


def _fields(body: str, record: dict) -> dict[str, tuple[int, str]]:
    """Parse only top-level fields, preserving offsets in the original string."""
    typed = False
    for _ in range(3):
        if not isinstance(record, dict):
            break
        if not _valid_grade(record) or any(
            record.get(key)
            for key in (
                "possible_conflict",
                "open_temporal_conflict",
                "no_direct_answer",
                "reviewed_relevance",
                "generated",
                "synthetic",
            )
        ):
            return {}
        if str(record.get("status", "")).casefold() in {
            "active",
            "open",
            "running",
            "pending",
        } or _OPEN.search(str(record.get("status", ""))):
            return {}
        if record.get("provenance") == "synthetic":
            return {}
        key = str(record.get("upsert_key", ""))
        typed |= (
            record.get("artifact_kind") in ("session-record", "checkpoint")
            or key.startswith("session-record:")
            or (key.startswith("checkpoint:") and ":workflow:" in key)
        )
        record = record.get("metadata")

    fields = {}
    for i, line in enumerate(re.finditer(r"[^\r\n]+", body)):
        text = line[0].rstrip()
        if not i:
            if _HEADER.fullmatch(text):
                continue
            if not typed or not _FIELD.fullmatch(text):
                return {}
        if _END.match(text.strip()) or _APPENDIX.match(text):
            break
        field = _FIELD.fullmatch(text)
        if not field:
            continue
        label = field[1].casefold()
        if label in ("title", "заголовок"):
            kind = "title"
        elif label.startswith(("decision", "решени")):
            kind = "decision"
        elif label.startswith(("check", "validation", "проверк", "валидаци")):
            kind = "verification"
        else:
            kind = "outcome"
        if kind in fields or _OPEN.search(field[2]):
            return {}
        fields[kind] = (line.start() + field.start(2), field[2])
    return fields


def _kind(section: str, quote: str) -> str | None:
    observed = _OUTCOME.search(quote) or _OBSERVED.search(quote)
    if section == "verification":
        return "verification" if observed else None
    if section == "decision":
        return "decision" if _COMPLETED.search(quote) or _POLICY.search(quote) else None
    if _CHOICE.search(quote):
        return "decision"
    if observed and _VERIFY.search(quote):
        return "verification"
    return "outcome" if _COMPLETED.search(quote) or observed else None


def session_passage(query: str, record: dict) -> dict | None:
    """Return one half-open source span, without changing access, grade or record."""
    body = record.get("content") or record.get("memory")
    if not query or len(query) > 512 or not isinstance(body, str) or len(body) > 12288:
        return None
    fields = _fields(body, record)
    done = fields.get("outcome", (0, ""))[1]
    if not done or _INLINE.search(done) or _FUTURE.search(done) or _UNSAFE.search(done):
        return None
    if not (_COMPLETED.search(done) or _OUTCOME.search(done) or _OBSERVED.search(done)):
        return None

    wanted = clause_terms(query) - _FILLER
    names, quotes = _anchors(query, _WORD.findall(query))
    if not (wanted or names or quotes):
        return None
    why = _WHY.search(query)
    count = _COUNT.search(query)
    verify = _VERIFY.search(query)
    decide = _DECIDE.search(query) or _CHOICE.search(query)
    # A short check can omit a unique task ID. Never inherit names from a
    # plan, a risk, another check or a generated search appendix.
    owners = set(references(fields.get("title", (0, ""))[1] + "\n" + done))
    inherited = owners & names if len(owners) == 1 else set()
    subjects = wanted - clause_terms(" ".join(names))
    best = None
    rank = (0, 0)
    for section, (offset, text) in fields.items():
        if (
            section == "title"
            or _INLINE.search(text)
            or _UNSAFE.search(text)
            or _FUTURE.search(text)
        ):
            continue
        for start, end in _sentences(text):
            quote = text[start:end]
            kind = _kind(section, quote)
            if not kind or (count and not re.search(r"\b\d+\b", quote)):
                continue
            if (verify and kind != "verification") or (
                decide and not verify and kind != "decision"
            ):
                continue
            if why and not _CAUSE.search(quote):
                continue
            words = list(map(_literal, _WORD.findall(quote)))
            if any(
                not any(tuple(words[i : i + len(q)]) == q for i in range(len(words)))
                for q in quotes
            ):
                continue
            borrowed = (
                inherited if section != "outcome" and not references(quote) else set()
            )
            if not names.issubset(set(words) | borrowed):
                continue
            shared = clause_overlap(wanted, clause_terms(quote))
            if not (shared or names or quotes):
                continue
            if subjects and not subjects.intersection(shared):
                continue
            if not names and not quotes and len(shared) < min(2, len(wanted)):
                continue
            score = (1 + len(shared), int(kind == "outcome" or bool(verify or decide)))
            if score > rank:
                rank = score
                best = {"kind": kind, "start": offset + start, "end": offset + end}
    return best
