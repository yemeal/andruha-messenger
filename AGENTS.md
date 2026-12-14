# Andruha workspace

- Commit, push, and create or publish a pull request (including a draft) only after the user explicitly asks for that specific action. Never do these actions autonomously.
- An implementation request, "finish", general approval, successful checks, or repository delivery conventions do not authorize a commit, push, or PR. A request to commit does not authorize pushing or creating a PR. Until explicitly requested, finish with verified, uncommitted local changes and a report.
- Before modifying a service, inspect its Git status and any instructions inside that service. Services are independent Git repositories/submodules; preserve existing changes in both the parent and service repositories.
- Keep changes within the requested service and its public contracts. Cross-service changes require an explicit task scope.
- Domain behavior belongs in domain/application code; keep transport and persistence details in adapters. Verify actual implementation before claiming architectural guarantees.
- For environment setup or verification, read `docs/codex-environment.md` and use `scripts/codex-service.py` from the parent repository. When working directly inside a service, use its uv commands with that service as the working directory.
- In an audit, report findings and an approval-ready plan before changing implementation. Directly requested implementation work may proceed within its authorized scope.
- Distinguish unit tests, integration tests, and checks that were not run. Keep intentional failing TDD exercises when requested.
- Read the target service's AGENTS.md before service work. When updating agent instructions, use docs/agent-guidelines/AGENTS.md as the shared source and docs/agent-guidelines/README.md for adaptation rules; service copies remain self-contained.

## Хранилище медиа

- Для интеграционных, сквозных и ручных тестов используй изолированный MinIO со своими ключами, бакетом и БД. Не обращайся к платному Yandex Object Storage из тестов, CI или пробных загрузок. Не подключай к ним облачный файл Compose и рабочие секреты.
- Для приложения за Cloudflare используй приватный бакет через `docker-compose.yandex.yml` и локальный `.secrets/yandex-storage.env`. Передача файлов идёт по подписанным ссылкам напрямую. Не выводи ключи, полный Compose config или подписанные URL в логи.
- Перенос или удаление данных, изменения IAM, CORS и политик бакета выполняй только в явно согласованных границах. Инструкция по запуску и смене хранилища — [docs/yandex-storage.md](docs/yandex-storage.md).
