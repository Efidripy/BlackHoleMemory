"""Extract bounded, explicit claims from prose. Never evaluate examples or code."""

from __future__ import annotations

import re
from dataclasses import dataclass


# Treat each role as exclusive only within the same explicit subject and scope.
# A negative claim about X says nothing about whether Y has that role.
@dataclass(frozen=True)
class Claim:
    kind: str
    subject: str
    value: str
    line: int
    denied: bool = False


_TOKEN = r"[\w][\w.-]{0,63}"
_NAME = rf"{_TOKEN}(?: {_TOKEN}){{0,4}}"
_ROLE = (
    r"(?:(?:single )?source of truth|authoritative (?:store|storage)|"
    r"(?:единственн(?:ый|ым) )?источник(?:ом|а)? истины|"
    r"авторитетн(?:ое|ым) хранилищ(?:е|ем)|primary database|"
    r"(?:основн|главн)(?:ая|ой|ую) баз(?:а|ой|у) данных)"
)
_FOR = rf"(?:(?: for | для )(?P<scope>{_NAME}))?"
_ROLE_FIRST = re.compile(
    rf"(?:the )?(?P<role>{_ROLE}){_FOR}(?: is | [-—–] |: )(?P<target>{_TOKEN})"
)
_TARGET_FIRST = re.compile(
    rf"(?P<target>{_TOKEN}) (?:[-—–] )?(?:is )?(?P<deny>not |no longer |не |больше не )?"
    rf"(?:the |является )?(?P<role>{_ROLE}){_FOR}"
)
_USES = re.compile(
    rf"(?P<scope>{_TOKEN}) (?:uses|использует) (?P<target>{_TOKEN}) "
    rf"(?:as (?:its |the )?|как |в качестве )(?P<role>{_ROLE})"
)
_STATUS = re.compile(
    rf"({_NAME}) (?:is )?(enabled|disabled|включен[аоы]?|выключен[аоы]?|отключен[аоы]?)"
)
_PERMISSION = re.compile(
    rf"({_NAME}) (?:(?:is|are) )?(allowed|forbidden|prohibited|разрешен[аоы]?|запрещен[аоы]?)"
)
_DIRECT = re.compile(
    rf"(?:direct writes? to |прям(?:ые записи|ая запись) в )({_TOKEN})"
)
_PORT = re.compile(rf"({_NAME}) (?:port|порт)\s*(?:[:=]|is|—)\s*(\d{{1,5}})")
_SETTING = re.compile(r"([\w][\w.-]{1,95})\s*=\s*([\w.-]{1,80})")
_GENERIC = {
    "port",
    "порт",
    "version",
    "status",
    "name",
    "project",
    "host",
    "path",
    "id",
    "value",
    "state",
}
_SWITCHES = {
    "on": "on",
    "off": "off",
    "true": "on",
    "false": "off",
    "enabled": "on",
    "disabled": "off",
}
_ALIASES = {
    "кеш": "cache",
    "кэш": "cache",
    "кэш поиска": "search cache",
    "кеш поиска": "search cache",
    "поиск": "search",
    "память": "memory",
    "памяти": "memory",
}
_UNCERTAIN = re.compile(
    r"\b(?:if|when|was|were|until|previously|should|would|could|might|maybe|planned|proposed|"
    r"e\.g|suppose|sample|examples?|historical|history|formerly|old|legacy|deprecated|test|staging|production|prod|dev|"
    r"если|был[аои]?|ранее|прежде|пример[ыа]?|когда|нужно|возможно|планируется|"
    r"например|допустим|предлагается|история|раньше|стар(?:ый|ое|ая)|устарел[аои]?|тест|прод|продакшен)\b"
)
_HEADER = re.compile(
    r"(?:решение|решения|архитектура|сейчас|настройки|факты|decision|decisions|"
    r"architecture|current|settings|facts|adr-\d+)"
)
_PREFIX = re.compile(r"^(?:[-*•] |\d+[.)] |#{1,6} )")
_SPLIT = re.compile(r"(?<=[.!?;])\s+")


def _name(value: str) -> str:
    return _ALIASES.get(value, value)


def _assertion(text: str, line: int) -> Claim | None:
    text = text.removesuffix(";").removesuffix(".").strip()
    if not text or len(text) > 240:
        return None
    if match := _SETTING.fullmatch(text):
        key, value = match.groups()
        key = key.casefold()
        if key in _GENERIC or not any(c.isalpha() for c in key):
            return None
        if not any(c in key for c in "_.-") and value.casefold() not in _SWITCHES:
            return None
        if key.endswith("_port") and value.isdecimal() and 0 < int(value) <= 65535:
            return Claim("port", key[:-5], str(int(value)), line)
        setting = _SWITCHES.get(value.casefold(), value)
        return Claim(
            "switch" if setting in ("on", "off") else "setting", key, setting, line
        )

    text = text.casefold().replace("ё", "е")
    for pattern in (_ROLE_FIRST, _TARGET_FIRST, _USES):
        if match := pattern.fullmatch(text):
            role = match["role"]
            kind = (
                "primary_database"
                if "database" in role or "баз" in role
                else "authority"
            )
            subject = _name(match["scope"] or "")
            target = match["target"]
            return Claim(
                kind, subject, target, line, bool(match.groupdict().get("deny"))
            )

    if re.search(r"\b(?:not|не|never|никогда)\b", text):
        return None
    if match := _STATUS.fullmatch(text):
        subject, state = match.groups()
        active = state == "enabled" or state.startswith("включ")
        return Claim(
            "switch",
            _name(subject.removesuffix(" is")),
            "on" if active else "off",
            line,
        )
    if match := _PERMISSION.fullmatch(text):
        subject, state = match.groups()
        subject = subject.removesuffix(" are").removesuffix(" is")
        if direct := _DIRECT.fullmatch(subject):
            subject = "direct writes to " + direct[1]
        allowed = state == "allowed" or state.startswith("разрешен")
        return Claim("permission", subject, "allow" if allowed else "deny", line)
    if match := _PORT.fullmatch(text):
        subject, port = match.groups()
        if 0 < int(port) <= 65535:
            return Claim("port", subject, str(int(port)), line)
    return None


def extract_claims(body: str) -> tuple[Claim, ...]:
    """One unambiguous assertion per slot and record, preserving source line numbers."""
    lines = body.splitlines()
    if len(lines) > 48:
        return ()
    slots: dict[tuple[str, str], Claim] = {}
    ambiguous = set()
    skip_section = False
    fence = None
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if text.startswith(("```", "~~~")):
            if fence is None:
                fence = text[:3]
            elif text.startswith(fence):
                fence = None
            continue
        if fence or not text or text.startswith(">"):
            continue
        text = _PREFIX.sub("", text)
        label, sep, remainder = text.partition(":")
        if _HEADER.fullmatch(label.casefold()) and (
            sep or line.lstrip().startswith("#")
        ):
            skip_section = False
            text = remainder.strip()
        elif text.endswith(":") or line.lstrip().startswith("#"):
            skip_section = True
            continue
        if _UNCERTAIN.search(text.casefold()):
            if not text.endswith((".", "!", "?")):
                skip_section = True
            continue
        if skip_section or len(text) > 720:
            continue
        for sentence in _SPLIT.split(text):
            claim = _assertion(sentence, number)
            if claim is None:
                continue
            key = (claim.kind, claim.subject)
            first = slots.setdefault(key, claim)
            if (first.value, first.denied) != (claim.value, claim.denied):
                ambiguous.add(key)
            if len(slots) > 12:
                return ()
    return tuple(claim for key, claim in slots.items() if key not in ambiguous)
