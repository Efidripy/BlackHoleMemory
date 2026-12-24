# Использование

BlackHoleMemory — локальная память для AI-агентов. SQLite WAL хранит
authoritative lifecycle и metadata, Mem0 отвечает за semantic/logical layer,
Qdrant используется как восстанавливаемая vector projection, а LangGraph — для
оркестрации stateful flows.

## Authority and projection

SQLite is the authoritative store. In the canonical authoritative runtime the
in-process projection worker is intentionally disabled by the SQLite authority
guard; this is a protection boundary, not a runtime failure. A separate,
launcher-managed projection sidecar continuously consumes the transactional
outbox in `sqlite-shadow` mode and writes only the rebuildable Qdrant
projection. Qdrant must never become a second source of truth. The
compatibility-sidecar boundary is documented in
[`docs/architecture-authority.md`](architecture-authority.md).

The sidecar is started automatically by the authoritative launcher. Its status
and bounded logs are local runtime artifacts:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-bhm-projection-sidecar.ps1 -Action Status
```

If the sidecar was stopped or a bounded backlog needs recovery, use the
operator flow:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bhm-projection-operator.ps1 -Action drain -MaxCycles 32
```

The flow temporarily runs the explicit projection worker in `sqlite-shadow`
mode, then restores the canonical `sqlite-authoritative` runtime and verifies
that pending and failed projection events are zero.

Metadata-only changes are projected with a stable
`projection_payload_digest`. If the vector text is unchanged, the sidecar uses
Qdrant `set_payload` instead of recomputing an embedding. Points created before
this digest existed are treated as stale once and refreshed from SQLite.

## Governed consolidation (manual, launcher-consent, or policy-auto-reviewed)

Governed consolidation creates a typed `no_op`, `create`, `revise`,
`supersede`, `archive` or `link` **proposal** from a bounded same-project set
of canonical SQLite memories. It is not an autonomous Mem0 editor: the
default analyzer is deterministic and non-persisting because upstream
`mem0ai==2.0.4` inference can write its vector store.

The feature is disabled by default. Do not enable it against a running live
database. First use the local CLI to inspect status and, only in an authorized
offline window, prepare a digest-bound migration using an already verified
backup:

```powershell
uv run python .\scripts\bhm-governed-consolidation.py `
  --action status `
  --database .\.runtime\live-memory\memories.sqlite3
```

After a separately approved migration and shadow activation, the standard
manual sequence is: create/replay proposal → inspect/validate → approve or
reject → dry-run → explicit `apply=true` with the exact proposal ID. Apply
performs same-transaction SQLite revalidation, emits the normal outbox event,
and leaves vector projection to the existing sidecar. A changed basis is marked
`stale`; no partial lifecycle operation is committed. `archive` and
`supersede` keep immutable revision provenance for recovery.

`BHM_GOVERNED_AUTO_REVIEW_APPLY_ENABLED=1` is only a configured policy signal;
it cannot replace the semantic reviewer or apply step. The runtime reports
`automatic_apply_enabled=false` regardless of that signal. Each semantic
proposal remains subject to exact privileged human attestation and a separate
explicit operator apply with the exact proposal ID. Setting
`BHM_GOVERNED_OPERATOR_CONSENT_REQUIRED=1` adds a stricter consent condition;
it does not create a launcher-mediated automatic route. This flow does not
create a background worker, poll for new memories, or alter manual recovery.

The bounded observability contract is content-safe: a proposal reports the
number of selected authority records and local analyzer duration; an accepted
apply reports its own duration plus the state and current lag of only the
outbox events it created. It never returns memory content from telemetry.

An optional local semantic editor can retrieve 1–20 candidate IDs through the
existing semantic path, then re-read those records from SQLite and return a
strict proposal JSON result. Its normal preview stays proposal-only; its stored
route enters the operator review queue only. It never turns Mem0/Qdrant into
writers. Its preview/store/shadow flow is documented in
[governed-semantic-editor.md](governed-semantic-editor.md); bounded quality
evidence and its limits are in [semantic-assurance.md](semantic-assurance.md).

The REST/MCP endpoints are authenticated, project-scoped and operator-only for
decision/apply. They are intentionally absent from the ordinary MCP attach
catalog. See [authority and projection boundaries](architecture-authority.md)
and [configuration](configuration.md) before requesting activation.

## Memory refinery

The refinery normalizes project aliases, tags, display titles, summaries and
taxonomy metadata without changing storage lifecycle or applying retention.
The safe flow always creates three distinct databases: a sealed rollback
backup, a writable rehearsal copy and a restore probe.

```powershell
uv run python .\scripts\run-memory-refinery.py rehearse `
  --database .\.runtime\live-memory\memories.sqlite3 `
  --backup .\.runtime\refinery\rollback-20260812.sqlite3 `
  --working-copy .\.runtime\refinery\working-20260812.sqlite3 `
  --restore-probe .\.runtime\refinery\restore-probe-20260812.sqlite3 `
  --plan .\.runtime\refinery\normalization-plan-20260812.json `
  --receipt .\.runtime\refinery\rehearsal-receipt-20260812.json
```

