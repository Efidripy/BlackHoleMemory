"""Verify one local assertion per question in ungraded, structured work reports."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from .retrieval_corroboration import missing_subjects
from .retrieval_language import _concepts, _words
from .retrieval_parts import _passage, _project, _source, split_parts
from .retrieval_readings import check_request
from .retrieval_record_time import record_time
from .retrieval_references import lookup_keys, references, revisions
from .retrieval_supporting import _APPENDIX, _FLAGS, _flag, _value
from .retrieval_time import _MONTH_DAY, _MONTH_NUMBERS

_FIELD = re.compile(
    r"(?im)^(title|done|checks|validation|decisions?|"
    r"заголовок|сделано|проверки|решения):[ \t]*([^\r\n]+)"
)
_HEADER = re.compile(
    r"(?i)^(?:[\w.-]+ )?(?:hybrid session record|(?:workflow )?checkpoint):$"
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
    if _PENDING.search(text):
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
        return any(
            re.search(rf"(?i)\b{re.escape(key)}=\d+/\d+\b", text) for key in common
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


def _completed_change(part: str, fields: dict) -> bool:
    """Only an observed result from a completed, identified change may follow it."""
    split = re.split(r"(?i)\b(?:после|after)\b", part)
    if len(split) == 1:
        return True
    if len(split) != 2:
        return False
    condition = _terms(split[1])
    done = fields.get("done", fields.get("сделано"))[1]
    return bool(
        condition & {"update", "limit"}
        and len(condition) >= 3
        and condition <= _terms(done)
        and set(lookup_keys(part, query=True)) & set(lookup_keys(done))
        and re.search(r"(?i)\b(?:updated|bounded|обновлен[аоы]?|ограничен[аоы]?)\b", done)
        and not _PENDING.search(done)
        and not re.search(
            r"(?i)\b(?:before|previously|prior|baseline|old|original|до|ранее|прежн\w*)\b",
            done,
        )
    )


def _match(part: str, row: dict, fields: dict):
    if re.search(
        r"(?i)\b(?:before|до|перед|если|if|unless|without|не|not|except|кроме)\b",
        part,
    ) or not _completed_change(part, fields):
        return None
    prefix = "\n".join(
        text
        for kind, (_, text) in fields.items()
        if kind in {"title", "заголовок", "done", "сделано"}
    )
    keys = set(lookup_keys(part, query=True))
    names = {w.casefold() for w in _REFERENCE.findall(part)}
    if not keys and not names:
        return None
    owners = set(references(prefix))
    if len(owners) > 1 and not owners <= keys:
        return None
    if not keys.intersection(lookup_keys(prefix)) and not any(
        name in prefix.casefold() for name in names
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
        for match in re.finditer(r"[^;]+", line):
            clause = match[0].strip()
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
            start = offset + match.start() + len(match[0]) - len(match[0].lstrip())
            matches.append((start, start + len(clause)))
    return matches[0] if len(matches) == 1 else None


def recover_report(request, rows: list[dict], result: dict) -> dict:
    """Only weak, fully cited assertions on the already authorized page."""
    query = request.query
    signals = result["signals"]
    page = rows[:7]
    if (
        not page
        or not query
        or len(query) > 512
        or os.getenv("BHM_LLM_RERANK", "").strip() == "1"
        or result["status"] != "none"
        or result["reason"] != "low_query_coverage"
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
    if len(parts) > 3 or any(check_request(part) for part in parts):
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
                or layer.get("status") in ("pending", "open", "running")
                or layer.get("project", _project(row)) != _project(row)
                for layer in (row, row.get("metadata") or {})
            )
            or not row.get("id")
        ):
            continue
        fields = _fields(row)
        if fields:
            records.append((pos, row, fields))
    proof = []
    for index, part in enumerate(parts, 1):
        matches = [
            (pos, span)
            for pos, row, fields in records
            if (span := _match(part, row, fields))
        ]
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
    else:
        signals["local_evidence"] = proof
        size = min(len(page), 3 if positions[0] <= 3 else 5 if positions[0] <= 5 else 7)
        signals["evidence_window"] = dict(size=size, missing_parts=[], complete=True)
    return dict(
        result, status="weak", reason="verified_report_assertion", signals=signals
    )
