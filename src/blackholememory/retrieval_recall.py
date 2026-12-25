"""Bounded bilingual candidate selection. Nothing here grades an answer."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .retrieval_evidence import strip_questions
from .retrieval_parts import split_parts
from .retrieval_language import _GENERIC, _concepts, _words
from .retrieval_supporting import _flag, _valid_grade
from .retrieval_time import _NAMED_DAY, _normalize_day

# Retrieval-only associations. A related word is a reason to read a record,
# never a reason to treat it as proof. Literal names and numbers stay intact.
_GROUPS = (
    "build builds compilation compile compiled сборка сборки сборку собрали собран пересборка пересобрали",
    "install installation installed installer setup установка установки установке установили установлен установщик установщика установщике установщиком",
    "package packages packaging bundle distribution пакет пакета пакете поставки дистрибутив упаковка",
    "publish published publishing publication публикация публикации опубликовали опубликован выкладка",
    "release releases выпуск выпуска выпуске выпустили релиз релиза релизе",
    "verify verified verification validate validation validated проверка проверке проверку проверки проверяли сверили сверка",
    "acceptance accepted приёмка приемка приемке приемки приемку приняли",
    "smoke probes probe проба пробы пробе прогона прогон",
    "evidence proof подтверждение свидетельство доказательство подтверждения доказательства",
    "report reports reporting отчеты отчет отчета отчете отчетов",
    "compare comparison compared сравнение сравнить сравнения сравнили сравнении",
    "count total number количество числа число всего сколько",
    "pass passed successful succeeded успешно прошел прошли прошла пройдено",
    "read reads reading чтение чтения чтении читают прочитать",
    "write writes writing запись записи записать записывать записали",
    "remove removal removed delete deleted deletion удаление удаления удалить удалили убрали исключили",
    "cleanup clean очистка очистки очистке очистку очистить чистка",
    "replace replacement replaced замена замены заменили заменить сменили",
    "move moved перенос переноса перенесли перенесен перенести",
    "import imports imported импорт импорта импорте импортов",
    "export exports exported экспорт экспорта экспорте выгрузка",
    "dependency dependencies зависимость зависимости зависимостей",
    "repository repositories repo repos репозиторий репозитория репозитории репозиториев репо",
    "root roots корень корня корне корневой",
    "directory directories folder folders каталог каталога каталоге папка папки папке",
    "path paths путь пути путей путям",
    "link links ссылка ссылки ссылок",
    "file files файл файла файлов файлы файле",
    "history historical история истории исторический исторического исторических",
    "version versions revision revisions версия версии версию версий ревизия ревизии редакции",
    "previous prior old прежняя прежний предыдущей предыдущий старый старой",
    "security safety safe secure безопасность безопасности безопасный безопасных",
    "guard protection protected protect защита защиты защиту защитили защищает",
    "trust trusted доверие доверия доверенный доверенных",
    "permission rights право права прав полномочия полномочий",
    "boundary boundaries граница границ границы",
    "scope область области охват охвата рамки",
    "external outside внешний внешней внешних сторонних",
    "internal inside внутренний внутреннего внутренних",
    "network networking сетевой сетевых сети",
    "cold холодный холодного холодных",
    "warm warmed warmup прогрев прогрева теплый",
    "idle inactivity бездействие бездействия простоя простаивающей",
    "deadline timeout таймаут ожидания ждать срок сроки",
    "speed latency duration время времени скорость скорости длительность длительности",
    "queue queued очередь очереди",
    "capacity size размер размера объем объема вместимость",
    "depth глубина глубины глубину",
    "index indexing индексация индексации индексирования",
    "ranking rerank relevance ранжирование ранжирования релевантность релевантности",
    "retrieval search поиск поиска поиске поисковой выдача выдачи выдаче",
    "logs log logging логи логов журнала журналов журналирование",
    "benchmark benchmarks бенчмарк бенчмарка бенчмарки тестирование тестирования",
    "configuration settings настройка настройках настройки конфигурация конфигурации",
    "default defaults умолчание умолчанию штатный штатного",
    "result outcome результат результата результаты итог итоги",
    "architecture architectural архитектура архитектуры архитектурной",
    "graph graphs граф графа графов графе",
    "node nodes vertex vertices узел узла узлов вершина вершин",
    "edge edges ребро ребра ребер связей",
    "runtime работающей работающего работающем рантайм рантайма",
    "live real живой живом живых рабочем рабочий реальных",
    "integration integrated интеграция интеграции интеграцию",
    "tool tools инструмент инструмента инструментов инструменты",
    "schema schemas схема схемы схему",
    "diagnostics diagnostic диагностика диагностики диагностике",
    "repair fix fixed исправили исправление исправления исправить починили",
    "decision decided решение решения решили выбрали принято",
    "data данных данные",
    "source sources источник источника источников",
    "limit maximum ограничение ограничений предельный максимум",
    "support supported поддержка поддержки поддерживает поддерживаются",
    "test tests testing тест теста тестов тесты тестах",
    "worker workers воркер воркера воркеров",
    "monitor monitoring наблюдение наблюдения мониторинг мониторинга",
    "retry retries retrying повтор повтора повторов повторные повторных повторно",
    "reboot rebooted перезагрузка перезагрузке перезагрузки перезагрузку",
    "migration migrate migrated миграция миграции миграцию миграцией",
    "archive archives archived архивация архив архиве архива архивации архивировать",
    "workflow workflows сценарий сценарии сценария",
    "policy policies политика политики политике политику",
    "contract contracts контракт контракта контракте договоренности",
    "requirement requirements required требования требование требовалось требуется",
    "warning warnings предупреждение предупреждений предупреждения",
    "isolation isolated изоляция изоляцию изоляции изолированный",
    "navigation навигация навигацию навигации",
    "counter counters счетчик счетчика счетчиков счетчики",
    "threshold thresholds порог порога пороговое пороги",
    "coverage покрытие покрытия",
    "context контекст контекста контекстом контексте",
    "full полный полного полным полном полные полностью",
    "dataset datasets набор набора наборы наборов",
    "evaluation evaluate evaluated оценка оценки оценке оценку",
    "semantic семантический семантического семантических семантической семантику",
)
_SYNONYMS = {w: group.split()[0] for group in _GROUPS for w in group.split()}
_SPLIT = re.compile(r"[-_./]+")
_APPENDIX = re.compile(
    r"(?im)^\s*(?:questions|вопросы|синонимы|synonyms|keywords|ключевые слова)\s*:"
)
_STOP = _GENERIC | {
    "result",
    "data",
    "count",
    "previous",
    "live",
    "main",
    "local",
    "project",
}


def related_terms(words: set[str]) -> set[str]:
    """Normalize a token set without splitting or changing literal identifiers."""
    return {
        _SYNONYMS.get(word, word)
        for word in _concepts(sorted(words))
        if len(word) >= 3 and not word.isdecimal()
    } - _STOP


def concepts(text: str) -> set[str]:
    words = _words(text)
    # Keep the compound as a separate feature. Subwords can only help ranking.
    subwords = [
        token
        for word in words
        if not word.isalpha()
        for token in _SPLIT.split(word)
        if token != word and len(token) >= 3
    ]
    return related_terms(set(words + subwords))


# Additional associations for candidate admission only. Do not feed them
# into evidence coverage, refusal decisions or model grades.
_CLAUSE_GROUPS = (
    "endpoint endpoints адрес адресов адреса адресами",
    "directory catalog catalogue",
    "single единый единая единого",
    "revalidation повторной повторная перепроверке перепроверка перепроверки",
    "matching совпавших совпали совпадающих identical",
    "override overrides overridden переопределять переопределения переопределение",
    "ontology ontologies онтологии онтологий онтологию",
    "activation activate activated активации активация активировали",
    "operator оператора оператору оператором",
    "termination terminate завершения завершение завершении",
    "retention хранение храниться хранить хранении",
    "snapshot снимке снимку снимком снимках",
    "taxonomy taxonomies таксономия таксономии таксономию классификация классификации",
    "migration мигрировали мигрировал мигрирована",
    "brand branding branded бренд бренда брендинг брендинга переименовали",
    "interface ui интерфейс интерфейса интерфейсе интерфейсы",
    "integration integrate integrating интегрировали интегрирован подключили внедрили",
    "wrapper wrappers обертка обертке обертки обертку",
    "update refresh refreshed refreshing обновляли обновляется обновлять",
    "skip skipped пропуск пропустили пропущен пропущена",
    "brightness bright overbright яркость яркости яркий яркие ярких",
    "halo halos glow свечение свечения ореол ореолы ореолов",
    "soft softened soften смягчили смягчить смягчение",
)
_CLAUSE_ALIASES = {w: g.split()[0] for g in _CLAUSE_GROUPS for w in g.split()}
_HTTP_STATUS = re.compile(r"\bhttp[ /-]+([1-5]\d\d)\b")
_WRITE = re.compile(r"\b(?:при|для|во время|ошибк[аиу]) записи\b")
_CAUSE = re.compile(r"\b(?:root causes?|causes?|причин[аыуе]?)\b")


def clause_terms(part: str) -> set[str]:
    """Comparable hints for one clause, a title, a slug or a source passage."""
    text = _NAMED_DAY.sub(_normalize_day, part.casefold().replace("ё", "е"))
    terms = {_CLAUSE_ALIASES.get(w, w) for w in concepts(text)}
    if re.search(r"\bui\b", text):
        terms.add("interface")
    if _WRITE.search(text):
        terms.add("write")
    if _CAUSE.search(text):
        terms.add("cause")
    terms.update("http-" + code for code in _HTTP_STATUS.findall(text))
    return terms


def clause_overlap(wanted: set[str], actual: set[str]) -> set[str]:
    """Count a matched identifier and its component words only once."""
    shared = wanted & actual
    if any(_HTTP_STATUS.fullmatch(w) for w in wanted - shared):
        return set()
    components = {
        token
        for word in shared
        if not word.isalpha()
        for token in _SPLIT.split(word)
        if token != word
    }
    return shared - components


def candidate_limit(query: str, requested: int, *, enabled: bool) -> int:
    """Widen only the provider read, not the model or the returned page."""
    if not enabled or requested >= 80 or not 20 <= len(query) <= 512:
        return requested
    return 80 if len(concepts(query)) >= 4 else requested


@dataclass(frozen=True)
class CandidateTerms:
    position: int
    shared: frozenset[str]
    score: float


def alternatives(query: str, rows: list[dict], project: str) -> list[int]:
    """Promote rare concept combinations inside the already authorized pool."""
    if not project or len(rows) < 6 or not 12 <= len(query) <= 512:
        return []
    parts = split_parts(query)[:2]
    normalize = clause_terms if parts else concepts
    wanted = normalize(query)
    if len(wanted) < 3:
        return []

    clauses = [normalize(part) for part in parts] or [wanted]
    matches = {}
    frequency = Counter()
    for pos, row in enumerate(rows[:100]):
        meta = row.get("metadata") or {}
        if (row.get("project") or meta.get("project")) != project:
            continue
        if not _valid_grade(row) or any(
            _flag(row, f)
            for f in (
                "possible_conflict",
                "open_temporal_conflict",
                "no_direct_answer",
                "reviewed_relevance",
            )
        ):
            continue
        body = row.get("content") or row.get("memory")
        if not isinstance(body, str) or not body:
            continue
        passage = _APPENDIX.split(strip_questions(body[:3400]), maxsplit=1)[0]
        shared = wanted & normalize(passage)
        frequency.update(shared)
        matches[pos] = shared
    if len(matches) < 5:
        return []
    weights = {w: math.log((len(matches) + 1) / (n + 1)) for w, n in frequency.items()}
    picks = []
    for terms in clauses:
        pool = []
        for pos, shared in matches.items():
            common = clause_overlap(terms, shared) if parts else terms & shared
            rare = {w for w in common if frequency[w] <= max(2, len(matches) // 4)}
            if len(common) < 2 or not rare or (len(common) == 2 and len(rare) < 2):
                continue
            score = sum(weights[w] for w in sorted(common)) + 1.0 / (1 + pos)
            pool.append(CandidateTerms(pos, frozenset(common), score))
        chosen = []
        for item in sorted(pool, key=lambda x: -x.score):
            if any(item.shared <= other.shared for other in chosen):
                continue
            chosen.append(item)
            if item.position not in picks:
                picks.append(item.position)
            if len(chosen) == 2:
                break
    return picks


def shortlist(query: str, project: str, rows: list[dict], keep: set[str]) -> list[dict]:
    """Keep vector leaders and admit a bounded number of distinct tail matches."""

    def original(row):
        return (row.get("metadata") or {}).get("source_id") in keep

    if all(original(row) for row in rows):
        return rows
    extra = set(alternatives(query, rows, project)[:4])
    return [row for i, row in enumerate(rows) if original(row) or i in extra]


def reserve_paraphrases(query: str, project: str, rows: list[dict]) -> list[dict]:
    """Preserve the head, other projects and grades. Never manufacture evidence."""
    if not rows or (rows[0].get("metadata") or {}).get("reviewed_relevance"):
        return rows
    chosen = [i for i in alternatives(query, rows, project) if i >= 8]
    if not chosen:
        return rows
    slots = [
        i
        for i, row in enumerate(rows)
        if i >= 4
        and (row.get("project") or (row.get("metadata") or {}).get("project"))
        == project
    ]
    order = [i for i in chosen if i in slots] + [i for i in slots if i not in chosen]
    result = rows.copy()
    for slot, index in zip(slots, order, strict=True):
        result[slot] = rows[index]
    return result