The rehearsal applies only to `--working-copy`, verifies the rollback backup's
SHA-256 before and after the run, restores it into `--restore-probe`, and
compares the logical SQLite fingerprint. Live apply requires both an exact plan
digest and `--allow-live` for every CLI apply target; any intervening
authoritative write makes the plan
stale and fails closed. All output paths must be distinct and must not already
exist, so a sealed backup or prior receipt cannot be overwritten. Historical
graph retention and `VACUUM` use the separate reviewed
[SQLite retention](sqlite-retention.md) flow; alias-orphan deletion is never
implied by refinery.
Stop the API and projection sidecar for the rehearsal/apply maintenance window;
Qdrant and the LLM may remain running. Tombstoned storage rows stay tombstoned,
and ambiguous provenance remains unset with an explicit unresolved count in the
plan instead of being guessed as synthetic.

## Disposable data hygiene

Одноразовая очистка подтверждённых disposable namespaces отделена от refinery
и retention. Она использует точный policy allowlist, существующий full backup и
selective rollback package. Active records сначала tombstone-ятся offline в
`prepare`, затем projection sidecar должен drain-нуть удаления, а
`projection-check` — подтвердить отсутствие каждого ID в Qdrant. Только после
нового post-prepare plan отдельное offline-окно разрешает физический `purge`.
`VACUUM` не является частью операции.

CLI, полный порядок остановки/запуска и restore описаны в
[Data hygiene](data-hygiene.md).

## Freshness and review inventory

For retrieval UX, `POST /bhm/search`, `POST /bhm/search/advanced`, and
`POST /bhm/context/compile` (and the matching MCP tools) accept
`history_scope=current|recent|all`. `current` is
the default live-memory view; `recent` includes historical records from the
last 30 days; `all` includes the full historical layer. `freshness_days`
(`1..3650`) overrides the 30-day recent window when needed. The cutoff uses
authoritative `updated_at` before sorting and pagination on SQLite, so noisy
trace history can be reduced without changing memory content. The legacy
`include_historical=true` remains equivalent to `history_scope=all`.

## Agent task context

`POST /bhm/agent-context` assembles one bounded, project-scoped read package
for an active coding agent. It combines optional current task context, latest
checkpoint, risk register, active tasks, an existing project summary, and
cited retrieval context. The route requires an explicit `project` even for an
all-project caller; an absent artifact is returned as `null`, not treated as a
failure.

The route reads the SQLite authority with `history_scope=current`; it does not
warm up or query Mem0/Qdrant and it does not start a model. Its `execution`
receipt explicitly declares no SQLite, Qdrant, Mem0, or task-state writes.
The optional REST `query`, budgets, and limits are bounded; an empty query is
replaced by the fixed current-task query rather than becoming an all-history
scan. Core MCP exposes the simple `bhm_agent_context(project)` form with those
safe defaults.

`mcp_transport` deliberately reports only aggregate server-side Streamable
HTTP state. `server_observation=attached` means the BHM server has observed an
attached transport session; it cannot prove that a particular Codex desktop
window has injected the native tool into its visible tool surface. Raw MCP
session IDs are not returned.

`audit-bhm-freshness-review.py` is a bounded, read-only baseline for review
planning. It opens the SQLite authority using `mode=ro` plus `PRAGMA
query_only=ON`; it does not write SQLite, Qdrant, Mem0, lifecycle state, or
review status. Pin `--as-of` for a reproducible digest and treat an exit code
of `2` as an incomplete bounded scan, not a clean baseline.

```powershell
uv run python .\scripts\audit-bhm-freshness-review.py `
  --database .\.runtime\live-memory\memories.sqlite3 `
  --as-of 2026-08-21T12:00:00Z `
  --max-records 5000 `
  --sample-limit 50 `
  --output .\.runtime\freshness-review\baseline.json
