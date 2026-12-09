<div align="center">

# Andruha Messenger

Веб-мессенджер с отдельными сервисами для учётных записей, профилей, переписки и WebSocket-соединений.

[![Integration](https://github.com/yemeal/andruha-messenger/actions/workflows/integration.yml/badge.svg)](https://github.com/yemeal/andruha-messenger/actions/workflows/integration.yml)
![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![Rust](https://img.shields.io/badge/Rust-181717?logo=rust&logoColor=white)
![Vue 3](https://img.shields.io/badge/Vue-3-35495E?logo=vuedotjs)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

[Быстрый запуск](docs/local-development.md) · [Сервисы](docs/README.md#сервисы) · [Документация](docs/README.md)

</div>

---

## О проекте

В Andruha есть личные диалоги, «Избранное» и групповые чаты. Веб-клиент обращается к API через NGINX. Сервисы владеют собственными данными и могут развёртываться независимо. Подробности о маршрутах, хранилищах и доставке сообщений описаны в [архитектуре](docs/architecture.md).

Корневой репозиторий фиксирует совместимые версии компонентов через Git-субмодули. Backend находится в `services/backend/`, Vue-клиент — в `services/frontend/`. Здесь же находятся [Docker Compose](docker-compose.yml), [межсервисные контракты](contracts/README.md) и [сквозные проверки](scripts/e2e/README.md).

## Быстрый запуск

[Руководство по локальной разработке](docs/local-development.md) ведёт от клонирования с субмодулями и подготовки ключей до запуска backend и входа в веб-клиент. Для работы над одним компонентом откройте его [README в каталоге сервисов](docs/README.md#сервисы).
