# Инструкция: Восстановление очереди проекции BHM

## 1. Что я вижу
- Плашка **BHM SLO** краснеет и переходит в статус `BREACHED`.
- Плитка **Projection P/F** показывает `0 / N` (ожидает / упало, например `0 / 11`).
- При наведении мыши на **BHM SLO** подсказка (tooltip) выводит список упавших проверок (`projection_failed_within_budget`) и строку: `Fix: Tools -> Maintenance -> Requeue dead letters`.

## 2. Что это значит простыми словами
События синхронизации памяти не смогли записаться в векторный индекс Qdrant и перешли в статус сбоя (`dead_letter`).
Временные сбои (Qdrant, сеть, таймаут, HTTP 5xx) sidecar проекции автоматически возвращает сам (до 2 раз на событие, не чаще раза в 5 минут при здоровом Qdrant; флаг `BHM_PROJECTION_AUTO_REQUEUE=0` отключает автовозврат). Постоянные ошибки остаются в `dead_letter` — это сигнал человеку.
Дрейф источника поколения (`binding_source_drift`) больше не блокирует проекцию: маршрут остаётся открытым со статусом `binding_active_source_drift`, в статусе оператора `source_drift=true` (это предупреждение, а не авария).

Старые terminal failures остаются в SQLite для аудита и после
`BHM_PROJECTION_FAILURE_GRACE_SECONDS` перестают блокировать active SLO. В
ответе `/bhm/health/slo` они отражаются в `warnings` с кодом
`historical_projection_dead_letters`. Это documented WARN, а не удаление
истории. Новые `failed` и свежие `dead_letter` продолжают блокировать SLO.

## 3. Что делать по шагам (на дашборде)
1. **Навести на плашку BHM SLO**: убедиться, что среди упавших проверок есть `projection_failed_within_budget`.
2. **Открыть действие**: нажать **Tools** -> **Maintenance** -> **Requeue dead letters**.
3. **Прочитать предпросмотр**: проверить число записей (`dead_letter_count`), `event_digest` и группировку по `last_error`.
4. **Проверить vector space**: для mixed vector spaces выбирать только подтверждённые event IDs. Один запуск не должен переносить весь dead-letter queue вслепую.
5. **Подтвердить**: если причин из раздела 5 нет, нажать кнопку подтверждения. Система автоматически создаст бэкап SQLite и вернёт записи в очередь (`pending`).

## 4. Как понять, что починилось
- Плитка **Projection P/F** показывает `0 / 0` (нет ожидающих и упавших).
- Плашка **BHM SLO** снова зелёная со статусом **HEALTHY**.

## 5. Когда НЕ нажимать Requeue и звать разработчика
- Если в предпросмотре в `last_error` указаны `binding_*`, ошибки `vector`/размерности или неизвестные ошибки.
- Если после возврата в очередь записи снова упали в сбой (плитка вернулась в `0 / N`).

## 6. Для разработчика (CLI)
Команды выполняются через `.venv` репозитория:
- Read-only проверка базы SQLite (строго с параметром `mode=ro`):
  ```sql
  SELECT status, count(*) FROM memory_outbox GROUP BY 1;
  ```
- Предпросмотр (dry-run) и возврат событий:
  ```bash
  python scripts/requeue-bhm-dead-letters.py
  python scripts/requeue-bhm-dead-letters.py --apply --backup-root .runtime/backups/requeue
  # bounded allowlist, повторить --event-id для каждого проверенного события
  python scripts/requeue-bhm-dead-letters.py --event-id <event-id>
  python scripts/requeue-bhm-dead-letters.py --event-id <event-id> --apply --backup-root .runtime/backups/requeue
  ```
- Проверка статуса проекции и SLO:
  ```powershell
  scripts/bhm-projection-operator.ps1 -Action status
  ```