```

The report contains only project names, aggregate counts and hashed memory
references: never raw memory content, source references, paths, provenance or
source digests. The reason codes (`source_changed`, `superseded_by_revision`,
`contradicted`, `unreferenced`, `age_threshold_reached`) are review signals
only. In particular, age alone can never archive, tombstone or delete a
memory. Until WL-295.2 persists freshness-candidate decision events, review
latency and freshness false-positive rate may correctly be reported as
`unavailable` rather than fabricated as zero.

## Проверка знаний и качества поиска

Для одного проекта доступен авторизованный запрос
`GET /bhm/memory/knowledge-review?project=blackholememory&limit=20`.
Он проверяет до 5000 последних активных записей. В ответе `groups` содержит
группы одинаковых текстов, `conflicts` — несовместимые явные настройки,
порты и статусы, `patterns` — строки, встречающиеся в трёх и более
разных текстах. Сравнение учитывает окружение, ветку и другие поля области
действия. Произвольные смысловые противоречия могут остаться незамеченными.
Проверяйте `summary` и `truncated`. В каждой группе возвращается до 32 ссылок
на записи и ревизии без исходных текстов.

В поиске по текущим данным BHM группирует дубли среди найденных кандидатов
до разбиения на страницы. В выдаче остаётся самая свежая запись.
Поле `metadata.consolidation` сохраняет ссылки на источники, в компактной
выдаче `consolidation` содержит до пяти ID. У спорной записи появляется
`possible_conflict`, и поиск снижает уверенность. Для просмотра отдельных
записей используйте `history_scope=all`. Группировка не меняет исходные данные.

При одном точном идентификаторе ревизии, явном проекте, `limit=1` и без
дополнительных фильтров поиск проверяет уникальное совпадение всех терминов
в SQLite. Неоднозначные запросы проходят обычное ранжирование. Повторные
вызовы модели могут использовать оценки из памяти процесса до пяти минут.
Изменение содержимого, ревизии, порядка кандидатов или модели меняет ключ.

Для сравнения живого поиска подготовьте локальный JSON формата
`bhm.memory-golden.v1`. Каждый элемент `items` содержит `id`, `q`, `project`
и список точных `expected_ids` либо `expect_none: true`. Запустите первую
команду до изменения API и вторую после него в том же окружении с
`BHM_CALLER_TOKEN`. Сохраняйте подробные отчёты локально, в них есть
идентификаторы и заголовки.

```powershell
$evalArgs = @('--golden', '.runtime/golden.json', '--limit', '5', '--top', '3', '--detail', 'compact', '--abstain', '--timeout', '25')
python scripts/bhm_memory_eval.py @evalArgs --out .runtime/before.json
python scripts/bhm_memory_eval.py @evalArgs --baseline .runtime/before.json --out .runtime/after.json --comparison-out .runtime/delta.json
```

Сравнение требует одинакового корпуса и параметров. Точность делит число
найденных эталонных ID на все позиции top-K, полнота — на все эталонные ID.
MRR учитывает позицию первого совпадения во всей полученной странице.
Если задан `--abstain`, успешный отказ требует пустого списка без статуса
`confident`. Ошибки запросов, резервные ответы и задержки учитываются отдельно.
Метрики оценивают поиск по заданной разметке. Они не проверяют текст,
который затем сгенерирует агент.

### Разбор противоречий и устаревших решений

Обзор распознаёт отдельные утверждения в абзацах на русском и английском,
в том числе о роли хранилища, разрешениях, настройках и явных отрицаниях.
В `conflicts[].timeline` есть ссылки на ревизии и номера строк.
`possible_outdated_ids` содержит только кандидатов на пересмотр. Для такого
вывода нужны известные даты наблюдений и однозначная хронология решений.
Изменение времени редактирования само по себе ничего не отменяет.
Для одной записи проверяется до 48 строк и 12 утверждений.
Формулировки вне поддерживаемых конструкций требуют ручной проверки.

### Обучение на подтверждённых пропусках

Команда ниже сопоставляет локальный отчёт с размеченным набором разработки.
Для запуска из checkout установите `PYTHONPATH` в текущем процессе PowerShell.
По умолчанию команда только показывает число подходящих правил.

```powershell
$env:PYTHONPATH = (Resolve-Path ./src).Path
$lessonArgs = @('--project', 'blackholememory', '--golden', '.runtime/golden.json', '--report', '.runtime/before.json')
python -m blackholememory.retrieval_lessons @lessonArgs
```

После проверки разметки добавьте `--apply`. Обучение допускает только вопросы
без поля `set` или с меткой `dev`, `development`, `train`. Исключаются ошибки
транспорта, резервные ответы, успешные запросы и неоднозначные примеры.
Команда ищет в пропущенном источнике отличительные слова, которых нет
в нерелевантных результатах. Подсказка сохраняет хеши признаков, ссылку
на источник и отпечаток ревизии в локальном каталоге
`.runtime/retrieval-lessons`. Обращайтесь с этим каталогом как с частными
данными. Файл предыдущей версии получает суффикс `.previous.json`.
Для отключения подсказок перенесите активный файл проекта за пределы каталога.

Поиск повторно применяет фильтры SQLite. Смена содержимого или ревизии,
спорная запись и неоднозначность подсказок исключают повышение позиции.
Сигнал `reviewed_relevance` означает проверенную релевантность и сам по себе
не даёт статуса `confident`. Поисковые запросы не меняют обучающие данные.

### Время ответа

В полном ответе поиска этап `contour_timings` в `retrieval.query_plan.stages`
содержит данные `rerank` при включённой модели. Поля `status`, `cached`,
`duration_ms` и `deadline_ms` помогают отличить повторное использование оценки
от тайм-аута. Модель получает до 5,5 секунды в пределах первых 6,5 секунды
поиска. При исчерпании бюджета сохраняется исходное ранжирование. Это
ограничение ожидания модели, общее время HTTP-запроса может быть больше.

### Когда поиск сохраняет слабое совпадение

Если слов запроса в ответе мало, поиск проверяет первый результат отдельно.
Обычно нужны первое место по смысловому сходству, одно из трёх
первых мест по совпадению слов и как минимум два совпавших понятия в одном
фрагменте. Одно из них должно совпасть по словоформе или синониму. Дополнительно
проверяется покрытие фразы, точное составное имя либо отрыв от ближайшего
конкурента. Например, «перезапустить службу» может совпасть с
`service restart`. В ответе появляется `weak` с причиной
`corroborated_paraphrase`. Оценка `confident` по этому сигналу не выставляется.
Для четвёртого и пятого места по совпадению слов нужны три понятия в одном
фрагменте, покрытие от 75%, минимум две разные словоформы или перевода
и оценка от 0,55. Блок синонимов помогает найти запись, но сам по себе
не отменяет отказ.

Для вопросов о скрытии результатов из-за низкой релевантности или уверенности
поиск дополняет текст для векторного поиска терминами об отказе от ответа.
Исходная формулировка остаётся в лексическом поиске и оценке ответа.
Если лидер по совпадению слов входит в первую восьмёрку по смыслу, совпадают
не менее четырёх понятий и есть два перевода или совпадения по словоформе,
такую запись можно вернуть на третью позицию в качестве контекста.

Словарь охватывает ограниченный набор технических терминов RU/EN.
Нормализация не меняет исходный запрос или сохранённый текст. Она не позволяет
подменять номера, идентификаторы и противоположные статусы и не использует
блок дополнительных вопросов. При двух отсутствующих названиях продуктов
в смешанном запросе отдельная проверка может вернуть `missing_named_subjects`.
Это же правило защищает запросы с отсутствующими идентификаторами вида
`ARCHIVE_MODE` или `Service-123`.
Для вопросов о настройке названного ресурса ищется совместное упоминание
продукта и типа ресурса либо настройки. Одного имени в плане работ мало.
До вызова модели поиск проверяет, совпали ли лидеры смыслового и лексического
поиска. При оценке от 0,60 и отрыве от текущей первой записи от 0,05 такой
результат получает первое место. Этот порядок сохраняется при таймауте модели.
Когда модель признаёт два первых результата прямыми ответами и их оценки
отличаются не более чем на 0,5 балла, преимущество получает лидер обоих
каналов. Поиск также может вернуть в тройку один результат из первой
восьмёрки обоих каналов. Он попадает на второе место, только если текущая
вторая запись вне первой восьмёрки в каждом канале. Отклонённые моделью
записи и открытые конфликты в таком отборе не участвуют.

### Прошлое, текущее состояние и причины изменений

Сравните запросы «Как было с Gateway?», «Как стало с Gateway?» и
«Почему изменили Gateway?». Поиск учитывает периоды действия, явно заданное
или импортированное время наблюдения и формулировки в тексте. Время правки
само по себе не датирует событие. Для сравнения версий должны найтись
свидетельства об обеих версиях в одном проекте. Выделите минимум две позиции
при сравнении двух разных источников. Если для сравнения не хватает данных,
в ответе будет `incomplete_comparison`.

При обычном поиске в одном проекте явный вопрос о прошлых решениях может
автоматически подключить историю. Например, «Почему заменили обработчик
очереди?» и «Какой обработчик работает сейчас?» выбирают разные источники.
При автоматическом выборе поле `retrieval.history` содержит `scope=all` и
`inferred=true`. Поиск остаётся в том же проекте, журналы и архив автоматически
не включаются. Для вопросов о решениях записи о них получают приоритет
перед короткими служебными статусами. При явном запросе о телеметрии
этот приоритет отключается. В составном вопросе одного глагола в прошедшем
времени недостаточно для выбора истории. Нужен также явный ориентир,
например «раньше», «в ходе аудита», месяц или год. Поиск также распознаёт
вопросы о количестве и прошедших событиях с указанием этапа или выпуска.
Одного номера версии недостаточно.

Чтобы ограничиться текущими записями, укажите `history_scope=current`
или `include_historical=false`. Явный `history_scope` важнее устаревшего
булева параметра. Для многопроектного поиска и поиска со структурированными
фильтрами времени задавайте область истории явно. Структурированные
`as_of`, `valid_from` и `valid_to` имеют приоритет.
Запрос «по состоянию на 2025-03-01» без времени относится
к концу дня в UTC. Поддерживаются ISO, ДД.ММ.ГГГГ, названия месяцев на русском
и английском, а также версии вида `v1.2` и `1.2.3`. Поле `time_evidence`
показывает основание выбора. Упоминание даты в тексте и дата наблюдения
отмечаются раздельно. Обрабатываются первые 200 кандидатов, до 16 384 символов
на запись и до четырёх временных ориентиров в запросе.

### Несколько вопросов в одном запросе

Для запроса «Как перезапустить службу Atlas и где хранятся журналы Beacon?»
поиск проверяет две части. Поле `answerability.signals.parts` содержит их число
`total`, количество подтверждённых частей `covered`, позиции источников
`positions` с нумерацией от единицы и статус `complete`, `partial`,
`context_only` либо `unsupported`. Значение `null` в списке позиций означает отсутствие
подтверждения на этой странице. Проверяются совпадения понятий и имён
в пределах предложения. Заголовок сам по себе, повтор вопроса и запись,
которую модель оценила только как контекст, не подтверждают часть ответа.
Для вопросов вида «сколько» или «какой лимит» нужен фрагмент со значением.
Сопоставление учитывает известные русские и английские термины. Словарь
и распознавание величин ограничены. Статус описывает покрытие вопроса источниками,
точность формулировки ответа следует проверять по самим записям.

Для длинного вопроса точные идентификаторы, названия и переводы терминов могут указывать
на подходящий источник даже при слабом совпадении остальных слов.
Поле `candidate_positions` показывает такие позиции вместе с уже
подтверждёнными, `located` — сколько частей удалось связать с записями.
Если есть только такие подсказки, статус будет `context_only`.
Это не повышает уверенность и не увеличивает `covered`.
Если `abstain=true` скрыл выдачу, позиции частей сбрасываются. В списке
`weak_matches` остаются только подсказки для дальнейшего поиска.

В `answerability.signals.part_evidence` каждая подтверждённая часть
связана с записью и фрагментом её текста. Номера `part` и `position`
начинаются с единицы. В полной записи проверьте `content[start:end]`
для той же редакции. Границы считаются в кодовых точках Unicode с нуля,
правая граница исключается. В компактном режиме короткая цитата попадает
в `snippet`. При скрытии выдачи координаты удаляются.

Если для запроса нет оценки модели, поиск может пересмотреть отказ
из-за малого совпадения слов. Для этого нужны согласие лексического
и семантического каналов, фрагмент на каждую часть в первых трёх записях
и проверка имён и значений. Максимальный статус такого ответа — `weak`.
Причина `local_assertion` сопровождается массивом `signals.local_evidence`
с такими же границами цитат. Явный отказ модели и конфликт фактов
препятствуют такой замене.

Сопоставление русских и английских терминов учитывает явно указанный
порядок событий, отрицания и состояния проверок. Для отдельных величин
проверяются единицы и принадлежность нужному объекту. Разные единицы
автоматически не пересчитываются. Сложные условия требуют ручной сверки.

Для длинных вопросов с четырьмя и более содержательными понятиями
локальный векторный поиск может запросить до 80 кандидатов. Это расширение
не применяется при заданном `BHM_SEARCH_CANDIDATE_POOL`, явных временных
и типизированных фильтрах или в дополнительных поисках частей. После
проверки через SQLite к исходному списку могут добавиться до четырёх
записей с редкими сочетаниями понятий. Сходные формулировки RU/EN влияют
на выбор записей для проверки. Сами по себе они не подтверждают ответ.

В полном ответе этап `candidate_flow` показывает число прошедших проверку
записей (`authorized`), число уникальных источников (`unique`), размер
списка после отбора (`shortlisted`), после гибридного ранжирования
(`hybrid`) и объединения (`merged`). При расширении через граф или
дополнении из других частей итоговое число может вырасти. У видимых
записей `source_ranks` содержит также позиции `eligible` и `selected`
до и после отбора. Если источник добавился позже, ранней позиции у него нет.

Режим `listwise3` по умолчанию передаёт модели первые 10 кандидатов.
Явный лимит `BHM_LLM_RERANK_TOP_N` сохраняет приоритет. Остальные записи
остаются в выдаче без новой оценки. Для каждого кандидата выбирается непрерывный фрагмент,
близкий к вопросу. Суммарный бюджет блоков записей составляет 11 000
символов. При повторном запросе внешние пробелы не меняют ключ кеша.
Внутренние пробелы, редакции, тексты и порядок кандидатов по-прежнему важны.

При неполном покрытии поиск снижает оценку `confident` до `weak`.
Учитывается до шести частей и до 24 записей. В обычном поиске по одному
проекту сначала проверяются уже найденные записи. Для недостающих частей
поиск параллельно с оценкой основного запроса запускает до двух дополнительных
обращений с теми же фильтрами.
На них отводится до 2,8 секунды в пределах первых 6,5 секунды поиска.
Если одно обращение не уложилось в срок, результат второго сохраняется.
После оценки основного запроса добавляются только недостающие источники.
Оценки подзапросов не переносятся на основной запрос.
Сильный результат по отдельной части может дополнить контекст без
автоматического зачёта этой части. При явном срезе по дате или периоду,
типизированном поиске через SQLite и запросе к нескольким проектам
проверяются уже отобранные записи без дополнительных векторных запросов.
Источники разных проектов не объединяются для подтверждения одного ответа.

Для первых двух частей поиск независимо сравнивает редкие слова и точные
идентификаторы в тексте записей. Отдельный запрос возвращает до восьми
кандидатов. Если модель считает две записи прямыми ответами на разные
части, обе могут остаться в тройке даже при ограничении количества
контрольных точек. Поле `corroborated_clauses` в значении причины решения
обозначает слабое подтверждение по двум разным источникам после низкого
совпадения слов. Оно не отменяет отсутствие запрошенной ревизии или имени.

### Где потерялся источник

В режиме `detail=full` смотрите этапы `retrieval.query_plan.stages`.
У `source_ranks.rows` порядок соответствует записям текущей страницы.
Ранги начинаются с единицы. В `hybrid` указан исходный порядок после
объединения каналов, в `model_input` — порядок до необязательной переоценки,
в `reranked` — после неё, в `filtered` — после ограничений на повторы
и контрольные точки, в `merged` — после добавления отдельных источников.
Модель может обработать только начало списка. Ранг перед переоценкой
сам по себе не доказывает вызов модели. Значение `null` означает, что
на данном этапе источник не найден в пределах окна трассировки.
Для скрытой при отказе страницы ранги не выдаются.

Массив `clauses` соответствует порядку подзапросов в `clause_searches.results`.
Там указаны номер части, состояние и количество результатов. В
`contour_timings.contours` для `rerank` отдельно видны `timed_out` и `failed`.
Причины различают истечение времени, HTTP, транспорт, неверный формат,
обрезанный ответ и несовпадение имени платной модели. Успешный вызов
без прямого ответа можно отличить от ошибки по статусу `completed`
и решению в `answerability`. Диагностика не содержит текста записей.

Для длинных вопросов при слабом совпадении слов поиск проверяет основной
текст трёх первых источников по отдельности. Если одна запись подтверждает
имена и ключевые понятия, результат может получить оценку `weak` с причиной
`supporting_passage_match`. Поле `signals.supporting_candidate_rank` показывает
позицию записи. Открытый конфликт, отсутствующая запрошенная версия и
явное отклонение моделью сохраняют отказ. Если запись лидирует по обоим
каналам, но совпадения слов недостаточно для выдачи, поиск может обратиться
к настроенной модели даже при большом отрыве от второй записи. При отсутствии
модели действуют обычные правила проверки текста. Поиск не принимает отдельные
слова из разных записей за точное совпадение составного имени продукта.

Если в запросе указан день и месяц без года, поиск может сопоставить их
с датой в заголовке отчёта. Нужны однозначная дата в выдаче, точное имя
и совпадения понятий в описании выполненного действия. Сама по себе дата
записи не служит доказательством. Уровень результата ограничен `weak`
с причиной `supporting_dated_assertion`.

Для сравнения размеров компонентов между версиями поиск проверяет номер
в начале описания релиза и измерение рядом с названием компонента.
При недостаточном совпадении слов независимые подтверждения для каждой
версии могут дать `weak` с причиной `release_measurements`. Для вопроса
о числе строк объём в байтах не подходит.

### Автоматическая проверка качества

CI запускает локальные сценарии поиска, включая перефразировки, пропущенную
версию и неполное сравнение. Для контрольных сценариев обязательны правильная
первая позиция, правильные отказы и p95 ниже либо на уровне 100 мс.
Здесь измеряется обработка подготовленных кандидатов без сети и модели.
Проверка сохраняет сводку в журнале запуска и добавляет файл с метриками
в артефакт ревизии. Для локального запуска из корня проекта в PowerShell
используйте установленное окружение проекта.

```powershell
$env:PYTHONPATH = (Resolve-Path ./src).Path
$historyArgs = @('--history-dir', '.runtime/retrieval-history', '--revision', (git rev-parse HEAD))
python -m blackholememory.retrieval_history --offline @historyArgs
```

Для сравнения результатов рабочего API сохраните два отчёта, как описано
выше. Нужны точные ID либо `expect_none`, параметр `--abstain` и
`--limit` не больше 10. Указывайте ревизию, на которой получен второй отчёт.
Если целевой предел задержки известен, добавьте `--max-p95-ms` с числом
миллисекунд.

```powershell
python -m blackholememory.retrieval_history @historyArgs --golden .runtime/golden.json --report .runtime/after.json --baseline .runtime/before.json
```

Каждый запуск с валидными данными добавляет отдельный JSON с агрегатами.
Проверка пересчитывает метрики по возвращённым ID. Ложным отказом считается
пустая выдача при известном ответе, если запрос завершился без ошибки.
Код завершения 0 означает успех, 1 — регрессию или выход за лимит,
2 — некорректные данные или недоступный каталог. Регрессия сохраняется
в истории. При несовпадении корпуса или настроек сравнение отклоняется.

## Offline hybrid retrieval evaluation

`run-bhm-hybrid-retrieval-evaluation.py` is WL-295.3's frozen-fixture gate for
a *possible* project-filtered SQLite FTS5/BM25 candidate lane. It compares the
unchanged current BHM ranker, candidate expansion, and equal-weight RRF. The
SQLite database is `:memory:` and contains only synthetic fixture rows; the
command does not open authoritative SQLite or call Qdrant, Mem0, a model or
the network. It never enables a runtime feature flag.

```powershell
uv run python .\scripts\run-bhm-hybrid-retrieval-evaluation.py `
  --cases 120 `
  --repeats 11 `
  --output .\.runtime\hybrid-retrieval-evaluation\baseline.json
```

