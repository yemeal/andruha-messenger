# Команды Codex для сервисов

[Скрипт `codex-service.py`](../scripts/codex-service.py) запускает проверки из каталога выбранного сервиса и возвращает код завершения. Выполняйте команды из корня Andruha.

## Python

Пример для User Profile. Те же действия доступны для Identity, Messages и Object Storage.

```powershell
python scripts/codex-service.py user-profile-service setup
python scripts/codex-service.py user-profile-service check-tools
python scripts/codex-service.py user-profile-service lint
python scripts/codex-service.py user-profile-service unit
python scripts/codex-service.py user-profile-service integration
```

| Действие | Команда в сервисе |
| --- | --- |
| `setup` | `uv sync` |
| `check-tools` | Проверка версий Python, Ruff, ty, pytest и prek. Нужна существующая `.venv` |
| `lint` | `uv run prek run --all-files` |
| `unit` | `uv run pytest tests/unit -q` |
| `integration` | `uv run pytest tests/integration -q` |

При отдельном checkout сервиса используйте правый столбец. Интеграции запускайте с инфраструктурой из [README соответствующего сервиса](README.md#сервисы).

## Rust

Для WebSocket Gateway передайте имя `websocket-gateway-service`. Версия Rust задана в его `rust-toolchain.toml`. `setup` загружает зависимости через `cargo fetch --locked`. `lint` запускает Rustfmt и Clippy. `unit` выполняет библиотечные тесты, `integration` — интеграционные. Переменные `WS_TEST_KAFKA_BOOTSTRAP` и `WS_TEST_VALKEY_URL` включают дополнительные проверки с Kafka, Valkey и несколькими WS-узлами. [README WebSocket Gateway](https://github.com/yemeal/andruha-websocket-gateway-service) содержит команды для отдельного checkout.

Для NGINX и Vue используйте [README API Gateway и веб-клиента](README.md#сервисы).
