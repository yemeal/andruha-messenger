# Межсервисные контракты Andruha

В этом каталоге лежат JSON Schema Draft 2020-12 и [проверяемые примеры](examples/) для Kafka и внутреннего HTTP API Identity. Сервисы поддерживают свои DTO и проверяют их совместимость со схемами.

## HTTP

| API | Схемы и описание |
| --- | --- |
| Проверка доступности аккаунтов из Messages | [Запрос](identity/http/accounts-lookup-request.v1.schema.json) · [Ответ](identity/http/accounts-lookup-response.v1.schema.json) · [Протокол](../docs/contracts/identity-internal-accounts-v1.md) |
| Публичный API переписки | [Messages HTTP v1](../docs/contracts/messages-http-v1.md) |

## Kafka

| Топик | Ключ | Путь записи |
| --- | --- | --- |
| `identity.events.v1` | `userId` | Identity relay публикует событие завершённой регистрации |
| `messaging.commands.v1` | `dialogId` | WebSocket Gateway публикует команду, Messages обрабатывает |
| `messaging.events.v1` | `targetUserId` | Messages outbox публикует событие, WebSocket Dispatcher доставляет адресату |
| `<topic>.dlq` | Ключ исходной записи | Обработчик сохраняет запись для разбора и повторной обработки |

| Контракт | Назначение |
| --- | --- |
| [`identity.user_registered.v1`](identity/events/user-registered.v1.schema.json) | Факт завершённой регистрации после создания профиля по внутреннему HTTP API |
| [`message.send.v1`](messaging/commands/message-send.v1.schema.json) | Отправка сообщения с идентификатором идемпотентности `clientMessageId` |
| [`receipt.advance.v1`](messaging/commands/receipt-advance.v1.schema.json) | Продвижение границы доставки или прочтения до `throughMessageId` |
| [`message.persisted.v1`](messaging/events/message-persisted.v1.schema.json) · [`message.rejected.v1`](messaging/events/message-rejected.v1.schema.json) | Результат отправки для автора |
| [`message.created.v1`](messaging/events/message-created.v1.schema.json) | Сохранённое входящее сообщение |
| [`message.edited.v1`](messaging/events/message-edited.v1.schema.json) · [`message.deleted.v1`](messaging/events/message-deleted.v1.schema.json) | Сигналы об изменении сообщения. Текущий снимок доступен через авторизованный HTTP API |
| [`receipt.watermark_advanced.v1`](messaging/events/receipt-watermark-advanced.v1.schema.json) · [`receipt.watermark_advanced.v2`](messaging/events/receipt-watermark-advanced.v2.schema.json) | Изменение границ доставки и прочтения. Для Group версия относится к паре `(dialogId, readerId)` |
| [`group.lifecycle.v1`](messaging/events/group-lifecycle.v1.schema.json) | Изменение состава или метаданных группы. Dispatcher передаёт `sync.required.v1` |

Ключ Kafka направляет записи одного диалога или пользователя в одну партицию соответствующего топика. При публикации команды шлюз берёт `payload.userId` из проверенного JWT. Для восстановления истории и сверки версий клиент использует [HTTP sync](../docs/contracts/messages-http-v1.md).

## Конверты и версии

- [Конверт команды](envelope/command-envelope.v1.schema.json) · [Пример отправки](examples/messaging/message-send.v1/valid/message-send.json)
- [Конверт события](envelope/event-envelope.v1.schema.json) · [Пример завершённой регистрации](examples/identity/user-registered.v1/valid/user-registered.json)
- [Конверт DLQ](envelope/dlq-envelope.v1.schema.json) · [Пример записи](examples/envelope/dlq-envelope.v1/valid/dlq-envelope.json)

В JSON используются имена полей `camelCase`. Закрытые схемы отклоняют дополнительные свойства. Суффикс типа `.v1`, `.v2` задаёт версию контракта. Несовместимое изменение оформляется новой версией. При повторе сохраняются `commandId` или `eventId`. Событие от команды наследует `correlationId` и использует `commandId` в `causationId`. DLQ хранит исходные байты отдельно от диагностических полей.

## Проверка

Из корня Andruha выполните команду с установленным `uv`.

```bash
uv run --no-project --python 3.12 --with-requirements contracts/requirements-dev.txt python -m unittest discover -s contracts/tests -v
```

Набор проверяет схемы и их ссылки, допустимые и недопустимые примеры. При изменении схемы обновите примеры и проверки producer и consumer. [Общий workflow](../.github/workflows/integration.yml) запускает contract-тесты до сборки образов.