Only a measurable `Recall@5` gain, zero project-isolation regression, and an
end-to-end RRF p95 increase of no more than 20% may return
`propose-feature-flag`. Any other result is `defer`: current retrieval remains
the only production path. A passing local fixture gate still requires a
separate feature-flag design, production-like validation and operator review.

## Galaxy controls

Galaxy is a visual read model of active memory records from authoritative
SQLite. Records are ordered by `updated_at` newest first and can be scoped to
one project or all projects. The amount selector provides `50`, `200`, `500`,
`1000`, and `ALL`; `ALL` walks every SQLite page and does not impose a hidden
total-record cap. The status line always discloses the returned and available
memory counts.

The visible sidebar is intentionally limited to visual exploration controls:
project, amount, whole-graph or selected-node focus, hop depth, reload, and fit.
Runtime, MCP, CBM, raw-filter, domain, relation-preset, and layout diagnostics
are not part of the Galaxy navigation. Persisted SQLite memory links are shown
when both endpoints are present in the selected record set. New memory events
refresh the open visualization when the record is not already visible.

The browser UI is launcher-session-bound: start the trusted BHM launcher, which
uses the caller bearer boundary and passes a one-time bootstrap token in the
URL fragment. Bare anonymous browser requests to `/bhm/ui/session/bootstrap`
are rejected even on loopback; do not expose `/` or `/bhm/*` through an
untrusted reverse proxy, and do not treat `X-Forwarded-*` headers as an
authentication signal. A proxy deployment must preserve the loopback boundary
and explicitly authenticate before forwarding requests.

