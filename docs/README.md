# Документация Andruha

## Начало работы

| Задача | Документ |
| --- | --- |
| Запустить мессенджер с нуля | [Локальная разработка](local-development.md) |
| Понять, как связаны компоненты | [Архитектура и публичные маршруты](architecture.md) |
| Воспроизвести ошибки CI или запустить проверки | [CI и диагностика](ci-cd-runbook.md) · [Сквозные сценарии](../scripts/e2e/README.md) |

## Сервисы

README каждого компонента описывает его назначение, настройку, запуск и проверки. В общем checkout используйте указанный каталог, а при отдельном клонировании — корень репозитория компонента.

| Компонент | Ответственность | Каталог в Andruha |
| --- | --- | --- |
| [API Gateway](https://github.com/yemeal/andruha-api-gateway) | Внешний вход для HTTP и WebSocket | `services/backend/api-gateway` |
| [Identity Service](https://github.com/yemeal/andruha-identity-service) | Учётные записи, аутентификация, токены и сессии | `services/backend/identity-service` |
| [User Profile Service](https://github.com/yemeal/andruha-user-profile-service) | Профили, поиск пользователей, приватность и настройки | `services/backend/user-profile-service` |
| [Messages & Dialogues Service](https://github.com/yemeal/andruha-messages-dialogues-service) | Диалоги, группы, сообщения, квитанции и синхронизация | `services/backend/messages-dialogues-service` |
| [WebSocket Gateway Service](https://github.com/yemeal/andruha-websocket-gateway-service) | Соединения пользователей, приём команд и доставка событий | `services/backend/websocket-gateway-service` |
| [Object Storage Service](https://github.com/yemeal/andruha-object-storage-service) | Каркас сервиса для загрузки и выдачи медиа | `services/backend/object-storage-service` |
| [Веб-клиент Andruha](https://github.com/yemeal/andruha-frontend) | Вход, чаты, профили и настройки в браузере | `services/frontend` |

## Контракты и данные

- [Messages HTTP v1](contracts/messages-http-v1.md) — диалоги, сообщения, квитанции и sync.
- [Внутренний HTTP API Identity](contracts/identity-internal-accounts-v1.md) — проверка регистрации аккаунтов.
- [Межсервисные схемы и примеры](../contracts/README.md) — команды, события, конверты и проверка совместимости.
- [Взаимодействие с БД](database-interactions.md) — владельцы данных, подключения и миграции.

## Поддержка проекта

- [Команды Codex для сервисов](codex-environment.md)
- [Правила для агентов](agent-guidelines/README.md)
- [История проектирования и проверок](history.md)
