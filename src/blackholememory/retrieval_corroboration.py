"""Conservative corroboration for weak answers without changing model scores."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .retrieval_evidence import strip_questions
from .retrieval_references import references, release_labels
from .retrieval_language import (
    compare_language,
    is_language_term,
    missing_setup_context,
)

_NAME = re.compile(r"(?<![\w.-])(?:[A-Z]{3,}|[A-Z][a-z][A-Za-z]{2,})(?![\w.-])")
_PHRASE = re.compile(
    r'["«“`]([А-ЯЁA-Z][\w-]{1,48}(?:[ \t]+[\w-]{1,48}){1,5})["»”`]'
)
_CALLED_PHRASE = re.compile(
    r"\b(?:called|named|titled)[ \t]+([A-Z][a-z]{1,48}(?:[ \t]+[A-Z][a-z]{1,48}){1,5})\b"
)
_SHORT_NAME = re.compile(r'["«“`]([А-ЯЁ][а-яё])["»”`]')
_WEEKDAY = re.compile(r"(?i)\bon (?:an? )?((?:mon|tues|wednes|thurs|fri|satur|sun)days?)\b")
_QUESTION = re.compile(
    r"^\s*(?:how|what|when|where|why|which|who|whose|whom|did|does|do|is|was|were|has|can)\b",
    re.I,
)
_GENERIC = {"api", "mcp", "bhm", "http", "https", "json", "sql", "cli", "sdk", "url"}
# Keep separators disjoint from the segment alphabet.  The previous ``\w``
# segments overlapped with the underscore separator and allowed pathological
# backtracking on repeated ``0_`` input.  ``[^\W_]`` retains Unicode word
# characters while excluding the underscore separator.
_COMPOUND = re.compile(r"\b[A-Za-z][^\W_]{1,48}(?:[-_][^\W_]{1,48})+\b")
_UUID = re.compile(
    r"(?<![\w-])[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}(?![\w-])", re.I
)
# Only an inflected common noun may be detached from a product name.
_RU_DESCRIPTOR = re.compile(
    r"([A-Z][A-Za-z]{1,48}\d{0,8})-"
    r"(?:(?:лаунчер|сервер|сервис|метод|статус|клиент|плагин|компонент|агент|"
    r"скрипт|запрос|ответ|код|валидатор|отч[её]т|файл|адаптер|интерфейс|контракт|формат|"
    r"экспорт|импорт|проект|репозиторий|тест|документ|объект|артефакт|плейбук)"
    r"(?:а|у|ом|е|ы|ов|ам|ами|ах)?|модул(?:ь|я|ю|ем|е|и|ей|ям|ями|ях))"
)
_RELEASE_LABEL = re.compile(
    r"(?<![\w.-])v?\d{1,8}\.\d{1,8}\.\d{1,8}-"
    r"([A-Za-z]{2,48}(?:-[A-Za-z]{2,48}){1,4})(?![\w+-]|\.\w)"
)
_PRODUCT = re.compile(r"(?<![\w.-])(?:[A-Z][a-z]{2,}){2,5}(?![\w.-])")
_QUOTED_NAME = re.compile(r'["«“`]([A-Za-zА-Яа-яЁё][\w-]{2,64})["»”`]')
_DOTTED = re.compile(r"(?<![\w.-])[A-Za-z][\w-]*\d(?:\.\d+)+(?![\w-]|\.\w)")
_IDENTIFIER = re.compile(
    r"(?<![\w-])(?:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*[-_]\d[\w-]*|[A-Z][a-z]+(?:[A-Z][a-z]+)+)(?![\w-])"
)
_CODE_NAME = re.compile(
    r"(?<![\w-])(?:[a-z][a-z0-9]{2,}(?:_[a-z0-9]{2,}){2,}"
    r"|[A-Za-z][A-Za-z0-9]{1,48}(?:_[A-Za-z0-9]{1,48}){0,3}_[A-Za-z]{1,12}\d[A-Za-z0-9]{0,24}"
    r"|[A-Za-z]{3,}\d+[A-Za-z][A-Za-z0-9]{1,32}"
    r"|[a-z]{2,}(?:[A-Z][a-z]+){2,})(?![\w-])"
)
_REFERENCE_RANGE = re.compile(
    r"(?<![\w.+/-])(?P<stem>[A-Za-z]{2,12}-|[A-Za-z]{1,8}[0-9]{1,6}\.)"
    r"(?P<first>[0-9]{1,8})"
    r"(?:(?:[-–—]|\.\.)(?P=stem)|(?P<short>\.\.))"
    r"(?P<last>[0-9]{1,8})(?![\w+/-]|\.[\w.])"
)
_SESSION_TASK = re.compile(
    r"(?im)^(?:[\w.-]{1,80}[ \t]+)?hybrid session record:[ \t]*\r?\n"
    r"title:[ \t]+([a-z]{1,6}\d{1,6}-[a-z]{2,12}-\d{1,8})"
    r"(?:-[a-z]{3,32}){2,10}[ \t]*\r?\ndone:[ \t]+\S"
)
_PYTHON_SYMBOL = re.compile(
    r"(?<![\w.-])(?:py_compile|compileall|importlib\.util|pathlib\.Path|"
    r"sys\.(?:executable|version_info|modules)|os\.(?:devnull|environ|path\.join))"
    r"(?![\w-]|\.\w)"
)


def _source_references(text: str):
    yield from references(_separate_endpoints(text))
    # Only a generated session title can append a descriptive slug to
    # a phase-qualified task ID. A release tag in prose stays indivisible.
    if match := _SESSION_TASK.search(text[:1024]):
        yield match[1].casefold()


def _python_evidence(query: str, memories: list[dict]) -> bool:
    """Require independent standard-library names together in factual text."""
    from .retrieval_parts import _sentences

    symbols = set(_PYTHON_SYMBOL.findall(query))
    if len({word.partition(".")[0] for word in symbols}) < 2:
        return False
    for hit in memories:
        body = strip_questions(
            str(hit.get("content") or hit.get("memory") or "")[:16384]
        )
        body = re.split(r"(?im)^[ \t]*(?:синонимы|synonyms):", body, maxsplit=1)[0]
        for start, end in _sentences(body):
            if symbols.issubset(_PYTHON_SYMBOL.findall(body[start:end])):
                return True
    return False


def _separate_endpoints(text: str) -> str:
    """Expose only written endpoints to the existing whole-reference parser."""
    if not any(mark in text for mark in ("..", "-", "–", "—")):
        return text

    def separate(match: re.Match[str]) -> str:
        stem, first, last = match["stem"], match["first"], match["last"]
        # A bare number inherits only an unambiguous work-item prefix.
        # Never complete abbreviated digits or infer a dotted version.
        if match["short"] and (not stem.endswith("-") or len(first) != len(last)):
            return match[0]
        return f"{stem}{first} {stem}{last}"

    return _REFERENCE_RANGE.sub(separate, text)


def _text(item: Mapping[str, Any]) -> str:
    metadata = item.get("metadata") or {}
    title = item.get("title") or metadata.get("raw_title") or ""
    body = str(item.get("content") or item.get("memory") or "")
    return f"{str(title)[:400]}\n{strip_questions(body[:16384])}"


def _product_aliases(query: str) -> dict[str, str]:
    """Only explicit case boundaries justify a separator, never whitespace."""
    aliases = {}
    for product in _PRODUCT.findall(query):
        parts = re.findall(r"[A-Z][a-z]+", product)
        for sep in ("-", "_"):
            aliases[sep.join(parts).casefold()] = product.casefold()
    return aliases


def missing_identifiers(query: str, memories: list[dict]) -> bool:
    """Check all literal names, including two-part PascalCase product names."""
    if len(query) > 512:
        return False
    for phrase in (*_PHRASE.findall(query), *_CALLED_PHRASE.findall(query), *_SHORT_NAME.findall(query)):
        # A quoted name must occur together. Never join separate titles,
        # neighbouring records or a generated search appendix to supply it.
        from .retrieval_supporting import _APPENDIX

        pattern = r"(?<![\w-])" + r"[ \t]+".join(map(re.escape, phrase.split())) + r"(?![\w-])"
        bodies = [_APPENDIX.split(_text(hit), maxsplit=1)[0] for hit in memories]
        if any(re.search(pattern, body, re.I) for body in bodies):
            continue
        from .retrieval_inflection import same_display_phrase

        if not any(
            same_display_phrase(query, phrase, match[1])
            for body in bodies
            for match in _PHRASE.finditer(body)
            if match[0][0] + match[0][-1] in ('""', "«»", "“”")
        ):
            return True
    # A UUID beginning with a digit can otherwise be parsed as a shorter
    # hyphenated product name starting at its second group.
    uuids = {token.lower() for token in _UUID.findall(query)}
    if uuids:
        if not uuids.issubset(
            token.lower() for hit in memories for token in _UUID.findall(_text(hit))
        ):
            return True
        query = _UUID.sub(" ", query)
    quoted = {value.casefold() for value in _QUOTED_NAME.findall(query)}
    for match in _REFERENCE_RANGE.finditer(query):
        if (
            match.start()
            and query[match.start() - 1] in '"«“\x60'
            and query[match.end() : match.end() + 1] in ('"', "»", "”", "\x60")
        ):
            literal = match[0].casefold()
            if not any(
                item[0].casefold() == literal
                for hit in memories
                for item in _REFERENCE_RANGE.finditer(_text(hit))
            ):
                return True
    query = _separate_endpoints(query)
    requested = set(references(query))
    if requested and not requested.issubset(
        name for hit in memories for name in _source_references(_text(hit))
    ):
        return True
    # Already validated references must not be reinterpreted as a
    # shorter dotted name or the numeric prefix of a compound.
    dotted = {name.casefold() for name in _DOTTED.findall(query)} - requested
    if dotted and not dotted.issubset(
        name.casefold() for hit in memories for name in _DOTTED.findall(_text(hit))
    ):
        return True
    identifiers = {name.casefold() for name in _IDENTIFIER.findall(query)} - {
        "blackholememory"
    }
    identifiers.update(name.casefold() for name in _CODE_NAME.findall(query))
    # Product-like hyphenated names must occur as a whole. A match for
    # either component alone can otherwise be mistaken for a known subject.
    for name in _COMPOUND.findall(query):
        if "-" not in name or not (name[0].isupper() or any(c.isdigit() for c in name)):
            continue
        # A Russian noun inflects independently of a Latin name (e.g. Redis-сервер).
        # Explicitly quoted names above still require the complete literal.
        descriptor = _RU_DESCRIPTOR.fullmatch(name)
        if not descriptor or descriptor[1].casefold() not in _GENERIC:
            identifiers.add((descriptor[1] if descriptor else name).casefold())
    # A named policy or product with a numeric suffix is one identifier.
    # Common topic words nearby cannot supply its missing name.
    identifiers.update(
        value.casefold()
        for value in re.findall(
            r"(?<![\w.-])[A-Z][A-Za-z]{3,}\d{1,8}(?![\w-]|\.\w)", query
        )
    )
    identifiers -= requested | {name.split(".")[0] for name in requested}
    if identifiers or quoted:
        literals, present = set(), set()
        aliases = _product_aliases(query)
        for hit in memories:
            text = _text(hit)
            if "-" in text:
                present.update(release_labels(text))
                present.update(
                    label.casefold() for label in _RELEASE_LABEL.findall(text)
                )
            for word in re.findall(r"[\w-]+", text):
                # Command options can include a leading dash in the source.
                literal = word.lstrip("-")
                key = literal.casefold()
                literals.add(key)
                if key in aliases:
                    present.add(aliases[key])
                if descriptor := _RU_DESCRIPTOR.fullmatch(literal):
                    present.add(descriptor[1].casefold())
        if quoted - literals or identifiers - literals - present:
            return True
    return False


_PAIRED_NAME = re.compile(
    r"(?<![\w.-])(?=([A-ZА-ЯЁ][a-zа-яё]{2,31})[ \t]+([A-ZА-ЯЁ][a-zа-яё]{2,31})(?![\w-]))"
)


def _different_compound_name(query: str, memories: list[dict]) -> bool:
    """Do not combine a given name and a similar surname from separate records."""
    if "?" not in query:
        return False
    pairs = [
        (m[1].casefold(), m[2].casefold())
        for m in _PAIRED_NAME.finditer(query)
        if re.search(r"[a-zа-яё][ \t]+$", query[: m.start()])
    ]
    if not pairs:
        return False
    from .retrieval_inflection import _case_pair
    from .retrieval_supporting import _APPENDIX

    # A title and the following body are separate assertions. Require the two
    # components together when an actual near-neighbour is present.
    bodies = [_APPENDIX.split(_text(hit), maxsplit=1)[0] for hit in memories[:5]]
    candidates = {
        (a.casefold(), b.casefold())
        for body in bodies
        for a, b in _PAIRED_NAME.findall(body)
    }
    for first, last in pairs:
        if not any(
            a == first and b.startswith(last[:2]) and not _case_pair(last, b)
            for a, b in candidates
        ):
            continue
        exact = re.compile(rf"(?<![\w-]){re.escape(first)}[ \t]+{re.escape(last)}(?![\w-])", re.I)
        if not any(exact.search(body) for body in bodies) and not any(
            _case_pair(first, a) and _case_pair(last, b) for a, b in candidates
        ):
            return True
    return False


def _unresolved_prose_name(query: str, memories: list[dict]) -> bool:
    """A similar spelling alone cannot establish identity in a Russian question."""
    if "?" not in query or not re.search(r"[А-ЯЁ][а-яё]{4}", query):
        return False
    from .retrieval_inflection import _case_pair
    from .retrieval_supporting import _APPENDIX

    # Only unquoted, sentence-internal names after a lowercase prose word.
    # Initial capitals, abbreviations, filenames and quoted identifiers have
    # their own rules. A shared prefix is evidence of ambiguity, never a match.
    requested = {
        m[1].casefold()
        for m in re.finditer(
            r"\b[а-яё]+[ \t]+([А-ЯЁ][а-яё]{4,31})(?![\w-]|\.\w)", query
        )
    }
    if not requested:
        return False
    # A plural place name can have a zero ending in the genitive. Require
    # both the governing preposition and the complete stem in a proper noun.
    genitives = {
        m[1].casefold()
        for m in re.finditer(
            r"\b(?:из|от|до|вблизи|около)[ \t]+([А-ЯЁ][а-яё]{3,30}[бвгджзклмнпрстфхцчшщ])\b",
            query,
        )
    }
    bodies = [_APPENDIX.split(_text(hit), maxsplit=1)[0] for hit in memories[:5]]
    words = {
        word.casefold()
        for body in bodies
        for word in re.findall(r"(?<![\w-])[А-ЯЁа-яё]{3,48}(?![\w-])", body)
    }
    capitals = {
        word.casefold()
        for body in bodies
        for word in re.findall(r"(?<![\w-])[А-ЯЁ][а-яё]{3,31}(?![\w-])", body)
    }
    return any(
        name not in words
        and any(word.startswith(name[:3]) for word in capitals)
        and not (
            name in genitives
            and any(name + ending in capitals for ending in ("ами", "ями", "ах", "ях"))
        )
        and not any(_case_pair(name, word) for word in words if word.startswith(name[:3]))
        for name in requested
    )


def missing_subjects(query: str, memories: list[dict]) -> bool:
    """A model grade cannot supply missing subjects or resource setup instructions."""
    if len(query) > 512:
        return False
    if (
        missing_identifiers(query, memories[:5])
        or _unresolved_prose_name(query, memories)
        or _different_compound_name(query, memories)
    ):
        return True
    # In English a capital at the start of a question is grammatical.
    # An interior proper name must still be accounted for in the sources.
    russian = bool(re.search("[а-яА-ЯёЁ]", query))
    if not russian and "?" not in query and not _QUESTION.search(query):
        # Keyword searches can deliberately ask for a broader semantic match.
        return False
    # A month with a calendar day is not a product. Keep bare names such
    # as "March" and impossible dates subject to the literal checks.
    from .retrieval_time import calendar_month_spans

    date_words = calendar_month_spans(query)
    names = {
        match[0].casefold()
        for match in _NAME.finditer(query)
        if match.span() not in date_words
        and not (
            match[0].istitle()
            and (
                (
                    _QUESTION.fullmatch(match[0])
                    and re.search(
                        r"(?:^|[.;?!,]|\b(?:and|or))\s*$", query[: match.start()], re.I
                    )
                )
                or (
                    match[0] in {"Will", "Would", "Could", "Should", "Have"}
                    and re.search(r"[.]\s+$", query[: match.start()])
                    and re.match(
                        r"\s+(?:a|an|the|one|it|I|you|we|they|he|she|this|that|my|our)\b[^.?!]*\?",
                        query[match.end() :],
                    )
                )
            )
        )
        and (
            russian
            or query[: match.start()].rstrip().rstrip('"«“').rstrip()[-1:]
            not in ("", "?", "!")
        )
        and not is_language_term(match[0])
    } - _GENERIC
    if not names:
        return False
    texts = [_text(hit).casefold() for hit in memories[:5]]
    if "blackholememory" in names and any(
        (hit.get("project") or (hit.get("metadata") or {}).get("project"))
        == "blackholememory"
        and re.search(r"\bbhm\b", text)
        for hit, text in zip(memories[:5], texts)
    ):
        # Expand only the established project alias, preserving the
        # independent setup-context checks below.
        texts = [
            re.sub(r"\bbhm\b", "blackholememory", text)
            if (hit.get("project") or (hit.get("metadata") or {}).get("project"))
            == "blackholememory"
            else text
            for hit, text in zip(memories[:5], texts)
        ]
    if aliases := _product_aliases(query):
        texts = [
            re.sub(r"[\w-]+", lambda m: aliases.get(m[0], m[0]), text) for text in texts
        ]
    # A result mentioning only one named system cannot establish a relationship
    # to another, absent one. Distinct records may supply the two names.
    present = {word for text in texts for word in re.findall(r"[a-z]+", text)}
    for day in _WEEKDAY.findall(query):
        singular = day.casefold().removesuffix("s")
        if singular in present or singular + "s" in present:
            present.add(day.casefold())
    missing = names - present
    if missing and not (
        missing == {"python"} and _python_evidence(query, memories[:5])
    ):
        return True
    return len(names) == 1 and missing_setup_context(
        query, next(iter(names)), texts[:3]
    )


def protect_joint_leader(hits: list[dict]) -> list[dict]:
    """Keep a clear first-place match in both channels ahead of type priors."""
    if len(hits) < 2:
        return hits
    leader = hits[0].get("score")
    if type(leader) not in (int, float):
        return hits
    for index, hit in enumerate(hits[1:10], start=1):
        meta = hit.get("metadata") or {}
        if meta.get("semantic_rank") != 1 or meta.get("lexical_rank") != 1:
            continue
        score = hit.get("score")
        if (
            type(score) in (int, float)
            and 0.6 <= score <= 1
            and score - leader >= 0.05
            and _eligible(meta)
        ):
            return [hit, *hits[:index], *hits[index + 1 :]]
    return hits


def _eligible(meta: Mapping[str, Any]) -> bool:
    return not any(
        meta.get(key)
        for key in ("no_direct_answer", "possible_conflict", "open_temporal_conflict")
    )


def _direct_tie(hits: list[dict]) -> list[dict]:
    """Resolve adjacent direct-answer grades using two independent first ranks."""
    first, second = (hit.get("metadata") or {} for hit in hits[:2])
    grades = (first.get("llm_rerank_score"), second.get("llm_rerank_score"))
    if (
        all(type(g) in (float, int) and 5 <= g <= 10 for g in grades)
        and 0 <= grades[0] - grades[1] <= 0.5
        and second.get("semantic_rank") == second.get("lexical_rank") == 1
        and (first.get("semantic_rank"), first.get("lexical_rank")) != (1, 1)
        and _eligible(second)
        and _eligible(first)
    ):
        return [hits[1], hits[0], *hits[2:]]
    return hits


def _passage_candidate(query: str, hits: list[dict]) -> int | None:
    """Reserve a context slot for a strongly matching paraphrase, never the lead."""
    for index, hit in enumerate(hits[:12]):
        meta = hit.get("metadata") or {}
        if meta.get("lexical_rank") != 1 or not _eligible(meta):
            continue
        rank = meta.get("semantic_rank")
        grade = meta.get("llm_rerank_score")
        if type(rank) is not int or rank > 8 or rank < 1:
            continue
        if grade is not None and (
            type(grade) not in (int, float) or not 4 < grade <= 10
        ):
            continue
        match = compare_language(query, _text(hit))
        if match.supported and match.matched >= 4 and match.expanded >= 2:
            return index
    return None


def preserve_consensus(hits: list[dict], query: str = "") -> list[dict]:
    """Retain a jointly supported result if the scorer displaced all of them."""
    if len(hits) < 2:
        return hits
    hits = _direct_tie(hits)
    if query and len(hits) > 3:
        candidate = _passage_candidate(query, hits)
        if candidate is not None and candidate >= 3:
            return [
                *hits[:2],
                hits[candidate],
                *hits[2:candidate],
                *hits[candidate + 1 :],
            ]
    candidates = []
    for index, hit in enumerate(hits[:10]):
        meta = hit.get("metadata") or {}
        grade = meta.get("llm_rerank_score")
        if type(grade) not in (int, float) or not 4 < grade <= 10:
            continue
        ranks = (meta.get("semantic_rank"), meta.get("lexical_rank"))
        if not all(type(rank) is int and 1 <= rank <= 8 for rank in ranks):
            continue
        if index < 2:
            return hits
        if _eligible(meta):
            candidates.append((max(ranks), sum(ranks), index))
        if index == 2:
            break
    if not candidates:
        return hits
    index = min(candidates)[2]
    # Only displace the runner-up if neither search independently supports it.
    runner_up = hits[1].get("metadata") or {}
    ranks = (runner_up.get("semantic_rank"), runner_up.get("lexical_rank"))
    slot = 1 if all(type(rank) is int and rank > 8 for rank in ranks) else 2
    if index == slot:
        return hits
    return [*hits[:slot], hits[index], *hits[slot:index], *hits[index + 1 :]]


def corroborated(
    query: str,
    item: dict,
    scores: list[float],
    *,
    semantic_rank: float | None,
    lexical_rank: float | None,
    grade: float | None,
    signals: dict,
) -> bool:
    """Rescue only the same top record. An LLM rejection and conflicting facts retain precedence."""
    meta = item.get("metadata") or {}
    if (
        not signals["identifiers_match"]
        or signals["open_temporal_conflict"]
        or signals["possible_conflict"]
        or meta.get("no_direct_answer")
        or meta.get("retrieval_route") in {"alias", "exact-identifier", "lesson"}
        or (grade is not None and not 5 <= grade <= 10)
        or semantic_rank != 1
        or lexical_rank not in (1, 2, 3, 4, 5)
        or not 0.45 <= scores[0] <= 1
    ):
        return False
    # Curated synonyms can locate a document, but only its own text can
    # overturn an abstention.
    passage = re.split(r"(?im)^[ \t]*(?:синонимы|synonyms):", _text(item), maxsplit=1)[
        0
    ]
    match = compare_language(query, passage)
    signals["language_match"] = {
        "matched": match.matched,
        "terms": match.total,
        "expanded": match.expanded,
        "coverage": round(match.coverage, 4),
        "safe": match.safe,
    }
    if not match.safe or match.matched < 2 or not match.expanded:
        return False
    if lexical_rank > 3:
        return (
            match.supported
            and match.matched >= 3
            and match.coverage >= 0.75
            and match.expanded >= 2
            and scores[0] >= 0.55
        )
    # Require either substantial passage coverage, a verbatim compound name,
    # or clear separation from the nearest competing result. Never infer a
    # large gap from a one-item page, or compare with the average tail.
    if match.supported and scores[0] >= 0.55:
        return True
    if lexical_rank <= 2 and match.coverage >= 0.4 and _COMPOUND.search(query):
        return True
    if len(scores) < 2:
        return False
    margin = scores[0] - max(scores[1:])
    signals["nearest_margin"] = round(margin, 4)
    return bool(
        lexical_rank <= 2
        and scores[0] >= 0.55
        and margin >= 0.03
        and match.coverage >= 0.25
    )
