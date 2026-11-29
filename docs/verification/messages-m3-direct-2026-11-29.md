# М3. Подтверждение доставки и прочтения в Direct

Повторная проверка и реализация Group описаны в [итогах М3](messages-m3-2026-11-29.md).

Проверки выполнены в Messages на ветке `feat/messages-m3-receipts` поверх
`69314c3` с Python 3.14.0 и изолированной Cassandra 5.0.8. Образ Cassandra
`cassandra:5.0.8-bookworm`, локальный image ID `259578bbeac3`. Тесты создали
временные keyspaces и применили V001–V006. Direct ACK использует эту схему.

## HTTP, Cassandra и outbox

| Тест | Наблюдаемый результат |
|---|---|
| `test_direct_receipt_access.py` | ACK своего сообщения и ACK в Saved получили 403. Постороннему пользователю выдаётся одинаковый 404 для скрытого и отсутствующего диалога. `READ` от получателя сохраняет обе границы. |
| `test_direct_receipt_recovery.py` | Потерян ответ записи outbox. Новый runtime завершил проекцию, повтор ACK вернул сохранённое состояние, в outbox получено одно событие для автора. |
| `test_direct_receipt_sync.py` | По сохранённому курсору автор получил две версии. `READ` на позиции 1 сохранил `DELIVERED` до позиции 2. Запоздалый ACK сохранил версию. Старый sync продвинул курсор через оба скрытых события. |

Новые сценарии используют ASGI и реальную Cassandra с подстановкой actor на
границе FastAPI. Базовый `test_http_messages.py` отдельно прошёл с настоящей
проверкой JWT. OpenAPI содержит маршрут ACK и параметр `receiptView`.

## Команды и результаты

Команды запускались из каталога Messages. `MESSAGES_TEST_CASSANDRA_HOST` и
`MESSAGES_TEST_CASSANDRA_PORT` указывали на изолированный контейнер.

```powershell
$m3Checks = @(
    'tests/integration/cassandra/test_direct_receipt_access.py'
    'tests/integration/cassandra/test_direct_receipt_recovery.py'
    'tests/integration/cassandra/test_direct_receipt_sync.py'
    'tests/integration/cassandra/test_http_messages.py'
    'tests/integration/cassandra/test_messages.py'
    'tests/integration/cassandra/test_outbox_claims.py'
    'tests/integration/cassandra/test_http_message_change_recovery.py'
    'tests/integration/cassandra/test_group_change_fanout_progress.py'
    'tests/integration/test_http_bootstrap.py'
)
rtk proxy uv run --offline --no-sync --no-cache pytest @m3Checks -q --tb=short
rtk proxy uv run --offline --no-sync --no-cache pytest tests/unit -q --tb=short
rtk proxy uv run --offline --no-sync --no-cache pytest tests/integration -q -x --tb=short
rtk proxy uv run --offline --no-sync --no-cache python -m unittest discover -s ../../contracts/tests -v
rtk proxy uv run --offline --no-sync --no-cache pytest -c pyproject.toml ../../contracts/integration -q --tb=short
```

- Интеграционная выборка и HTTP bootstrap дали 16 проходов и одно падение.
  `test_http_message_change_recovery.py` ожидает короткий tombstone в GET
  по умолчанию. Сервис возвращает полное представление v1. Это расхождение
  было зафиксировано в M2. [Отчёт M1/M2](messages-m1-m2-repair-2026-11-29.md)
- Unit дал 538 проходов и одно падение. `test_leave_group_success` ожидает
  состав группы, текущий обработчик Leave возвращает `None`.
- Общий интеграционный прогон с `-x` дал 23 прохода. Первое падение в
  `test_group_archive.py` связано с удалённым параметром `archive_when_full`.
- Контракты прошли 4 проверки JSON Schema и 18 проверок сериализации.
  Ruff, форматирование исходников, `ty --error-on-warning` и `uv lock --check`
  прошли.

Временный контейнер Cassandra остановлен. Docker удалил его с `--rm`.

## Открытые проверки

Тест `test_http_direct_receipts.py` остановился на 500 при создании Direct.
Его заглушке Identity нужен `require_registered`. Форматирование двух новых
тестовых файлов и правка заглушки требуют согласования по `AGENTS.md` Messages.

Сетевой E2E через Gateway не запускался. Групповые ACK, рассылка по авторам,
readers с курсором и вычисление статусов на странице истории остаются в AC-08.
