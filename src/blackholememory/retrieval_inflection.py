"""Conservative case agreement for Russian display names in prose."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .retrieval_language import _GENERIC, has_answer_focus
from .retrieval_parts import _passage, _project, _sentences, split_parts
from .retrieval_recall import clause_overlap, clause_terms
from .retrieval_record_time import record_time
from .retrieval_supporting import _valid_grade

_NAME = re.compile(
    r'(?:«([А-ЯЁ][а-яё]{3,31})»|“([А-ЯЁ][а-яё]{3,31})”|"([А-ЯЁ][а-яё]{3,31})")'
)
_TWO_WORDS = r"([А-ЯЁ][а-яё]{2,31} [а-яё]{3,31})"
_PAIR = re.compile(rf'«{_TWO_WORDS}»|“{_TWO_WORDS}”|"{_TWO_WORDS}"')
_CAPITAL = re.compile(r"(?<![\w.-])[А-ЯЁ][а-яё]{3,31}(?![\w-]|\.\w)")
_EXACT = re.compile(
    r"(?i)\b(?:дословн\w*|буквальн\w*|идентификатор\w*|"
    r"точн\w+ (?:написани\w*|названи\w*|строк\w*|совпадени\w*)|"
    r"имя файла|название поля|строк[ау] кода|literal|verbatim|identifier|"
    r"exact (?:match|spelling|string|name))\b"
)
_GOVERNOR = re.compile(
    r"(?i)\b(?:у|из|от|для|до|после|без|в|во|к|на|по|при|о|об|с|со|над|под|между|"
    r"внутри|около|вместо|через|перед)\s*$"
)


def _forms(name: str) -> set[str]:
    """Inflect a source name in the nominative, without arbitrary stemming."""
    for ending, variants in (
        ("ская", "ской скую"),
        ("ский", "ского ском скому ским"),
        ("ый", "ого ом ому ым"),
        ("ой", "ого ом ому ым"),
        ("ая", "ой ую"),
        ("ое", "ого ом ому ым"),
        ("ия", "ии ию ией"),
        ("ья", "ьи ью ьей"),
        ("ь", "я ю е ем и ью"),
        ("й", "я ю е ем"),
        ("а", "ы и е у ой"),
        ("я", "и е ю ей"),
        ("о", "а е у ом"),
        ("е", "я ю ем"),
        ("ы", "ов ам ами ах"),
        ("и", "ей ям ями ях ам ами ах"),
    ):
        if name.endswith(ending):
            root = name.removesuffix(ending)
            return (
                {root + suffix for suffix in variants.split()}
                if len(root) >= 3
                else set()
            )
    if name[-1] in "бвгджзклмнпрстфхцчшщ":
        return {name + suffix for suffix in ("а", "у", "е", "ом", "ем")}
    return set()


_CASE_GROUPS = tuple(
    group.split()
    for group in (
        "ый ого ому ым ом",
        "ой ого ому ым ом",
        "ий его ему им ем",
        "ий ого ому им ом",
        "ая ой ую ою",
        "яя ей юю ею",
        "ое ого ому ым ом",
        "ее его ему им ем",
        "ые ых ым ыми",
        "ие их им ими",
        "ия ии ию ией",
        "ие ия ию ием ии",
        "ья ьи ью ьей",
        "ье ья ью ьем",
        "а ы е у ой ою",
        "а и е у ой ою",
        "я и е ю ей ею",
        "о а у ом е",
        "е я ю ем и",
        "ь я ю ем е",
        "ь и ью",
        "й я ю ем е",
        "ы ов ам ами ах",
        "а ов ам ами ах",
        "и ей ям ями ях",
        "и ов ам ами ах",
    )
)


def _case_pair(left: str, right: str) -> bool:
    if left == right:
        return True
    if not all(re.fullmatch(r"[а-яё]{3,48}", word) for word in (left, right)):
        return False
    if left in _forms(right) or right in _forms(left):
        return True
    # Both occurrences can be oblique. Require a shared spelling up to
    # two endings from one declension, never just a common prefix.
    for endings in _CASE_GROUPS:
        for ending in endings:
            if left.endswith(ending):
                root = left.removesuffix(ending)
                if (
                    len(root) >= 3
                    and right.startswith(root)
                    and right[len(root) :] in endings
                ):
                    return True
    return False


_CARDINAL = re.compile(
    r"(?:пят|шест|сем|восем|девят|десят|двадцат|тридцат|"
    r"(?:один|две|три|четыр|пят|шест|сем|восем|девят)надцат)ь"
)


def _inflected_pair(base: list[str], oblique: list[str]) -> bool:
    """Require independent agreement before allowing a change inside a stem."""
    modifier, noun = base
    other, word = oblique
    if _CARDINAL.fullmatch(modifier):
        # A cardinal takes the genitive plural in the nominative. Only
        # restore a zero ending alongside the same inflected numeral.
        stem = modifier[:-1] if modifier != "восемь" else "восьм"
        if not re.fullmatch(r"[а-яё]{2,}[бвгджзклмнпрстфхцчшщ]", noun):
            return False
        return (
            other == stem + "и" and word in {noun + s for s in ("ах", "ях", "ам", "ям")}
        ) or (other == stem + "ью" and word in {noun + "ами", noun + "ями"})
    # A fleeting vowel in -ец/-ок is ambiguous on its own. The adjective
    # must independently change to the same case as the masculine noun.
    if not (
        re.fullmatch(r"[а-яё]{3,}(?:ый|ий|ой)", modifier)
        and re.fullmatch(r"[а-яё]{2,}[бвгджзклмнпрстфхцчшщ](?:ец|ок)", noun)
    ):
        return False
    if modifier[-3] in "гкх":
        endings = ("ого", "ому", "им", "ом")
    elif modifier.endswith("ий"):
        endings = ("его", "ему", "им", "ем")
    else:
        endings = ("ого", "ому", "ым", "ом")
    stem = noun[:-2] + noun[-1]
    return any(
        other == modifier[:-2] + ending and word == stem + suffix
        for ending, suffix in zip(endings, ("а", "у", "ом", "е"))
    )


def same_display_phrase(query: str, requested: str, candidate: str) -> bool:
    """Case agreement is available only for natural-language quoted names."""
    if _EXACT.search(query) or "`" in query:
        return False
    left, right = requested.casefold().split(), candidate.casefold().split()
    if len(left) != len(right):
        return False
    if all(_case_pair(a, b) for a, b in zip(left, right)):
        return True
    return len(left) == 2 and (
        _inflected_pair(left, right) or _inflected_pair(right, left)
    )


def _title_support(part: str, body: str) -> bool:
    """A title identifies a subject. A separate fact must supply the topic."""
    wanted = clause_terms(_NAME.sub(" ", part)) - _GENERIC
    if not wanted:
        return False
    for start, end in _sentences(body):
        fact = body[start:end]
        if not has_answer_focus(part, fact):
            continue
        terms = clause_terms(fact)
        shared = clause_overlap(wanted, terms)
        if any(len(word) >= 4 and word.isalpha() for word in shared) and (
            terms - wanted or re.search(r"\d", fact)
        ):
            return True
    return False


def _active_source(row: dict, now: datetime) -> bool:
    return (
        _valid_grade(row)
        and all(
            layer.get("lifecycle") in (None, "active") and not layer.get("archived_at")
            for layer in (row, row.get("metadata") or {})
        )
        and record_time(row, now=now) not in ("future", "expired", "conflict")
    )


def inflected_pair_query(query: str, rows: list[dict]) -> str:
    """Retry lexical coverage using one observed form in the leading assertion."""
    if not rows or len(query) > 512 or not (asked := _PAIR.search(query)):
        return query
    if _EXACT.search(query) or re.search(r'["«»“”`]', _PAIR.sub("", query, count=1)):
        return query
    lead = rows[0]
    project = _project(lead)
    if (
        not project
        or (lead.get("metadata") or {}).get("project", project) != project
        or not _active_source(lead, datetime.now(timezone.utc))
    ):
        return query
    body = _passage(lead)[:6000]
    source = _PAIR.search(body)
    if not source or re.search(r'["«»“”`]', _PAIR.sub("", body, count=1)):
        return query
    left = asked[asked.lastindex].casefold().split()
    right = source[source.lastindex].casefold().split()
    if not (_inflected_pair(left, right) or _inflected_pair(right, left)):
        return query
    # Neither the label itself nor a different clause can supply the topic.
    parts = split_parts(query) or [query]
    topic = next(
        (part.replace(asked[0], " ") for part in parts if asked[0] in part), ""
    )
    sentences = list(_sentences(body))
    for index, (start, end) in enumerate(sentences):
        if not (start <= source.start() and source.end() <= end):
            continue
        if index + 1 < len(sentences) and "\n" not in body[end : sentences[index + 1][0]]:
            end = sentences[index + 1][1]
        if _title_support(topic, _PAIR.sub(" ", body[start:end])):
            start, end = asked.span(asked.lastindex)
            return query[:start] + source[source.lastindex] + query[end:]
    return query


def display_name_query(query: str, rows: list[dict]) -> str:
    """Resolve unambiguous quoted names for matching only, never for output."""
    if (
        not rows
        or len(query) > 512
        or not _NAME.search(query)
        or _EXACT.search(query)
        or "`" in query
    ):
        return query
    requested = {m[m.lastindex] for m in _NAME.finditer(query)}
    if len(requested) > 6:
        return query
    now = datetime.now(timezone.utc)
    alternatives = {name: set() for name in requested}
    prose_forms = {name: set() for name in requested}
    title_forms = {name: set() for name in requested}
    parts = split_parts(query) or [query]
    for row in rows[:80]:
        if _project(row) != _project(rows[0]) or not _active_source(row, now):
            continue
        meta = row.get("metadata") or {}
        body = _passage(row)[:6000]
        title = str(row.get("title") or meta.get("raw_title") or "")[:400]
        # A common noun in free text alone cannot identify a named object.
        names = {m[m.lastindex] for m in _NAME.finditer(body)}
        # A quoted subject can have the nominative in the question and
        # a governed case in the statement, or the other way round.
        for occurrence in _NAME.finditer(body):
            candidate = occurrence[occurrence.lastindex]
            for name in requested:
                if candidate not in _forms(name):
                    continue
                if _GOVERNOR.search(body[:occurrence.start()]) or (
                    re.search(r"(?i)\b[а-яё]{3,}(?:и|ы|а|я)\s+$", body[:occurrence.start()])
                    and candidate.endswith(("а", "я", "ы", "и"))
                ):
                    prose_forms[name].add(candidate)
                    alternatives[name].add(candidate)
        labels = set(_CAPITAL.findall(title))
        names.update(labels & set(_CAPITAL.findall(body)))
        if body and "\n" not in title and "?" not in title:
            for label in labels:
                for name in requested & _forms(label):
                    if any(
                        any(m[m.lastindex] == name for m in _NAME.finditer(part))
                        and _title_support(part, body)
                        for part in parts
                    ):
                        title_forms[name].add(label)
                        alternatives[name].add(label)
        for candidate in names:
            for name in requested:
                if candidate == name or name in _forms(candidate):
                    alternatives[name].add(candidate)
    resolved = {}
    for match in _NAME.finditer(query):
        name = match[match.lastindex]
        forms = alternatives[name]
        if len(forms) > 1 and name not in forms:
            # A nominative and its observed cases can coexist in one page.
            # Require a single common source form, never invent a lemma.
            forms = {
                base for base in forms
                if (forms | {name}) - {base} <= _forms(base)
            }
        if len(forms) != 1 or not (
            _GOVERNOR.search(query[: match.start()])
            or (
                title_forms[name] and re.search(r"(?i)\b[а-яё]{4,}\s+$", query[: match.start()])
            )
            or (
                prose_forms[name]
                and re.search(r"(?i)\b[а-яё]{3,}[аеу]\s+$", query[:match.start()])
            )
        ):
            resolved[name] = name
        else:
            resolved.setdefault(name, next(iter(forms)))
    if len(set(resolved.values())) != len(requested):
        return query
    return _NAME.sub(lambda m: m[0][0] + resolved[m[m.lastindex]] + m[0][-1], query)
