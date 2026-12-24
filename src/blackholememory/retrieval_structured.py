"""Recover only explicit past work in the visible, ungraded session records."""

from __future__ import annotations

import re

from .retrieval_clauses import reference_rank
from .retrieval_parts import split_parts
from .retrieval_evidence import strip_questions
from .retrieval_recall import concepts
from .retrieval_references import _REF, references
from .retrieval_supporting import _WORD, _anchors, _literal, _number

_RECORD = re.compile(
    r"(?i)\A(?:[\w.-]+ )?(?:hybrid session record|checkpoint):[ \t]*\r?\n"
    r"(?:title:[ \t]*(?P<title>[^\r\n]{1,400})\r?\n)?"
    r"done:[ \t]*(?P<done>[^\r\n]{1,1600})(?=\r?\n|\Z)"
)
_BLOCK = re.compile(
    r"(?i)\b(?:not|no|never|cannot|denied|forbidden|prohibited|pending|todo|"
    r"if|unless|should|would|will|could|may|might|must|planned?|plans?|planning|"
    r"proposed|proposal|deferred|failed|unknown|unconfirmed|invalid|conflict|"
    r"не|нет|без|нельзя|запре\w+|если|при условии|долж\w+|нужно|следует|"
    r"план\w*|заплан\w*|предлож\w+|буд\w+|отлож\w+|неизвест\w*|конфликт\w*)\b"
)
_NUMERIC = re.compile(
    r"(?i)\d|\b(?:скольк\w*|числ\w*|количеств\w*|процент\w*|медиан\w*|"
    r"how (?:many|much|long)|count|number|percent\w*|median|total)\b"
)
# Match a requested action and a completed predicate inside the same statement.
_ACTIONS = (
    r"writ(?:e|ten)|wrote|append(?:ed)?|дописывали|дописали|записали|записывали",
    r"merg(?:e|ed)|объединили|объединяли|слили",
    r"bounded|filtering|limit(?:ed)?|restrict(?:ed)?|ограничили|ограничена?|ограничены|ограничено",
    r"support(?:ed)?|поддержали|поддерживал[аио]?|поддержан[аыо]?",
    r"exclud(?:e|ed)|исключили|исключены|исключено",
    r"add(?:ed)?|introduc(?:e|ed)|добавили|добавлен[аыо]?|ввели|введен[аыо]?",
    r"implement(?:ed)?|реализовали|реализован[аыо]?",
    r"fix(?:ed)?|repair(?:ed)?|исправили|исправлен[аыо]?|устранили",
    r"replac(?:e|ed)|заменили|заменен[аыо]?",
    r"preserv(?:e|ed)|kept|retain(?:ed)?|сохранили|сохранен[аыо]?",
    r"select(?:ed)?|cho(?:ose|se|sen)|выбрали|выбран[аыо]?|утвердили",
    r"set|configured?|задали|задавали|задан[аыо]?|настроили|установили",
    r"check(?:ed)?|verif(?:y|ied)|проверили|проверен[аыо]?|подтвердили",
    r"show(?:ed|n)?|показал[аои]?|выявили|обнаружили",
    r"mov(?:e|ed)|перенесли|вынесли|перенесен[аыо]?",
    r"remov(?:e|ed)|delet(?:e|ed)|удалили|удален[аыо]?|убрали",
)
_VERBS = tuple(re.compile(rf"\b(?:{words})\b", re.I) for words in _ACTIONS)
_PAST = re.compile(
    r"(?i)\b(?:[a-z]+ed|written|wrote|kept|chosen|chose|set|shown|"
    r"[а-яё]{3,}(?:ли|ла|ло|л|ен|ан|ены|аны|ено|ано|ена|ана))\b"
)
_GENERIC = set(
    "change project test check verify file path record work report action task status "
    "source support release build repository local history decision scope result repair "
    "implementation module question данные работе проверки сделали выполнено".split()
)
_FAMILIES = (
    "dependency зависимостях зависимостями",
    "reconciliation сверке сверка сверки",
    "outlier outliers выброс выбросах выброса выбросы",
    "actor actors участникам участники участников",
    "consolidation консолидации консолидацию",
    "foreign чужими чужие чужих",
    "link references ссылками ссылок",
    "launcher лаунчер лаунчера лаунчере",
    "logs журнал журналы журнале",
    "backup резервного резервных",
    "merge объединение слияние слияния",
)
_ALIAS = {w: family.split()[0] for family in _FAMILIES for w in family.split()}
_FLAGS = (
    "no_direct_answer",
    "reviewed_relevance",
    "possible_conflict",
    "open_temporal_conflict",
)


def _topics(text: str) -> set[str]:
    original = text
    for verb in _VERBS:
        text = verb.sub(" ", text)
    topics = {_ALIAS.get(t, t) for t in concepts(text)} - _GENERIC
    if re.search(r"(?i)\b(?:hard[- ]delete|окончательн\w* удалени\w*)\b", original):
        topics.add("hard-delete")
    return topics


