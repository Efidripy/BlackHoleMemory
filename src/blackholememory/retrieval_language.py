"""Bounded bilingual evidence. Vector hints never become evidence of an answer."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Only listed families inflect. Stemming arbitrary words corrupts product names
# and can merge unrelated Russian words with the same short prefix.
_NOUN_ENDINGS = {
    "а": ("а", "ы", "и", "е", "у", "ой", "ою", "ей", "ам", "ами", "ах"),
    "ия": ("ия", "ии", "ий", "ию", "ией", "иям", "иями", "иях"),
    "й": ("й", "я", "ю", "ем", "е", "и", "ев", "ям", "ями", "ях"),
    "ь": ("ь", "и", "ью", "ей", "ям", "ями", "ях"),
    "ие": ("ие", "ия", "ию", "ии", "ием", "ий", "иям", "иями", "иях"),
    "е": ("е", "я", "ю", "ем", "ам", "ами", "ах"),
    "о": ("о", "а", "у", "ом", "е", "ам", "ами", "ах", ""),
    "": ("", "а", "у", "ом", "е", "ы", "и", "ов", "ам", "ами", "ах"),
}

# English forms and explicit Russian verbs are complete words. The first
# English word names a concept; repetitions and translations get one vote.
_FAMILIES = (
    ("log logs logging logfile logfiles", "журнал лог логирование", ""),
    ("error errors", "ошибка", "ошибок"),
    ("failure failures failed outage outages", "сбой отказ авария неудача", ""),
    ("crash crashes crashed", "падение", "упал упала упало падает"),
    ("backup backups", "бэкап бекап", ""),
    (
        "restore restores restoring restored recovery recover recovered",
        "восстановление",
        "восстановить восстанавливать восстановили восстановлен восстановлена восстановлены",
    ),
    (
        "restart restarting restarted restarts",
        "перезапуск рестарт",
        "перезапустить перезапускать перезапустили перезапущен перезапущена",
    ),
    (
        "start started startup launch launching launched",
        "запуск старт",
        "запустить запускается запущен запущена запустили",
    ),
    (
        "stop stopped shutdown",
        "остановка",
        "остановить остановлен остановлена остановили",
    ),
    ("service services", "сервис служба", ""),
    ("server servers", "сервер", ""),
    ("client clients", "клиент", ""),
    ("launcher launchers", "лаунчер", ""),
    ("connector connectors", "коннектор", ""),
    ("plugin plugins", "плагин", ""),
    ("database databases db", "", "бд"),
    ("cluster clusters", "кластер", ""),
    (
        "storage store stored storing",
        "хранилище хранение",
        "хранилищ хранилища хранилищу хранилищем хранилищах хранит хранится хранятся храним хранить размещена расположена",
    ),
    ("memory memories", "память воспоминание", ""),
    ("record records entry entries", "запись", "записей записи"),
    (
        "search searching retrieval lookup find locate",
        "поиск выдача",
        "найти искать ищет",
    ),
    (
        "measure measured measurement evaluate evaluation eval assess assessment",
        "оценка измерение замер",
        "оценить оценивать измерить измерять замерить",
    ),
    ("accuracy precision", "точность", ""),
    ("quality", "качество", ""),
    ("projection projections", "проекция", ""),
    ("relevance relevancy", "релевантность", ""),
    ("confidence", "уверенность", ""),
    ("result results", "результат", ""),
    (
        "hide hides hidden suppress suppressed withhold withheld",
        "скрытие отсечение",
        "скрыт скрыты скрыть скрывает скрываются скрывается отсекает отсеивать",
    ),
    ("query queries request requests", "запрос", ""),
    ("response responses answer answers", "ответ", ""),
    ("index indexes indices indexing indexed", "индекс индексация", "индексировать"),
    ("cache caches cached caching", "кеш кэш кеширование кэширование", "кешем кэшем"),
    (
        "vector vectors",
        "вектор",
        "векторный векторного векторная векторной векторные векторных",
    ),
    (
        "connection connections connect connected connecting",
        "подключение соединение",
        "подключить подключен подключена подключены",
    ),
    (
        "configuration config settings configure configuring configured",
        "настройка конфигурация",
        "настроить настроена настроен настроены настроек",
    ),
    ("permission permissions", "разрешение", ""),
    ("access", "доступ", ""),
    (
        "enable enabled enabling",
        "включение",
        "включить включен включена включено включены",
    ),
    (
        "disable disabled disabling",
        "отключение выключение",
        "отключить отключен отключена отключено отключены выключить выключен выключена выключено выключены",
    ),
    (
        "allow allowed permitted",
        "",
        "разрешено разрешен разрешена разрешены допускается",
    ),
    ("forbidden prohibited denied", "запрет", "запрещено запрещен запрещена запрещены"),
    ("version versions", "версия", ""),
    ("revision revisions", "ревизия", ""),
    ("release releases", "релиз", ""),
    (
        "update updates updated updating",
        "обновление",
        "обновить обновили обновлен обновлена",
    ),
    (
        "install installed installation",
        "установка",
        "установить установлен установлена установили",
    ),
    (
        "remove removed removal delete deleted deletion",
        "удаление",
        "удалить удалили удален удалена удалены",
    ),
    ("build builds building", "сборка", "собрать собран собрана сборок"),
    ("test tests testing", "тест тестирование", "протестировать"),
    (
        "check checks verify verification validate validation",
        "проверка валидация",
        "проверить проверили проверяем проверок",
    ),
    ("file files", "файл", ""),
    ("folder folders directory directories", "папка каталог директория", "папок"),
    ("path paths", "путь", "пути путей путем путях"),
    ("repository repositories repo repos", "репозиторий", ""),
    ("project projects", "проект", ""),
    ("branch branches", "ветка", "веток"),
    ("queue queues", "очередь", "очередей"),
    ("task tasks", "задача", "задач"),
    ("worker workers", "воркер", ""),
    ("agent agents", "агент", ""),
    ("port ports", "порт", ""),
    ("network networks", "сеть", "сетей"),
    ("device devices", "устройство", ""),
    ("driver drivers", "драйвер", ""),
    ("screen screens display", "экран дисплей", ""),
    ("firmware", "прошивка", "прошивок"),
    ("timeout timeouts", "таймаут", "тайм-аут"),
    ("latency delays delay", "задержка", "задержек"),
    ("status state", "статус состояние", ""),
    ("reason reasons cause causes", "причина", ""),
    ("change changes changed", "изменение", "изменить изменили изменилось"),
    ("decision decisions", "решение", ""),
    ("migration migrations migrate migrated", "миграция", ""),
    ("rollback", "откат", "откатить"),
    ("duplicate duplicates", "дубликат", "дубли дублей"),
    ("snapshot snapshots", "снимок", "снимка снимков снимки снимками"),
    ("rotation rotate rotated", "ротация", "ротировать"),
    ("module modules", "модуль", "модулей"),
    ("application applications app apps", "приложение", "приложений"),
    ("line lines", "строка", "строк"),
    ("main", "", "основной главный главного основном главном"),
    ("local", "", "локальной локального локальный локальная локальную локальном"),
    ("retention retain retained", "", "сохранили сохраняет сохраняются"),
    (
        "architecture architectural",
        "архитектура",
        "архитектурную архитектурный архитектурной",
    ),
    ("research study", "исследование", "исследований"),
    ("ecosystem ecosystems", "экосистема", ""),
    ("limit limits maximum", "лимит предел ограничение", "ограничен максимум"),
    ("default defaults", "умолчание", "умолчанию"),
    ("save saved saving", "сохранение", "записать сохранять сохраняется сохранить"),
    ("hardlink hardlinks hardlinked", "", "хардлинк хардлинки"),
    ("symlink symlinks", "", "симлинк симлинки"),
    (
        "reject rejects rejected",
        "блокировка",
        "отклоняет отклонить блокирует заблокирован",
    ),
    ("hook hooks", "хук", "хуков"),
    ("event events", "событие", "событий"),
    ("source sources", "источник", ""),
    ("policy policies", "политика", "политик"),
    ("rule rules", "правило", "правил"),
    ("flag flags", "флаг", ""),
    ("parameter parameters", "параметр", ""),
    ("field fields", "поле", "поля полей"),
    ("mode modes", "режим", ""),
    ("location locations", "расположение", "находится находятся"),
    ("value values", "значение", "значений"),
    ("time duration", "время", "времени"),
    ("interval intervals", "интервал", ""),
    ("threshold thresholds", "порог", ""),
    ("format formats", "формат", ""),
    ("session sessions", "сессия", "сессий"),
    ("route routes routing", "маршрут маршрутизация", ""),
    ("command commands", "команда", "команд"),
    ("process processes", "процесс", ""),
    ("owner owners", "владелец", "владельца владельцы"),
    ("token tokens", "токен", ""),
    ("authorization", "авторизация", ""),
    ("contract contracts", "контракт", ""),
    ("transport", "транспорт", ""),
    ("artifact artifacts", "артефакт", ""),
    ("component components", "компонент", ""),
    ("provider providers", "провайдер", ""),
    ("model models", "модель", "моделей"),
    ("graph graphs", "граф", ""),
    ("embedding embeddings", "эмбеддинг", ""),
    ("metadata", "", "метаданные метаданных"),
    ("identifier identifiers", "идентификатор", ""),
    ("document documents", "документ", ""),
)


def _forms() -> dict[str, str]:
    result = {}
    for english, nouns, extra in _FAMILIES:
        concept = english.split()[0]
        for word in english.split() + extra.split():
            result[word] = concept
        for noun in nouns.split():
            suffix = next(s for s in _NOUN_ENDINGS if noun.endswith(s))
            stem = noun.removesuffix(suffix)
            result.update({stem + ending: concept for ending in _NOUN_ENDINGS[suffix]})
    for stem, concept in (
        ("включенн", "enable"),
        ("отключенн", "disable"),
        ("выключенн", "disable"),
        ("разрешенн", "allow"),
        ("запрещенн", "forbidden"),
    ):
        result.update(
            {
                stem + ending: concept
                for ending in "ый ая ое ые ой ого ых ом ым ыми ую ому".split()
            }
        )
    return result


_FORMS = _forms()
_STOP = set(
    "a an and the or how what why when where who which can could should do does did i "
    "to as in is are was were at on of by for with from after before this that "
    "как что почему где когда чем кто чего куда какой какая какое какие каков какого "
    "каких каком каким которой чтобы можно нужно надо был была были было ли на при по "
    "в и а но или во из к у для от со с о об через это после до такое его ее".split()
)
_GENERIC = {
    "api",
    "bhm",
    "mcp",
    "project",
    "memory",
    "status",
    "reason",
    "change",
    "check",
    "system",
    "система",
}
_NEGATIVE = set(
    "не нет без никогда нельзя no not never without cannot neither nor".split()
)
_OPPOSITES = (
    {"enable", "disable"},
    {"allow", "forbidden"},
    {"start", "stop"},
    {"install", "remove"},
)
_TOKEN = re.compile(r"[\w]+(?:[-./][\w]+)*(?:\+\+|#)?")
_CONTRACTION = re.compile(r"\b\w+n['’]t\b")
# A separate named subject may introduce its own negation after a comma.
# Do not carry that negation back into the previous assertion.
_PART = re.compile(
    r"[.!?;](?:\s+|$)|\n+|,\s+(?=[A-Z][\w-]{2,}\s+(?:не |does not |is not ))"
)
_APPENDIX = re.compile(r"(?im)^[ \t]*(?:вопросы|questions):")
_BACKUP = re.compile(
    r"\bрезервн(?:ая|ой|ую|ые|ых|ыми|ым|ое|ого|ому|ом)\s+копи(?:я|ю|и|й|ями|ям|ях|ей|ровани(?:е|я|ю|и|ем))\b"
)
_DB = re.compile(r"\bбаз(?:а|ы|у|е|ой|ами|ах|ам)?\s+данных\b")


@dataclass(frozen=True)
class LanguageMatch:
    matched: int
    total: int
    coverage: float
    expanded: int
    safe: bool
    supported: bool


def _words(text: str) -> list[str]:
    text = _CONTRACTION.sub("not", text.lower())
    text = re.sub(r"\bкаким\s+способом\b", "как", text)
    text = _DB.sub("бд", _BACKUP.sub("бэкап", text))
    text = re.sub(
        r"\bж[её]стк(?:ая|ие|ую|ой|их|ими) ссылк(?:а|и|у|ой|ами|ах)\b", "хардлинк", text
    )
    text = re.sub(
        r"\bсимволическ(?:ая|ие|ую|ой|их|ими) ссылк(?:а|и|у|ой|ами|ах)\b",
        "симлинк",
        text,
    )
    return [
        word.replace("ё", "е") if word.isalpha() else word
        for word in _TOKEN.findall(text)
    ]


def _concepts(words: list[str]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for word in words:
        if word not in _STOP and word not in _NEGATIVE:
            result.setdefault(_FORMS.get(word, word), set()).add(word)
    return result


def is_language_term(word: str) -> bool:
    """Known translations and grammatical words are not names of products."""
    term = word.casefold()
    return term in _FORMS or term in _STOP or term in _GENERIC


def vector_query(query: str) -> str:
    """Disambiguate withheld search results, not hidden files or UI controls."""
    if not query or len(query) > 384:
        return query
    words = _words(query)
    if any(any(c.isdigit() or c in "_/" for c in w) for w in words):
        return query
    terms = _concepts(words).keys()
    if (
        "hide" in terms
        and terms & {"search", "result", "response"}
        and terms & {"confidence", "relevance", "answerability"}
        and not terms & {"file", "folder", "screen"}
    ):
        hint = (
            "поиск отказ от ответа уверенность answerability"
            if re.search("[а-яё]", query, re.I)
            else "search confidence abstention answerability"
        )
        return f"{query} {hint}"
    return query


def missing_setup_context(query: str, name: str, texts: list[str]) -> bool:
    """A roadmap mention alone cannot explain how to configure a named resource."""
    concepts = _concepts(_words(query))
    resources = concepts.keys() & {"cluster", "database", "server", "queue", "worker"}
    if "configuration" not in concepts or not resources:
        return False
    for text in texts:
        for part in _PART.split(_APPENDIX.split(text, maxsplit=1)[0]):
            words = _words(part)
            if (
                name in words
                and (resources | {"configuration"}) & _concepts(words).keys()
            ):
                return False
    return True


_QUANTITY = re.compile(
    r"\b(?:сколько|скольких|скольки|how many|how much|how long|what number|"
    r"како[йе] (?:максимальн\w+ |минимальн\w+ )?(?:лимит|порог|время|число|количество|таймаут|интервал))\b",
    re.I,
)
_AMOUNT = re.compile(
    r"(?<![\w.-])\d+(?:[.,]\d+)?(?:\s*(?:ms|s|mb|gb|мс|сек|мин|мб|гб))?\b|"
    r"\b(?:one|two|three|four|five|zero|unlimited|none|один|одна|два|две|три|четыре|пять|ноль|без ограничений)\b",
    re.I,
)


def has_answer_focus(query: str, statement: str) -> bool:
    """Do not count a topic mention as a requested measurement."""
    if not _QUANTITY.search(query):
        return True
    given = {m.group().casefold() for m in _AMOUNT.finditer(query)}
    return any(m.group().casefold() not in given for m in _AMOUNT.finditer(statement))


def compare_language(query: str, text: str) -> LanguageMatch:
    """Compare one bounded local passage at a time; the result never contains user text."""
    empty = LanguageMatch(0, 0, 0.0, 0, False, False)
    if not query or not text or len(query) > 512:
        return empty
    words = _words(query)
    terms = _concepts(words)
    total = len(terms)
    if not 1 <= total <= 32:
        return empty
    required = {
        word
        for word in words
        if word not in _STOP
        and word not in _NEGATIVE
        and (
            any(ch.isdigit() for ch in word)
            or (
                word not in _FORMS
                and (word.isascii() or any(ch in "_./-+#" for ch in word))
            )
        )
    }
    negative = bool(_NEGATIVE.intersection(words))
    # Do not let truncation turn a longer identifier into a different one.
    source = text[:12288]
    if len(text) > len(source):
        source = source[: max(0, source.rfind(" "), source.rfind("\n"))]
    source = _APPENDIX.split(source, maxsplit=1)[0]
    best = LanguageMatch(0, total, 0.0, 0, False, False)
    for part in _PART.split(source):
        if not part.strip() or len(part) > 1024:
            continue
        passage = _words(part)
        found = _concepts(passage)
        common = terms.keys() & found.keys()
        if not common:
            continue
        expanded = sum(terms[c].isdisjoint(found[c]) for c in common)
        matched = len(common)
        coverage = matched / total
        safe = required.issubset(passage) and negative == bool(
            _NEGATIVE.intersection(passage)
        )
        safe = safe and not any(
            pair & terms.keys() and pair & terms.keys() != pair & found.keys()
            for pair in _OPPOSITES
        )
        supported = (
            safe and matched >= 2 and coverage >= 0.6 and bool(common - _GENERIC)
        )
        current = LanguageMatch(matched, total, coverage, expanded, safe, supported)
        if (supported, safe, matched, -expanded) > (
            best.supported,
            best.safe,
            best.matched,
            -best.expanded,
        ):
            best = current
            if supported and matched == total and not expanded:
                break
    return best


def language_bonus(query: str, text: str) -> float:
    """Small lexical hint only. The semantic score and confidence thresholds stay untouched."""
    match = compare_language(query, text)
    if not match.supported or not match.expanded:
        return 0.0
    return 0.12 * match.expanded / match.total
