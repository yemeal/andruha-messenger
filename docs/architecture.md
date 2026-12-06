# Архитектура Andruha

Andruha — мессенджер с отдельными сервисами для учётных записей, профилей, переписки и WebSocket-соединений. Корневой репозиторий фиксирует версии компонентов в [Git-субмодулях](../.gitmodules) и объединяет их в [Docker Compose](../docker-compose.yml).

## Публичные точки входа

```mermaid
flowchart LR
    Web["Vue-клиент"] --> Edge["API Gateway · NGINX"]
    Edge -->|HTTP| Identity["Identity"]
    Edge -->|HTTP| Profile["User Profile"]
    Edge -->|HTTP| Messages["Messages & Dialogues"]
    Edge -->|WebSocket| WS["WebSocket Gateway"]
    Identity -->|создание профиля| Profile
    Messages -->|проверка аккаунта| Identity
    Messages -->|карточки участников| Profile
```

| Маршрут Gateway | Владелец | Что обслуживает |
| --- | --- | --- |
| `/api/v1/auth/*` | Identity Service | Регистрация, вход, выход, токены и сессии |
| `/api/v1/profiles`, `/api/v1/profiles/*`, `/api/v1/settings/*` | User Profile Service | Профиль, его видимость, поиск пользователей и настройки |
| `/api/v1/dialogues/*`, `/api/v1/messages/*` | Messages & Dialogues Service | Direct, «Избранное», группы, сообщения, квитанции и журнал изменений |
| `/ws` | WebSocket Gateway Service | Соединения браузеров и обмен командами и событиями в реальном времени |
| `/api/v1/objects/*` | Object Storage Service | Зарезервированный маршрут для медиа. Текущая реализация сервиса предоставляет health-эндпоинты |

NGINX выбирает сервис по маршруту и передаёт запрос. Доступ к данным проверяет сервис-владелец. Список маршрутов задан в [nginx.conf](https://github.com/yemeal/andruha-api-gateway/blob/main/nginx.conf).

## Регистрация и переписка

- **Регистрация.** Identity по внутреннему HTTP API создаёт профиль и настройки в User Profile. После подтверждения сохраняет завершённую регистрацию и запись для асинхронной публикации. Identity relay отправляет событие в Kafka.
- **HTTP.** Messages обрабатывает команды переписки, сохраняет состояние в Cassandra и отдаёт историю и изменения. Клиент возобновляет синхронизацию с последнего HTTP-курсора через `GET /api/v1/dialogues/sync`.
- **WebSocket с включённым realtime.** Шлюз принимает команду от подключённого пользователя и публикует её в Kafka. `command.accepted.v1` означает, что брокер принял команду. Результат сохранения или бизнес-отказ формирует Messages. Его outbox передаёт события в Kafka, а Dispatcher через Valkey доставляет их на узлы WebSocket Gateway. После разрыва клиент дочитывает изменения через HTTP sync.

## Хранилища и контракты

У Identity и User Profile отдельные базы PostgreSQL. Cassandra хранит данные переписки, историю, журнал изменений и outbox Messages. Valkey используется для краткоживущего состояния и межузловой рассылки WebSocket. Kafka связывает фоновые роли. Подробности и переходы к миграциям собраны в [карте БД](database-interactions.md).

| Что проверить | Источник |
| --- | --- |
| Доступность API, маршруты, версии представлений и sync | [Messages HTTP v1](contracts/messages-http-v1.md) |
| Проверка аккаунтов при работе с диалогами | [Внутренний HTTP API Identity](contracts/identity-internal-accounts-v1.md) |
| Типы Kafka-команд и событий, схемы и примеры | [Межсервисные контракты](../contracts/README.md) |
| Рабочие и изолированные Compose-стенды | [Локальная разработка](local-development.md) · [Сквозные сценарии](../scripts/e2e/README.md) |