_LOCATION = re.compile(r"\b(?:где|куда|where)\b", re.I)
_STAGE = re.compile(
    r"\b(?:на каком этапе|на какой стадии|at (?:what|which) stage)\b", re.I
)
_PLACE = re.compile(
    r"\b(?:in|at|via|on|в|через|на)\s+(?:the\s+)?(?:/[\w./-]+|[\w.-]+\s+(?:panel|dashboard|file|page|tab)|панел\w*|файл\w*)",
    re.I,
)
_SEQUENCE = re.compile(
    r"\b(?:before|after|перед|после|до)\s+(?:the\s+)?[\w-]+(?:\s+[\w-]+)?", re.I
)
_EVENT_OWNER = re.compile(r"(?i)\b(?:после внедрения|after implementing)\s+$")
_DETAIL_ALIASES = {
    "пакетных": "batch",
    "batches": "batch",
    "аренду": "lease",
    "расхождения": "drift",
    "состояние": "state",
    "границы": "boundary",
}
_DETAIL_FILLER = set(
    "этапе стадии stage decision обработки проверять query посмотреть внедрения "
    "see view find inspect available visible checked processing".split()
)


def _detail_terms(text: str) -> set[str]:
    # Keep protocol and field names even when search treats them as common.
    literals = set(
        re.findall(r"(?i)\b(?:rest|mcp|http|api|state|состояние)\b", text.lower())
    )
    return {
        _DETAIL_ALIASES.get(w, w) for w in concepts(text) | literals
    } - _DETAIL_FILLER


def _detail_span(question: str, done: str) -> tuple[int, int] | None:
    """Bind the subject and destination or event order in a short completed fact."""
    location = _LOCATION.search(question)
    if not location and not _STAGE.search(question):
        return None
    if re.search(
        r'(?i)["«“\x60]|\b(?:если|при|кроме|только|или|либо|unless|except|only|or|during|before|after|перед|после)\b',
        question,
    ):
        return None
    wanted = _detail_terms(question)
    if len(wanted) < 3:
        return None
    parts = list(re.finditer(r"[^;!\r\n]+?(?:[.!](?=\s|$)|(?=;|$))", done))
    for i, part in enumerate(parts):
        if re.search(
            r"(?i)\b(?:old|formerly|previously|instead|but|or|раньше|ранее|вместо|или|но)\b|,\s+",
            part[0],
        ):
            continue
        if not wanted <= _detail_terms(part[0]):
            continue
        if location and _PLACE.search(part[0]):
            return part.span()
        if not location:
            if _SEQUENCE.search(part[0]):
                return part.span()
            # Only a labelled check directly following the scope may inherit it.
            if i + 1 < len(parts) and re.fullmatch(
                r"(?i)\s*(?:preflight|validation|check|проверка)\s+"
                + _SEQUENCE.pattern
                + r"\.?\s*",
                parts[i + 1][0],
            ):
                return part.start(), parts[i + 1].end()
    return None


def _parts(query: str, keys: tuple[str, ...]) -> list[str]:
    parts = split_parts(query) or [query]
    if len(parts) == 1 and len(keys) == 2:
        # Only an unambiguous conjunction between the two work references.
        left, right = list(_REF.finditer(query))
        joins = list(
            re.finditer(r"(?i)\s+(?:и|and)\s+", query[left.end() : right.start()])
        )
        if len(joins) == 1:
            cut = left.end() + joins[0].start()
            parts = [query[:cut], query[left.end() + joins[0].end() :]]
    return parts if [references(part) for part in parts] == [(k,) for k in keys] else []


def _matches(part: str, statement: str) -> bool:
    required = [verb for verb in _VERBS if verb.search(part)]
    if not required or not all(verb.search(statement) for verb in required):
        return False
    if not all(
        any(_PAST.fullmatch(m[0]) for m in verb.finditer(statement))
        or (
            any(m[0].lower() == "filtering" for m in verb.finditer(statement))
            and re.search(r"(?i)\bimplemented\b", statement)
        )
        for verb in required
    ):
        return False
    names, quotes = _anchors(part, _WORD.findall(part))
    words = {_literal(w) for w in _WORD.findall(statement)}
    if not names <= words or any(
        " ".join(q) not in statement.casefold() for q in quotes
    ):
        return False
    shared = _topics(part) & _topics(statement)
    return bool(shared) and (
        len(shared) >= 2 or bool(names & shared) or len(_topics(part)) == 1
    )