The launcher **Galaxy Viewer** link opens the **Atlas** at `/bhm/galaxy`: one
read-only 3D map of every active memory. Points are placed from their real
embeddings (cosine kNN, a minimum-spanning-tree skeleton and persisted memory
links), grouped around one mother node per project. The layout is built in a
background thread from Qdrant vectors and cached under
`<runtime>/galaxy/atlas-cache.json`; the first build takes a few minutes. The page
exchanges the one-time fragment bootstrap for the same-origin HttpOnly UI session,
reads `GET /bhm/galaxy/atlas` (all-projects operator only), never places the
bootstrap token in a URL, persists it, or writes memory data. The previous Night Sky
viewer stays at `/bhm/galaxy/classic` and opens inside the Atlas **Инструменты**
drawer.

Atlas controls remain visual-only: drag a sphere directly to tug it, then watch
it snap back to its derived territory; drag empty space to pan; use
**Alt-drag** to orbit and the wheel to zoom. Clicking a sphere focuses its
local persisted relations and metadata. The optional **Ambient motion** gives
priority and territory-anchor spheres a restrained breathing cadence; **Pulse**
briefly accents them on demand; **Fit map** restores the bounded overview.
Browser-window resize and **Fullscreen** preserve the same WebGL scene by
resizing its canvas without rebuilding or re-fitting the read model. These
motions never write or infer memory relations.

