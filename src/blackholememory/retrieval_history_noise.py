"""Conservative, bounded demotion of operational noise in retrieval results."""

from __future__ import annotations

import re

# Never let a distant result leap over the original relevance ordering.
_WINDOW = 6
_OPERATIONAL_QUERY = re.compile(
    r"(?iu)(?<!\w)(?:logs?|logging|telemetry|heartbeats?|status(?:es)?|"
    r"metrics?|monitoring|traces?|runtime|operations?|healthchecks?|"
    r"логи?|логов|логах|журнал\w*|телеметри\w*|метрик\w*|"
    r"статус\w*|мониторинг\w*|трассиров\w*|операцион\w*|"
    r"работоспособност\w*)(?!\w)"
)
_KNOWLEDGE = re.compile(
    r"(?iu)(?<!\w)(?:decision|decided|architecture|rationale|requirement|"
    r"lesson|resolved|because|agreed|выбран\w*|решени\w*|решил\w*|"
    r"архитектур\w*|требовани\w*|договорил\w*|причин\w*|"
    r"поскольку|исправлен\w*)(?!\w)"
)
# Match complete short operational messages, not any occurrence within an account.
_NOISE_LINE = re.compile(
    r"(?iu)^\s*(?:(?:\[[^\]\n]{1,40}\]|\d{4}-\d\d-\d\d[\d:t .+z-]*)\s*)*"
    r"(?:heartbeat|healthcheck|telemetry|metric|status|ping|poll|"
    r"статус|телеметрия|метрика|проверка здоровья)"
    r"(?:\s*[:= -]\s*(?:ok|healthy|alive|running|success|pass|"
    r"idle|active|completed|успешно|работает|готово|\d+(?:\.\d+)?%?))?\s*[.!]?\s*$"
)


def _field(record: dict, key: str) -> str:
    metadata = record.get("metadata")
    nested = metadata.get("metadata") if isinstance(metadata, dict) else None
    for source in (record, metadata, nested):
        if isinstance(source, dict):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _text(record: dict) -> str:
    return "\n".join(
        filter(
            None,
            (
                _field(record, "title"),
                _field(record, "content") or _field(record, "memory"),
            ),
        )
    )


def _noise(record: dict) -> bool:
    text = _text(record)
    if _KNOWLEDGE.search(text):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and all(_NOISE_LINE.fullmatch(line) for line in lines):
        return True
    kind = _field(record, "artifact_kind").casefold().replace("_", "-")
    # Empty session records are noise only when the content and title are absent.
    return kind == "session-record" and not lines


def _knowledge(record: dict) -> bool:
    text = _text(record)
    if not text or _noise(record):
        return False
    if _KNOWLEDGE.search(text):
        return True
    role = _field(record, "event_role").casefold()
    kind = _field(record, "memory_type").casefold()
    semantic_type = _field(record, "semantic_type").casefold()
    return bool(
        len(text) >= 40
        and (
            role in {"fact", "decision"}
            or kind in {"fact", "decision", "knowledge", "lesson"}
            or semantic_type in {"fact", "decision-log", "knowledge", "architecture"}
        )
    )


def knowledge_first(query: str, records: list[dict]) -> list[dict]:
    """Demote only recognizable noise within the first six results, stably.

    This is a ranking hint, not a filter: records and their contents are untouched.
    Operational queries retain their exact input order.
    """
    result = list(records)
    if _OPERATIONAL_QUERY.search(query):
        return result
    prefix = result[:_WINDOW]
    if not any(_knowledge(record) for record in prefix):
        return result
    return (
        [record for record in prefix if not _noise(record)]
        + [record for record in prefix if _noise(record)]
        + result[_WINDOW:]
    )