def _outcome(part, body, done):
    """For an outcome, require a completed change and a linked, factual decision."""
    if not re.search(r"(?i)\b(?:происходило|произошло|happened)\b", part):
        return None
    if not re.search(
        r"(?i)\b(?:committed|implemented|completed|реализовали|завершили)\b", done
    ):
        return None
    entries = list(re.finditer(r"(?im)^decisions:[ \t]*([^\r\n]+)", body))
    if len(entries) != 1 or len(entries[0][1]) > 1200:
        return None
    entry = entries[0]
    shared = _topics(part) & _topics(done)
    if not shared or references(entry[1]) or "?" in entry[1]:
        return None
    if any(
        _BLOCK.search(c) and _topics(c) & _topics(part) for c in entry[1].split(";")
    ):
        return None
    for clause in re.finditer(r"[^;]+", entry[1]):
        if _BLOCK.search(clause[0]):
            continue
        terms = _topics(clause[0]) & _topics(part)
        if (
            len(terms) >= 3
            and shared & terms
            and terms - shared
            and re.search(
                r"(?i)\b(?:blocks?|preserves?|retains?|removes?|блокирует|сохраняет|удаляет)\b",
                clause[0],
            )
        ):
            return entry.start(1) + clause.start(), entry.start(1) + clause.end()
    return None


def structured_evidence(query: str, rows: list[dict]) -> list[dict]:
    """Return original offsets for every reference, or abstain on any ambiguity."""
    from .retrieval_policy import historical_question

    if not query or len(query) > 512 or not rows or _BLOCK.search(query):
        return []
    keys = references(query)
    plain = _REF.sub(" ", query)
    if (
        not 1 <= len(keys) <= 2
        or len(_REF.findall(query)) != len(keys)
        or _NUMERIC.search(plain)
        or re.search(
            r"(?i)\b(?:why|почему|зачем|reason|причин\w*|without|unless|before|до)\b",
            plain,
        )
        or not historical_question(query)
    ):
        return []
    parts = _parts(query, keys)
    if not parts:
        return []
    found = {}
    projects = set()
    for pos, row in enumerate(rows[:3], 1):
        meta = row.get("metadata") or {}
        if any(
            source.get("llm_rerank_score") is not None
            or any(source.get(k) for k in _FLAGS)
            for source in (row, meta)
        ):
            return []
        projects.add(row.get("project") or meta.get("project"))
        body = row.get("content") or row.get("memory")
        if (
            not isinstance(body, str)
            or len(body) > 12288
            or not (record := _RECORD.match(body))
        ):
            continue
        title, done = record["title"] or "", record["done"]
        # A slug is routing metadata. Only a separate literal in done can certify it.
        title_ids, done_ids = references(title), references(done)
        if (
            len(done_ids) == 1
            and title.lower().startswith(done_ids[0] + "-")
            and len(title_ids) == 1
        ):
            title_ids = ()
        owners = set(title_ids + done_ids)
        if not set(owners).intersection(keys):
            continue
        if (
            len(owners) != 1
            or _BLOCK.search(title + "\n" + done)
            or "?" in done
            or re.search(r"(?im)^(?:title|done):", body[record.end() :])
        ):
            return []
        key = next(iter(owners))
        if key in found:
            return []
        part = keys.index(key) + 1
        question = _REF.sub(" ", parts[part - 1])
        if len(keys) == 1 and (owner := _REF.search(query)):
            # Only the implementation of this very task is implicit in done.
            question = (
                _EVENT_OWNER.sub("", query[: owner.start()])
                + " "
                + query[owner.end() :]
            )
        if len(keys) == 1 and (detail := _detail_span(question, done)):
            # A bilingual match can have a poor lexical rank. Require a
            # leading semantic hit and an exact task owner in that case.
            if reference_rank(row) or (
                _number(row, "semantic_rank") in (1, 2)
                and 1 <= (_number(row, "lexical_rank") or 0) <= 32
                and 0.6 <= (_number(row, "raw_qdrant_score") or 0) <= 1
            ):
                start, end = detail
                origin = record.start("done")
                found[key] = dict(
                    position=pos, part=part, start=origin + start, end=origin + end
                )
                continue
        if not reference_rank(row):
            return []
        if (
            part == 2
            and not split_parts(query)
            and not any(v.search(question) for v in _VERBS)
        ):
            verbs = [m[0] for v in _VERBS if (m := v.search(parts[0]))]
            if len(verbs) == 1 and re.match(r"(?i)^(?:в|in)\s", parts[1]):
                question = verbs[0] + " " + question
        if outcome := _outcome(question, strip_questions(body), done):
            found[key] = dict(position=pos, part=part, start=outcome[0], end=outcome[1])
            continue
        for sentence in re.finditer(r"[^;!\r\n]+?(?:[.!](?=\s|$)|(?=;|$))", done):
            if _matches(question, _REF.sub(" ", sentence[0])):
                start = record.start("done") + sentence.start()
                found[key] = dict(
                    position=pos, part=part, start=start, end=start + len(sentence[0])
                )
                break
    if not all(projects) or len(projects) != 1 or len(found) != len(keys):
        return []
    return [found[key] for key in keys]