### Launcher operator tools

Откройте `TOOLS` справа в trusted launcher. Левая навигация остаётся только
инструментами доступа к BHM и Galaxy. Правая панель содержит семь workflows:
integrity audit, verified SQLite backup, offline restore, retention cleanup,
strict index repair, bounded Qdrant projection rebuild и admin snapshot
export/import. Read-only действия выполняются сразу; мутации сначала показывают
preview, затем требуют backup и явное подтверждение. Пути restore/import
ограничены соответствующими `.runtime` каталогами, а admin REST-вызовы требуют
caller token и `BHM_ADMIN_CAPABILITY`.

## MCP

Канонический локальный endpoint:

```text
http://127.0.0.1:8000/mcp
```

Подключайте агента к серверу `bhm` через Streamable HTTP. Для проверки сначала
убедитесь, что `/health/ready` возвращает успешный ответ.

### Portable agent playbook

Для сложной задачи внешний агент начинает с public read-only MCP tool
`bhm_agent_playbook`. Он не требует правки чужого `AGENTS.md` и возвращает
versioned deterministic guidance для `exploration`, `implementation`,
`code_change`, `incident`, `release` или `handoff`.

```text
bhm_agent_playbook(request="code_change:ru")
```

Playbook предлагает только 2–4 относящихся read-only инструмента, а не
обязывает вызывать весь каталог. Он явно фиксирует следующие границы:

