# Диагностика

1. Проверьте readiness:

   ```powershell
   Invoke-WebRequest http://127.0.0.1:8000/health/ready
   ```

2. Если endpoint недоступен, запустите authoritative launcher из
   `scripts/start-bhm-authoritative.ps1` и проверьте Docker Desktop/Qdrant.
3. Если MCP не подключается, проверьте адрес `http://127.0.0.1:8000/mcp` и
   имя сервера `bhm`.
4. Оставляйте журналы и диагностические отчёты вне Git.

## Запуск и журналы в Windows

При обычном запуске `scripts/start-bhm-workspace.ps1` ждёт готовности API
и передаёт код завершения штатного скрипта. С `-NoWait` он возвращает
управление после запуска фоновой оболочки. Для подтверждения готовности
проверьте `/health/ready`. Ошибки фонового запуска смотрите в
`.runtime/bootstrap/bhm-stderr.log`.

В каталоге `.runtime/bootstrap/` вывод API сохраняется в
`authoritative-service-stdout.log` и `authoritative-service-stderr.log`.
У sidecar отдельные пары файлов для запуска (`projection-sidecar.launcher.*`),
оболочки (`projection-sidecar.runner.*`) и обработчика очереди
(`projection-sidecar.stdout.log`, `projection-sidecar.stderr.log`).
При следующем старте оболочки журнал от 5 МиБ переносится в файл с суффиксом
`.1`. В течение долгого сеанса журнал может превысить этот размер.
Сопоставляйте время отказа с `.runtime/logs/launcher/unified-launcher.log`.
Принудительное завершение процесса может не оставить traceback.

## Проверка локальных сборок

Скрипты подготовки и проверки пакета публикации, а также
`validate-bhm-release-postinstall.ps1 -RequireTrust` требуют
`-ExpectedSourceRevision`. Передайте полный 40-значный Git SHA из
независимой записи о сборке. Совпадение номера версии не подтверждает SHA.
Для проверки обновления и отката укажите `-FromArchive` и `-ToArchive`,
при необходимости задайте `-ExpectedFromVersion` и `-ExpectedToVersion`.
Проверка сравнивает содержимое временной установки до обновления и после отката.

Генератор плагина и проверка расхождений читают пути из
`config/plugin-source.json`. Проверьте их через
`build-bhm-plugin-bundle.ps1 -Target all -DryRun -AsJson`. Для генератора,
проверок расхождений, portable, postinstall, upgrade/rollback, Streamable HTTP
и оператора проекций `-AsJson` выдаёт одну строку JSON, а обычный режим
сохраняет форматированный JSON.

## Qdrant или Docker временно недоступен

Канонический SQLite-authoritative launcher сначала поднимает BHM core, затем
восстанавливает Qdrant projection. Поэтому `/health/ready` остаётся `ready`,
если SQLite исправна, а защищённые `/bhm/health` и `/bhm/health/slo` показывают
`degraded`/`breached` до возвращения projection. Сообщение
`remote_qdrant_required_but_unavailable` само по себе не доказывает crash
Qdrant: часто первым недоступен Docker Desktop/WSL engine.

Повторный безопасный запуск:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-bhm-authoritative.ps1
```

`start-qdrant.ps1` ограниченно запускает Docker Desktop, выполняет Compose и
ждёт HTTP `/healthz`. Он не вызывает `wsl --shutdown` и не перезапускает
исправный BHM API. Для специального строгого профиля установите
`BHM_QDRANT_REQUIRED_FOR_CORE=true`; тогда startup/readiness остаются
fail-closed. `Invalid Origin header` для неизвестного origin и Windows
`ConnectionResetError 10054` от закрывшего соединение клиента сами по себе не
означают завершение API.

Если bounded recovery не помог, используйте отдельную лестницу восстановления:

```powershell
# Только диагностика и план, без остановки Docker/WSL
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\recover-qdrant.ps1 -WhatIf

