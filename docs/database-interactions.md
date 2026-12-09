# Взаимодействие с БД

| Сервис | Данные и механизм доступа | Миграции и настройки |
| --- | --- | --- |
| Identity | Учётные записи, сессии, операции регистрации и outbox в собственном PostgreSQL. Async SQLAlchemy и asyncpg. Valkey используется для кеша идемпотентности | Alembic через async engine и `run_sync`. [README Identity](https://github.com/yemeal/andruha-identity-service) |
| User Profile | Профили, настройки и идемпотентные записи в собственном PostgreSQL. Async SQLAlchemy и asyncpg. Valkey используется для координации повторов | Alembic через async engine и `run_sync`. [Справка PostgreSQL](https://github.com/yemeal/andruha-user-profile-service/blob/main/docs/postgres-infrastructure.md) |
| Messages | Диалоги, группы, сообщения, квитанции, история, список, sync, исходы Kafka-команд и outbox в Cassandra | Асинхронный runner и миграции CQL в формате cql-track, V001–V009. [Справка Cassandra](https://github.com/yemeal/andruha-messages-dialogues-service/blob/main/docs/database-interactions.md) |
| WebSocket Gateway | Valkey координирует соединения и рассылку событий между узлами | [Справка по realtime](https://github.com/yemeal/andruha-websocket-gateway-service/blob/main/docs/realtime.md) |

Messages определяет доступность аккаунта при создании чата и добавлении участника через [внутренний HTTP API Identity](contracts/identity-internal-accounts-v1.md). Обычные операции переписки используют действующий JWT. Для карточек участников группы Messages обращается к User Profile от имени читателя. При недоступности Profile карточка содержит ID участников.

В Messages обращения CQL в прикладном коде и миграциях идут через асинхронный API драйвера. Ограниченный executor выполняет подключение и закрытие сессии Cassandra. Справка Cassandra описывает таблицы, consistency и LWT, таймауты, неоднозначный исход записи, paging, блокировку миграций и `--resume`.

Readiness Profile проверяет подключение и схему PostgreSQL. Readiness HTTP-роли Messages проверяет Cassandra и схему. При отключении Cassandra liveness Messages продолжает отвечать 200, а readiness и операции чтения возвращают 503. В групповой переписке Messages сохраняет список получателей и прогресс записи outbox. Worker продолжает обработку с сохранённой позиции после перезапуска.

Результаты проверок находятся в [истории проекта](history.md#аудиты-и-результаты).