- actual native MCP catalog — единственное доказательство tool attach в
  текущем чате; configured registration и REST health этого не доказывают;
- при attached native tools `bhm_health` вызывается один раз первым
  BHM-действием;
- Git, source, tests и canonical docs сильнее stale/incomplete index evidence;
- `bhm_memory_used`, lifecycle/task/slot/memory actions и любая persistent
  операция требуют отдельного Task Brief и явного owner authorization;
- при недоступном MCP агент продолжает по Git/source/tests/docs и не пытается
  самостоятельно менять attach, credentials, config или runtime.

Tool не читает project content, не возвращает secrets или payloads и не пишет
SQLite, Qdrant, runtime либо client files. Его availability в уже запущенном
runtime появляется после обычного управляемого restart/deploy этой версии;
один только REST health не доказывает, что конкретный клиент получил новый
catalog.

### Лимит и очередь сессий

Транспорт держит до 32 одновременно admitted MCP-сессий. Если лимит занят,
новые `initialize` ждут в FIFO-очереди и не создают SDK-сессию заранее. После
`DELETE`, idle expiry или transport loss освобождённый слот получает первый
ожидающий клиент. Состояние доступно в `/bhm/health` в полях
`active_count`, `max_sessions`, `queued_count` и `pending_count`.

Очередь ограничивает только MCP transport lifecycle; она не является очередью
записи памяти и не создаёт записи в BHM сама по себе.

