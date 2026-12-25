"""Verify one local assertion per question in ungraded, structured work reports."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from .retrieval_corroboration import missing_subjects
from .retrieval_language import _concepts, _words
from .retrieval_observations import (
    observation,
    parallel_suites,
    registry_reading,
    suite_reading,
)
from .retrieval_parts import _passage, _project, _source, split_parts
from .retrieval_readings import check_request
from .retrieval_record_time import record_time
from .retrieval_references import lookup_keys, references, revisions
from .retrieval_supporting import _APPENDIX, _FLAGS, _flag, _value
from .retrieval_time import _MONTH_DAY, _MONTH_NUMBERS

_FIELD = re.compile(
    r"(?im)^(title|done|checks|validation|decisions?|next|risks/notes|conversation_notes|"
    r"заголовок|сделано|проверки|решения):[ \t]*([^\r\n]+)"
)
_HEADER = re.compile(
    r"(?i)^(?:[\w.-]+ )?(?:hybrid session record|(?:workflow )?checkpoint):$"
)
_NOTES = {"risks/notes", "conversation_notes", "next"}
_QUALIFIER = re.compile(
    r"(?i)\b(?:except|unless|but|instead|maybe|possibly|postponed|deferred|"
    r"unconfirmed|hypothetical|uncertain|provided|conditional|retracted|"
    r"кроме|только|отложен\w*|возможно|услови\w*|вместо)\b"
)
_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9_]{1,15}\b")
# A free-text caption between the graph name and a suite may switch owners.
_METRIC = re.compile(
    r"(?i)(?:(?:parser registry|inventory|projection|lifecycle|mixed)[= ]"
    r"(?:[a-f0-9]{8,64}|\d+(?:[/+]\d+)*)|"
    r"\d+/\d+ parser/inventory(?:, \d+/\d+)?(?:, parser_errors=\d+)?)"
)
_BASELINE = re.compile(
    r"(?i)([\w.-]+) baseline (?:graph \d+/\d+, )?(?:unresolved \d+/\d+, )?"
    r"(?:parser errors \d+, )?conventions? (\d{1,10}) proposals?/(\d{1,10}) accepted\.?"
)
_UNCERTAIN = re.compile(
    r"(?i)\?|\b(?:planned|pending|if|unless|expected|example|sample|mock|unknown|"
    r"maybe|may|might|could|would|should|risk|possible|unconfirmed|hypothetical|"
    r"invalid|not|never|no|не|нет|если|возможно|ожида\w*|пример|планируется)\b"
)
_PENDING = re.compile(
    r"(?i)\?|\b(?:pending|unknown|unverified|proposed|scheduled|planned|example|sample|expected|"
    r"mock|invalid|cancelled|canceled|unavailable|if|unless|should|would|must|might|todo|not|never|"
    r"если|ожида\w*|пример|цель|не|неверн\w*|ошибочн\w*|планируется|будет)\b"
)
_REFERENCE = re.compile(
    r"(?i)\b[a-z][a-z0-9]*(?:[-_./][\w]+){2,}\b|\b[a-z]{2,}\d+[a-z]+\b"
)
_NUMBERS = (
    "zero ноль",
    "one один одну одна",
    "two две два",
    "three три",
    "four четыре",
    "five пять",
    "six шесть",
    "seven семь",
    "eight восемь",
    "nine девять",
    "ten десять",
)
_NUMBER_WORDS = {
    word: str(n) for n, words in enumerate(_NUMBERS) for word in words.split()
}
_AMOUNT = r"(?:\d{1,10}|" + "|".join(_NUMBER_WORDS) + ")"
_COUNT = re.compile(rf"(?i)(?<![\w.-]){_AMOUNT}(?![\w-]|\.\d)")
_SCHEMA = re.compile(r"(?i)\b[a-z][\w-]*(?:\.[\w-]+)+\.v\d+\b")
_DIGEST = re.compile(r"(?i)\b[a-z]+_[a-f0-9]{8,64}\b")
# Keep these equivalents local. They are useful for reading work reports, not
# global query expansion or arbitrary product-name normalization.
_EQUIVALENTS = (
    "focused профильных профильные",
    "passed pass успешно прошло прошли",
    "merge merged слияния слияние",
    "managed управляемой управляемого",
    "ui интерфейса интерфейс",
    "worktree рабочего-дерева",
    "panel панели панель",
    "conflict conflicts конфликтов",
    "architecture архитектурная",
    "bind bound binding привязана связан связывал",
    "lease аренду аренды",
    "resource resources ресурсов ресурса",
    "record позиций заданий задачи",
    "dependency dependencies зависимостей",
    "author authors авторов",
    "aligned согласованных",
    "canonical канонический",
    "synchronized синхронизирован синхронизирована",
    "commit committed коммит коммите коммитом",
    "benchmark бенчмарка бенчмарк",
    "inventory инвентаризации",
    "language languages языков",
    "outlier outliers выбросов",
    "utility полезности",
    "actor actors участников",
    "redacted скрытыми",
    "identifier identity",
    "child children дочерних",
    "code код",
    "returned вернул",
    "proposal proposals предложений",
    "accepted принято",
    "convention conventions соглашениям",
    "demote demoting",
    "workflow workflows",
    "answer response",
    "fix исправления исправлены fixes",
    "limit bounded",
    "plan план плану",
    "enable includes included",
    "count счетчик",
    "severity серьезности",
    "issue vulnerability vulnerabilities проблемы",
    "range диапазон",
    "search поисковый",
    "level уровни",
    "independent независимая",
    "question questions вопросах",
    "preview предпросмотр",
    "data данным",
    "pause паузе",
    "gateway шлюза",
    "active активной",
    "taxonomy таксономического",
    "immediately немедленного",
    "expose появления",
    "configuration configures",
    "resume продолжением",
)
_ALIASES = {word: group.split()[0] for group in _EQUIVALENTS for word in group.split()}
_FILLER = set(
    "какому каким сколько каком значение ходе рамках момент закрытия закрытии закрытию "
    "находилась оставалось показал показала содержала содержит добавили этапе проверил "
    "появился имели уже затем очередной самом среди учет во именно какую после включая "
    "использовала наблюдали насчитывал "
    "was happened using involving during many at moment closure close closed following "
    "при каких из во какого check value use result".split()
)


def _terms(text: str) -> set[str]:
    text = re.sub(r"(?i)\b(?:дочерних процессов|child processes)\b", "children", text)
    text = re.sub(
        r"(?i)\b(?:проверка|оценка) на (\d+) вопросах\b",
        r"evaluation \1 questions",
        text,
    )
    text = re.sub(r"(?i)\bво время\b", " ", text)
    text = re.sub(r"(?i)\bрабочего дерева\b", "worktree", text)
    text = re.sub(r"(?i)\b(\d+)-questions?\b", r"\1 questions", text)
    words = _words(text)
    words.extend(path.rsplit("/", 1)[-1] for path in words[:] if "/" in path)
    # Slash-delimited result labels and hyphenated English compounds carry
    # their own topics. Full literal identities are checked independently.
    words += re.findall(
        r"[a-z]{2,}", " ".join(w for w in words if re.search(r"[-/_.]", w))
    )
    terms = {
        _NUMBER_WORDS.get(t, _ALIASES.get(t, t)) for t in _concepts(words)
    } - _FILLER
    if _SCHEMA.search(text):
        terms.update(("identifier", "schema", "contract"))
    if re.search(r"\b\d+\.\d+\.\d+\b", text):
        terms.add("version")
    if re.search(r"(?i)\b(?:focused|targeted) \d+ passed\b", text):
        terms.add("test")
    if re.search(r"(?i)\b\d+(?:\.\d+)? ?(?:ms|s|мс|сек)\b", text):
        terms.add("time")
        if re.search(r"(?i)\bp\d{2,3}\b", text):
            terms.add("latency")
        if re.search(r"\b\d+[-–]\d+", text):
            terms.add("range")
    if re.search(r"(?i)\b(?:returned|возвращен) [1-5]\d\d\b", text):
        terms.update(("code", "answer"))
    if re.search(r"\b\w+=\d+/\d+", text):
        terms.add("count")
    if re.search(r"(?i)\b(?:api|revision|коммит) [a-f0-9]{7,40}\b", text):
        terms.add("revision")
    if re.search(r"(?i)\bрабочий api\b", text):
        terms.add("running")
    severity = re.findall(
        r"(?i)\b(\d{1,5}) (?:critical|high|moderate|low|medium)\b", text
    )
    if severity and "issue" in terms:
        terms.update(("severity", "level", str(sum(map(int, severity)))))
    return terms


def _answer(part: str, terms: set[str], text: str, field: str) -> bool:
    """Require the requested property and its value in the same assertion."""
    local = _terms(text)
    common = terms & local
    if (
        not common
        or (terms & {"live", "staging", "production", "local", "remote", "dev"}) - local
    ):
        return False
    if field == "done" and re.search(r"(?i)\bwhat happened\b", part):
        # A recorded negative outcome is factual, including an explicit
        # contrast with a rejected alternative after the comma.
        statement = re.split(r"(?i),\s+not\b", text, maxsplit=1)[0]
        return bool(
            not _PENDING.search(statement)
            and len(terms & _terms(statement)) >= 4
            and re.search(
                r"(?i)\b(?:disabled|discarded|removed|rejected|retained|enabled)\b",
                statement,
            )
        )
    # A queue can explicitly report zero pending items. Keep the exception
    # confined to numeric counters, never to a free-standing "pending".
    checked = text
    if "count" in terms and "pause" in terms and field == "checks":
        checked = re.sub(r"(?i)\bpending=0(?=\s|$)", "", text)
    if _PENDING.search(checked):
        return False
    if re.search(r"(?i)\b(?:сколько|how many)\b", part):
        if not _COUNT.search(text):
            return False
        if terms & {"passed", "test", "focused", "full"}:
            readings = re.findall(
                r"(?i)\b(?:\d+ (?:tests? )?passed|pass[=: ]+\d+)\b", text
            )
            return bool(
                "passed" in local
                and (terms & {"full", "focused", "launcher", "session", "ui"}) <= local
                and common - {"passed", "test"}
                and len(readings) == 1
                and not re.search(
                    r"(?i)\b(?:skipped|failed|excluded|пропущены|исключены)\b",
                    text.partition(readings[0])[0],
                )
                and not re.search(r"(?i)\b(?:across|combined|всего|суммарно)\b", text)
            )
        if (
            len(common) < 2
            or not (terms & {"accepted", "failed", "record", "queue"}) <= local
        ):
            return False
        if "accepted" in terms:
            return bool(re.search(rf"(?i)\b{_AMOUNT} accepted\b", text))
        if "record" in terms:
            if "queue" in terms:
                # Bind the queue label immediately before the reading.
                named = re.search(
                    rf"(?i)\b(?:queue|очеред\w*)(?: [\w-]+)?[ :(]+{_AMOUNT} (?:records?|entries|записей|заданий)\b",
                    text,
                )
                if (
                    not named
                    or len(re.findall(r"(?i)\b(?:queue|очеред\w*)\b", text)) != 1
                ):
                    return False
                if not (terms & {"hook", "event", "worker"}) <= local:
                    return False
            return bool(
                re.search(
                    rf"(?i)\b{_AMOUNT} (?:[a-zа-я]+ ){{0,2}}(?:records?|entries|записей|заданий)\b",
                    text,
                )
            )
        return False
    if "version" in terms:
        matches = list(
            re.finditer(r"(?i)\b([\w-]+) (?:version )?v?\d+\.\d+\.\d+\b", text)
        )
        return bool(
            len(common) >= 2
            and sum(bool(_terms(m[1]) & (common - {"version"})) for m in matches) == 1
            and not re.search(
                r"(?i)\b(?:removed|deleted|replaced|uninstalled|удален|заменен)\b", text
            )
        )
    if "commit" in terms:
        return "commit" in local and len(common) >= 2 and len(revisions(text)) == 1
    if "revision" in terms:
        return (
            "revision" in local
            and "api" in common
            and bool(re.search(r"(?i)\bapi [a-f0-9]{7,40}\b", text))
        )
    if "count" in terms:
        return (
            len(
                [
                    key
                    for key in re.findall(
                        r"(?i)\b([\w-]+)\s*=\s*\d+\s*/\s*\d+\b", text.casefold()
                    )
                    if key in common
                ]
            )
            == 1
        )
    if "severity" in terms:
        return "severity" in local and "issue" in common and len(common) >= 3
    if "graph" in terms:
        return "bind" in local and bool(_DIGEST.search(text))
    if terms & {"schema", "contract"}:
        return bool(_SCHEMA.search(text) and common - {"schema", "contract"})
    if "validator" in terms:
        return "validator" in local and bool(re.search(r"\b\d+/\d+\b", text))
    if "latency" in terms:
        for label in re.findall(r"(?i)\bp\d{2,3}\b", part):
            if not re.search(rf"(?i)\b{label}[=: ]+\d+(?:\.\d+)? ?(?:ms|мс)\b", text):
                return False
        return bool(
            common - {"latency"} and re.search(r"\b\d+(?:\.\d+)? ?(?:ms|мс)\b", text)
        )
    if "code" in terms and "answer" in terms:
        return "returned" in local and bool(re.search(r"\b[1-5]\d\d\b", text))
    if re.search(r"(?i)\b(?:value|значение)\b", part):
        keys = [key for key in terms if "_" in key]
        return bool(keys) and all(
            len(re.findall(rf"(?i)\b{re.escape(key)}[ :=]+(?:true|false)\b", text)) == 1
            for key in keys
        )
    return False


def _fields(row: dict):
    body = _source(row)
    if not body or len(body) > 12288:
        return None
    content = _APPENDIX.split(_passage(row), maxsplit=1)[0]
    if not content or not body.startswith(content):
        return None
    header = content.splitlines()[0]
    fields = {}
    for match in _FIELD.finditer(content):
        kind = match[1].casefold()
        if kind in fields or len(match[2]) > 1600:
            return None
        fields[kind] = (match.start(2), match[2])
    if not ({"done", "сделано"} & fields.keys()):
        return None
    done = fields.get("done", fields.get("сделано"))[1]
    if re.search(
        r"(?i)\b(?:cancelled|canceled|invalid|invalidated|unverified|unknown|planned|pending|отменен\w*|планируется|неизвест\w*)\b",
        done,
    ):
        return None
    if not _HEADER.fullmatch(header) and not (
        {"checks", "validation", "проверки"} & fields.keys()
    ):
        return None
    return fields


def _note_match(
    part: str, field: str, clause: str, prefix: str, wanted: set[str]
) -> bool:
    """Notes require a typed observation. Future action evidence retains its label."""
    if (
        _UNCERTAIN.search(re.sub(r"(?i)\b(?:planned|should)\b", "", part.rstrip("?")))
        or _PENDING.search(prefix)
        or _QUALIFIER.search(clause)
        or len(clause) > 250
    ):
        return False
    missing = wanted - _terms(prefix + "\n" + clause)
    if field == "next":
        if _asks_for_refresh(part):
            # Keep both the explicit condition and the instruction. A
            # user asking what *was* refreshed never enters this branch.
            condition, _, instruction = clause.partition(", ")
            names = set(_ACRONYM.findall(part))
            return bool(
                not missing - {"update"}
                and re.match(r"(?i)^if .+ must .+", condition)
                and not _PENDING.search(re.sub(r"(?i)\b(?:if|must)\b", "", condition))
                and re.fullmatch(
                    r"(?i)(?:restart/)?refresh [\w.-]+(?: [\w.-]+){0,3}\.?", instruction
                )
                and not _UNCERTAIN.search(instruction)
                and names
                and names == set(_ACRONYM.findall(condition))
                and names == set(_ACRONYM.findall(instruction))
                and len(wanted & _terms(prefix)) >= 2
                and len(wanted & _terms(condition)) >= 4
            )
        if re.search(r"(?i)\b(?:запланировали|planned)\b", part):
            return bool(
                not missing
                - {
                    "запланировали",
                    "следующим",
                    "шагом",
                    "access",
                    "planned",
                    "next",
                    "step",
                }
                and re.match(
                    r"(?i)^(?:design|implement|add|build|create|prepare|update)\b",
                    clause,
                )
                and not _PENDING.search(clause)
                and (wanted & _terms(prefix) & _terms(clause))
                - {"data", "plan", "access"}
                and (
                    "access" not in wanted
                    or re.search(r"(?i)\b(?:read-only|access)\b", clause)
                )
            )
        if re.search(r"(?i)\b(?:перед продолжением|before resuming)\b", part):
            return bool(
                not missing - {"требовалось", "before", "resuming"}
                and "plan" in _terms(prefix)
                and re.match(r"(?i)^resume only after .+\bconfigures? \w+", clause)
                and not _PENDING.search(clause)
            )
        return False
    if _PENDING.search(clause) or _UNCERTAIN.search(clause):
        return False
    if field == "conversation_notes":
        title = prefix.splitlines()[0].casefold()
        labels = re.findall(r"(?i)\b[a-z]+-\d+\b", clause)
        return bool(
            not missing
            - {
                "исполнителю",
                "тогда",
                "пришлось",
                "повторить",
                "попытку",
                "retry",
                "why",
            }
            and re.search(r"(?i)\b(?:почему|why)\b", part)
            and re.search(r"(?i)\b(?:повторить попытку|retry)\b", part)
            and title in {name.casefold() for name in _REFERENCE.findall(part)}
            and labels
            and title.endswith("-".join(labels).casefold())
            and re.fullmatch(
                r"(?i)(?:[a-z]+-\d+ )+retry (?:after|due to) (?:prior )?[\w-]+ (?:error|failure)\.?",
                clause,
            )
        )
    if {"answer", "code", "returned"} <= wanted:
        reading = re.fullmatch(
            r"(?i)([\w.-]+) (?:endpoint )?returned [1-5]\d\d\.?", clause
        )
        return bool(
            reading
            and reading[1].casefold() in wanted
            and not missing - {"старом", "report"}
        )
    if missing:
        return False
    if "severity" in wanted:
        counts = re.findall(
            r"(?i)\b(\d+) (?:critical|high|moderate|low|medium)\b", clause
        )
        amounts = {term for term in wanted if term.isdecimal()}
        return bool(
            re.fullmatch(
                r"(?i)[\w.-]+ reports? \d+ (?:critical|high|moderate|low|medium)"
                r"(?:(?:,| and) \d+ (?:critical|high|moderate|low|medium))*"
                r" (?:dependency )?(?:issues?|vulnerabilit(?:y|ies))\.?",
                clause,
            )
            and clause.split()[0].casefold() in wanted
            and (not amounts or amounts == {str(sum(map(int, counts)))})
            and _answer(part, wanted, clause, field)
        )
    # A bare risk flag cannot establish a current value. Only a specifically
    # requested historical closeout snapshot may cite a literal environment flag.
    return bool(
        re.search(r"(?i)\b(?:закрытия|closeout|closure)\b", part)
        and re.search(r"(?i)\b(?:closed|closeout|completed|закрыт\w*)\b", prefix)
        and re.fullmatch(
            r"(?i)(?:live|production|staging|dev|local) [a-z]+_\w+[ :=]+(?:true|false)\.?",
            clause,
        )
        and _answer(part, wanted, clause, field)
    )


def _asks_for_refresh(part: str) -> bool:
    return bool(
        re.search(
            r"(?i)\b(?:что (?:нужно|следует) обновить|what should be refreshed)\b", part
        )
    )


def _completed_change(part: str, fields: dict) -> bool:
    """Only an observed result from a completed, identified change may follow it."""
    split = re.split(r"(?i)\b(?:после|after)\b", part)
    if len(split) == 1:
        return True
    if len(split) != 2:
        return False
    condition = _terms(split[1])
    done = fields.get("done", fields.get("сделано"))[1]
    if re.search(r"(?i)\b(?:при паузе|at pause)\b", split[0]):
        keys = set(references(split[1]))
        title = fields.get("title", (0, ""))[1]
        return bool(
            keys
            and keys == set(references(title)) == set(references(done))
            and "pause" in _terms(title)
            and "count" in _terms(split[0])
            and not _PENDING.search(done)
            and not _QUALIFIER.search(done)
            and re.search(
                r"(?i)\b(?:completed|closed|verified|finished|завершен\w*|проверен\w*)\b",
                done,
            )
        )
    return bool(
        condition & {"update", "limit"}
        and len(condition) >= 3
        and condition <= _terms(done)
        and set(lookup_keys(part, query=True)) & set(lookup_keys(done))
        and re.search(
            r"(?i)\b(?:updated|bounded|обновлен[аоы]?|ограничен[аоы]?)\b", done
        )
        and not _PENDING.search(done)
        and not re.search(
            r"(?i)\b(?:before|previously|prior|baseline|old|original|до|ранее|прежн\w*)\b",
            done,
        )
    )


def _match(part: str, row: dict, fields: dict, keys: set[str], terms: set[str]):
    if not fields:
        if _UNCERTAIN.search(part.rstrip("?")) or _QUALIFIER.search(part):
            return None
        return registry_reading(_passage(row), keys, terms)
    if span := observation(part, terms, keys, _source(row).splitlines()[0], fields):
        return span
    gate = bool(re.search(r"(?i)\b(?:перед продолжением|before resuming)\b", part))
    if re.search(
        r"(?i)\b(?:before|до|перед|если|if|unless|without|не|not|except|кроме)\b",
        re.sub(r"(?i)\b(?:перед продолжением|before resuming)\b", "", part),
    ) or not _completed_change(part, fields):
        return None
    prefix = "\n".join(
        text
        for kind, (_, text) in fields.items()
        if kind in {"title", "заголовок", "done", "сделано"}
    )
    names = {w.casefold() for w in _REFERENCE.findall(part)}
    advice = _asks_for_refresh(part)
    if not keys and not names and not advice:
        return None
    owners = set(references(prefix))
    # A plan can enumerate several numbered subitems followed by a separate
    # ADR. Only the complete enumeration can qualify its baseline count.
    plan = prefix.partition(";")[0]
    pairs = re.findall(r"(?i)\b([a-z]+\d+)\.\d+/([a-z]+-\d+)\b", plan)
    baseline = bool(
        pairs
        and {key.casefold() for _, key in pairs} == keys
        and not set(references(plan))
        - keys
        - {sub.casefold() for sub in re.findall(r"(?i)\b[a-z]+\d+\.\d+(?=/)", plan)}
        and all(parent.casefold() in _terms(part) for parent, _ in pairs)
        and {"accepted", "plan", "proposal", "enable"} <= _terms(part)
        and re.search(r"(?i)\bplan (?:now )?includes\b", plan)
        and not _PENDING.search(plan)
    )
    if len(owners) > 1 and not owners <= keys and not baseline:
        return None
    if (
        not advice
        and not keys.intersection(lookup_keys(prefix))
        and not any(name in prefix.casefold() for name in names)
    ):
        return None
    # A day and month may be written as an ISO date in a report heading.
    for date in _MONTH_DAY.finditer(part.casefold()):
        suffix = f"-{_MONTH_NUMBERS[date['month']]:02d}-{int(date['day']):02d}"
        if not re.search(rf"\b\d{{4}}{suffix}\b", _source(row).splitlines()[0]):
            return None
    cleaned = _MONTH_DAY.sub("", part.casefold())
    wanted = _terms(cleaned) - keys
    if len(wanted) < 2:
        return None
    matches = []
    for field, (offset, line) in fields.items():
        if field in {"title", "заголовок"}:
            continue
        if (
            gate or advice or re.search(r"(?i)\b(?:запланировали|planned)\b", part)
        ) and field != "next":
            continue
        for match in re.finditer(r"[^;]+", line):
            clause = match[0].strip()
            start = offset + match.start() + len(match[0]) - len(match[0].lstrip())
            if field in _NOTES:
                surrounding = line[: match.start()] + " " + line[match.end() :]
                if (
                    not baseline
                    and not _UNCERTAIN.search(line[: match.start()])
                    and not _PENDING.search(surrounding)
                    and not _QUALIFIER.search(surrounding)
                    and keys <= set(lookup_keys(prefix))
                    and (
                        field == "conversation_notes"
                        or not set(references(clause)) - keys
                    )
                    and not missing_subjects(
                        part, [{"content": prefix + "\n" + clause}]
                    )
                    and _note_match(part, field, clause, prefix, wanted)
                ):
                    if field == "next":
                        if match.start() != 0:
                            continue
                        start = _source(row).rfind("\n", 0, offset) + 1
                    matches.append((start, offset + match.end()))
                continue
            if baseline and (
                field != "checks"
                or not (reading := _BASELINE.fullmatch(clause))
                or reading[1].casefold() not in wanted
                or int(reading[3]) > int(reading[2])
                or len(re.findall(r"(?i)\baccepted\b", line)) != 1
            ):
                continue
            if re.search(r"(?i)\b(?:после|after)\b", part) and (
                field not in {"done", "checks", "validation", "сделано", "проверки"}
                or re.search(
                    r"(?i)\b(?:before|prior|previously|baseline|old|original|до|ранее|прежн\w*)\b",
                    clause,
                )
            ):
                continue
            # A caption can give an observed count before a colon introduces
            # commentary. Only the complete label and parenthesized reading
            # are then cited. Never clip a leading negative or hypothesis.
            if re.search(r"(?i)\(\d+ (?:records?|entries|записей|заданий)\)", clause):
                if re.search(
                    r"(?i)\b(?:invalid|cancelled|unknown|unverified|planned|пример|неверн\w*)\b",
                    clause,
                ):
                    continue
                clause = re.split(r"(?<=\w):\s+", clause, maxsplit=1)[0]
            context = prefix + "\n" + clause
            topics = _terms(context)
            if field == "checks" and {"focused", "passed", "test"} <= wanted:
                # The leading graph identity scopes an otherwise terse suite
                # only on a single-subject, single-suite check line.
                labels = [
                    word.strip()
                    for word in line[: match.start()].split(";")
                    if word.strip()
                ]
                owner = labels and re.fullmatch(
                    r"(?i)([\w.-]+) graph_[a-f0-9]{8,64}(?: digest=[a-f0-9]{8,64})?",
                    labels[0],
                )
                if (
                    owner
                    and owner[1].casefold() in wanted
                    and len(_DIGEST.findall(line)) == 1
                    and len(re.findall(r"(?i)\b(?:focused|passed)\b", line)) == 2
                    and not _UNCERTAIN.search(line[: match.start()])
                    and not re.search(
                        r"(?i)\b(?:other|another|except|different|instead)\b", line
                    )
                    and all(_METRIC.fullmatch(metric) for metric in labels[1:])
                    and re.fullmatch(r"(?i)focused \d+ passed", clause)
                ):
                    topics.add(owner[1].casefold())
            # A recorded decision may describe the same component of a
            # terse check. Never transfer its actual outcome or quantity.
            if field in {"checks", "validation", "проверки"}:
                for label in ("decision", "decisions", "решения"):
                    decision = fields.get(label, (0, ""))[1].partition(";")[0]
                    if (
                        decision
                        and not _PENDING.search(decision)
                        and not lookup_keys(decision)
                    ):
                        shared = _terms(decision) & _terms(prefix) & wanted
                        if len(shared) >= 2 and shared & _terms(clause):
                            topics.update(
                                _terms(decision)
                                - {"passed", "failed", "focused", "full"}
                            )
            if "revision" in wanted:
                topics.update(_terms(_source(row).splitlines()[0]))
            if (
                missing_subjects(part, [{"content": context}])
                or set(revisions(part, query=True)) - set(revisions(context))
                or wanted - topics
            ):
                continue
            if set(references(re.sub(r"(?i)\btop-\d+\b", "", clause))) - keys:
                continue
            if not _answer(part, wanted, clause, field):
                continue
            matches.append((start, start + len(clause)))
    return matches[0] if len(matches) == 1 else None


def recover_report(request, rows: list[dict], result: dict) -> dict:
    """Only weak, fully cited assertions on the already authorized page."""
    query = request.query
    signals = result["signals"]
    page = rows[:7]
    incomplete = signals.get("parts") or {}
    partial = (
        result["status"] == "weak"
        and result["reason"] == "partial_query_coverage"
        and incomplete.get("status") in {"partial", "unsupported", "context_only"}
    )
    if (
        not page
        or not query
        or len(query) > 512
        or os.getenv("BHM_LLM_RERANK", "").strip() == "1"
        or not (
            partial
            or (result["status"] == "none" and result["reason"] == "low_query_coverage")
        )
        or signals.get("time_intent")
        or any(signals.get(k) for k in _FLAGS)
        or any(
            getattr(request, k, None)
            for k in (
                "offset",
                "projects",
                "as_of",
                "valid_from",
                "valid_to",
                "include_archived",
                "include_temporal_unknown",
            )
        )
        or not _project(page[0])
        or getattr(request, "project", None) not in (None, _project(page[0]))
        or any(
            _project(row) != _project(page[0])
            or _value(row, "llm_rerank_score") is not None
            or any(_flag(row, k) for k in (*_FLAGS, "reviewed_relevance"))
            for row in page
        )
    ):
        return result
    parts = split_parts(query) or [query]
    if partial and (len(parts) < 2 or len(parts) != incomplete.get("total")):
        return result
    suites = parallel_suites(parts)
    if len(parts) > 3 or (not suites and any(check_request(part) for part in parts)):
        return result
    now = datetime.now(timezone.utc)
    records = []
    for pos, row in enumerate(page, 1):
        if (
            record_time(row, now=now) in {"future", "expired", "conflict"}
            or any(
                layer.get("lifecycle") not in (None, "active", "validated")
                or layer.get("archived_at")
                or layer.get("provenance") == "synthetic"
                or str(layer.get("status") or "").strip().casefold()
                in (
                    "pending",
                    "open",
                    "running",
                    "planned",
                    "unverified",
                    "cancelled",
                    "canceled",
                    "invalid",
                    "unknown",
                    "draft",
                    "proposed",
                )
                or layer.get("project", _project(row)) != _project(row)
                for layer in (row, row.get("metadata") or {})
            )
            or not row.get("id")
        ):
            continue
        fields = _fields(row)
        if fields or (not _FIELD.search(_source(row)) and len(_source(row)) <= 1600):
            records.append((pos, row, fields))
    proof = []
    for index, part in enumerate(parts, 1):
        keys = set(lookup_keys(part, query=True))
        terms = _terms(_MONTH_DAY.sub("", part.casefold())) - _terms(" ".join(keys))
        matches = []
        for pos, row, fields in records:
            if suites:
                passage = _passage(row)
                if not _source(row).startswith(passage):
                    continue
                span = suite_reading(suites[index - 1], passage, fields)
            else:
                span = _match(part, row, fields, keys, terms)
            if span:
                matches.append((pos, span))
        # A session record and a checkpoint may repeat the exact same check.
        # Different readings are ambiguous, even if one of them ranks higher.
        if len({_source(page[pos - 1])[slice(*span)] for pos, span in matches}) != 1:
            return result
        pos, (start, end) = matches[0]
        proof.append(dict(part=index, position=pos, start=start, end=end))
    positions = [item["position"] for item in proof]
    if len({_value(rows[p - 1], "id") for p in positions}) != len(proof):
        return result
    signals = dict(signals)
    if len(parts) > 1:
        signals["parts"] = dict(
            total=len(parts), covered=len(parts), status="complete", positions=positions
        )
        signals["part_evidence"] = proof
        # The caller computes the visible prefix from these verified positions.
        signals.pop("evidence_window", None)
    else:
        signals["local_evidence"] = proof
        size = min(len(page), 3 if positions[0] <= 3 else 5 if positions[0] <= 5 else 7)
        signals["evidence_window"] = dict(size=size, missing_parts=[], complete=True)
    return dict(
        result, status="weak", reason="verified_report_assertion", signals=signals
    )