# Явно разрешённый оператором жёсткий локальный fallback
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\recover-qdrant.ps1 -Force
```

`-Force` останавливает Docker service/Desktop, завершает backend-процессы,
выполняет `wsl --shutdown`, поднимает Docker заново и повторяет Compose и
`/healthz`. Скрипт пишет локальный redacted receipt, не делает `docker system
prune`, не удаляет volumes/SQLite и оставляет API в SQLite-authoritative
degraded режиме, если Qdrant так и не восстановился.

## `bhm_index_repository` возвращает timeout

Не запускайте повторную force-refresh индексацию вслепую. Сначала вызовите
`bhm_index_status`: завершённый snapshot мог быть опубликован уже после старого
client timeout. В актуальном контракте индекс выполняется bounded slices по 666
файлов и возвращает `index_next`; code graph строится отдельным `graph_next`
только для завершённого snapshot. Если `index_next` присутствует, продолжайте
именно этим receipt — он сохраняет project/root и сбрасывает `force_refresh`,
не создавая дублирующий epoch. Receipt также фиксирует `expected_job_id` и
`expected_state_digest`; если дерево изменилось между срезами, BHM отклонит
продолжение и потребует начать новый индексный epoch.

Если `graph_next` возвращает `graph_operation.status=running`, не запускайте
параллельный build. Передайте `poll_next` в `bhm_index_status`; повторный
`graph_next` безопасен и вернёт тот же `operation_id`. Состояния
`freshness_status=probe_timeout` и `freshness_status=sqlite_busy` означают
временную деградацию read probe: повторите status/coverage после `Retry-After`,
не создавая новый force-refresh epoch.

## Launcher без GUI-зависимостей

Launcher можно безопасно проверить в headless-среде без запуска окна:

```powershell
uv run python scripts\bhm_launcher.py --check-dependencies
```

Команда завершится с кодом `0`, если PyQt6 доступен, и с кодом `1` с
понятной диагностикой, если он отсутствует. Импорт `bhm_launcher` не читает
stdin и не устанавливает пакеты автоматически. Если GUI действительно нужен,
установите зависимость вручную:

```powershell
python -m pip install PyQt6
```

Если проблема воспроизводится после чистой установки, приложите версию,
команду запуска и обезличенный ответ readiness; секреты и полные payload не
прикладывайте.

## Health endpoints и диагностические данные

Анонимный health-контракт намеренно минимален:

- `/health/live` — процесс отвечает;
- `/health/ready` — возвращает только `ok` и `status` (`ready` или
  `not_ready`).

Внутренние сведения о хранилищах, Qdrant, очередях, MCP-сессиях и SLO закрыты
caller authentication. Для их получения используйте bearer credential,
который выдаёт локальный launcher:

- `/health/dependencies`;
- `/health/cutover`;
- `/bhm/health`;
- `/bhm/health/slo`.

Ответ `401 caller_auth_required` на эти маршруты без credential означает
штатную границу раскрытия данных, а не неисправность runtime. Для обычной
проверки запуска достаточно `/health/ready`.
## Ошибки memory refinery

- `refinery plan digest mismatch`: plan или переданный digest не совпадает с
  исходным артефактом. Не редактируйте plan; выполните новый rehearsal.
- `authoritative records changed after the refinery plan was created`: SQLite
  изменилась после планирования. Сохраните старый rollback backup, удалите из
  рабочего flow устаревшую working copy и выполните новый rehearsal.
- `rollback backup digest mismatch`: остановитесь и не выполняйте live apply.
  Сохраните артефакты и определите процесс, изменивший sealed backup.
- Ошибка restore-probe или integrity: остановитесь до live apply. Успешный
  rehearsal требует `quick_check=ok`, ноль foreign-key errors, неизменный
  SHA-256 backup и совпадающие logical fingerprints.
- `atomic refinery apply failed: MemoryRevisionConflict`: authoritative
  snapshot изменился после plan/rehearsal. Не повторяйте старый plan; создайте
  новый immutable rehearsal.
- `atomic refinery apply failed: MemoryRepositoryIntegrityError`: обнаружена
  project alias collision в `upsert_key` или link identity. Не объединяйте
  записи автоматически; вынесите конфликт в reviewed data-quality gate.

После успешной live-нормализации `projection_pending > 0` ожидаем: каждая
изменённая memory создаёт transactional outbox event. Дождитесь drain через
launcher-managed projection sidecar, затем выполняйте Qdrant reconciliation до
canonical `upsert=0`, `delete=0`. `review=0` обязателен только когда нет
классифицированных alias-orphan points; их удаление остаётся отдельным reviewed
gate. Refinery не запускает `VACUUM`, не удаляет historical graph snapshots и
alias orphans.

## Ошибки SQLite retention

- `plan digest mismatch`: база или policy изменились после dry-run. Не
  повторяйте старый apply; создайте новый plan.
- `active_build`: выполняется repository index или строится graph. Дождитесь
  terminal state и повторите dry-run.
- `live retention requires ... listener ... stopped`: API всё ещё владеет
  authoritative SQLite. Остановите API и projection sidecar.
- `insufficient ... free space`: для backup или `VACUUM` недостаточно места;
  не обходите gate удалением rollback evidence.
- `compaction_failed` после `retention_committed=true`: логическое удаление уже
  завершено, но файл не сжат. База может оставаться рабочей; проверьте receipt и
  не повторяйте старый digest.

Полный operator flow: [SQLite retention](sqlite-retention.md).

## Ошибки data hygiene

- `policy`/allowlist error: не заменяйте точный project ID wildcard-правилом.
  Сверьте ID с reviewed policy.
- `existing full backup` error: операция не создаёт второй полный backup.
  Передайте существующий SQLite backup, прошедший integrity и digest checks.
- `plan digest` или `as_of` mismatch: authoritative snapshot или параметры
  изменились. Старый plan не переиспользуйте; начните с нового `plan`.
- `offline`/listener error: API или projection sidecar ещё может писать SQLite.
  Остановите оба процесса и повторите фазу; Qdrant и LLM останавливать не надо.
- `projection absence` error: не переходите к purge. Drain-ните outbox до нуля,
  устраните failed/dead-letter events и пересоздайте reviewed absence report.
- `rollback package` error: не создавайте package поверх существующего и не
  переносите его за пределы `.runtime/data-hygiene/`.

Data hygiene не запускает `VACUUM`. Размер SQLite-файла может не уменьшиться
после purge; это ожидаемо. Отдельная compaction относится к reviewed
[SQLite retention](sqlite-retention.md) flow.

## Почему поиск BHM показывает weak

Оценка относится к ответу на запрос. Первое место в выдаче само по себе
не гарантирует, что запись отвечает на вопрос. В `answerability.signals`
поле `top_lexical_overlap` показывает долю значимых слов в первой записи,
а `lexical_overlap` учитывает первые три. Числа и идентификаторы учитываются
целиком. Если ни один результат не содержит запрошенный смешанный
шестнадцатеричный идентификатор ревизии длиной 7–40 символов, причина
`revision_not_found` при `abstain=true` оставит список ответов пустым.
Дописанный блок `Вопросы:` не служит доказательством совпадения.

Если запрос содержит одну ревизию, запись со всеми значимыми словами
и точной ревизией получает приоритет до разбивки на страницы. Это работает
и без модели. Приоритет сам по себе не повышает уровень уверенности.

Для `exact_identifier_consensus` первая запись должна содержать все слова
запроса и буквенно-цифровой идентификатор длиной от шести символов. Оба
поисковых канала должны поставить её первой. Нужна оценка этой же записи
от 9 до 10 при включённом и пройденном пороге LLM. Более строгий порог
`BHM_ANSWERABILITY_CONFIDENT_SCORE` выше 0.6 отключает это исключение.

SQLite определяет актуальное содержимое до удаления дублей и ранжирования.
При обычном поиске записи с явным периодом действия видны с начала периода
до его окончания, исключая правую границу. Для исторического поиска укажите
`as_of` или `history_scope=all`. Отозванная запись не возвращается даже с
`include_archived=true`. Если в SQLite есть открытый конфликт, выдача
помечает запись полем `open_temporal_conflict` и ограничивает уверенность
уровнем `weak`. Содержимое конфликтного отчёта в результат не включается.

При медленной модели поиск оставляет последнюю пятую часть внутреннего
HTTP-таймаута для формирования и передачи результата. При исчерпании
бюджета дополнительной оценки возвращается исходный порядок кандидатов
без частичных баллов модели. В журнале фиксируется причина без текста запроса.