REST/MCP clients should use the shared [BHM error taxonomy](error-taxonomy.md)
instead of parsing free-form error messages.

### Controlled context-tier rollback

Durable tier promotion stays disabled by default. An operator can reverse one
previously applied promotion through `POST /bhm/context-tier-promotion/rollback`
or the admin-only `bhm_context_tier_promotion_rollback` MCP tool. Both require
the candidate's `project`, `candidate_id`, `apply=true`, and an exact matching
`confirmation`, plus the caller credential and `BHM_ADMIN_CAPABILITY`. The
rollback compares the receipt-bound promotion revision and a content-free
aggregate-state digest before writing; a newer revision or same-content owner
metadata change returns stale rather than overwriting it. It writes only the
normal SQLite outbox event for the existing projector—never Mem0/Qdrant
directly. The local CLI has the same project requirement:

```powershell
python scripts/manage-bhm-context-tier-promotion.py rollback `
  --database <disposable-or-authorized-db> --project <project> `
  --candidate-id <candidate-id> --confirmation <candidate-id>
```

### Lifecycle promotion proposals

`BHM_CONTEXT_TIER_LIFECYCLE_PROPOSALS_ENABLED` is off by default. If explicitly
enabled, only `PreCompact` and `SessionEnd` observations that carry exactly one
structured `source_ids`/`memory_ids` reference receive a content-free proposal
receipt. This is not a promotion: it cannot select content, create durable
memory or call Mem0/Qdrant. All other lifecycle phases and missing/ambiguous
sources are ineligible. An operator must still create and revalidate the
ordinary promotion plan, then use the separate capability-gated apply flow.

### Bounded repository indexing

`bhm_index_repository` выполняет не более 666 файлов за один MCP-вызов и
возвращает устойчивый `job_id`, progress и `index_next`. Если `status=running`,
повторите вызов с полями из `index_next`; forced refresh продолжается с
`force_refresh=false`, чтобы не создать новый epoch.
Continuation fields also include `expected_job_id` and `expected_state_digest`; pass them
unchanged so a repository mutation between slices fails closed instead of silently
starting a different job.

Построение code graph намеренно отделено от индексного slice. После
`status=completed` ответ содержит `graph_next` с точным `snapshot_id`.
Передайте этот receipt обратно в `bhm_index_repository`; `graph_only=true`
fail-closed отклонит незавершённый или устаревший snapshot. Быстрый graph build
по-прежнему возвращает готовый graph в том же ответе. Если построение занимает
больше 20 секунд, BHM возвращает `graph_operation.status=running` и `poll_next`;
опрос через `bhm_index_status` показывает `running`, `completed` или `failed`.
Повтор того же `graph_next` дедуплицируется по project/root/snapshot/parser digest
и не запускает второй build. Внутренние operation-specific deadlines остаются
60 секунд для bounded index, 120 секунд для graph и 30 секунд для status/coverage,
но deferred receipt укладывает native MCP-вызов в его 30-секундную границу.

`bhm_index_status` и `bhm_check_index_coverage` используют быстрый schema probe и
пятисекундный repository probe. При временной занятости SQLite или превышении
probe budget они возвращают явный `freshness_status` и `retryable=true`, а не
маскируют состояние общим upstream timeout.

## Принцип безопасности

Операции изменения кода и данных proposal-only по умолчанию. Деструктивные
операции требуют явного действия оператора; локальные credentials, базы,
runtime logs и raw payload не являются частью public repository.
