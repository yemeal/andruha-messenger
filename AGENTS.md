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

## Обязательный релизный цикл

Эти правила распространяются на корневой репозиторий и каждый сервис Andruha, включая frontend, миграции, инфраструктуру, документацию и CI/CD. Постоянные ветки — `dev` (основная ветка разработки) и `prod` (production).

1. Начинай каждое изменение отдельной рабочей веткой `feat/*`, `fix/*`, `docs/*` или `chore/*` от актуального `origin/dev`. Перед работой проверь статус и инструкции корня и затронутого сервиса; для нескольких сервисов используй отдельные ветки и PR в их репозиториях.
2. Выполни обязательные локальные проверки по инструкциям сервиса. После явного разрешения на commit, push и PR опубликуй изменение через PR в `dev`. Дождись успешного завершения всех проверок PR, включая тесты, контроль качества, безопасность и сборку. После мержа дождись успешного CI на точном merge SHA в `dev`.
3. Продвижение в `prod` выполняй через PR из `dev` с merge commit. Предварительно убедись, что весь состав релиза согласован и его CI в `dev` завершился успешно. Дождись зелёных проверок PR и CI после мержа в `prod`.
4. Для каждого сервиса дождись автоматического обновления его gitlink в соответствующей корневой ветке. В корневом `dev` и `prod` должны находиться только ревизии с успешным CI в одноимённых ветках сервиса. Бот создаёт PR обновления gitlinks, которые проходят общий Integration. Для корневой конфигурации используй PR в `dev`, затем запуск `Update service revisions` с `promote_root_to_prod` для подготовки проверяемого PR в `prod`.
5. Релиз считается завершённым после успешного корневого Integration на `prod`, публикации проверенных образов в GHCR и успешного задания `Deploy ndruha.ru`. Проверь результат workflow и доступность ndruha.ru. Отмечай каждый этап отдельно, пока выпуск не завершён.

**Запрещено** отправлять изменения напрямую в `dev` или `prod`, создавать PR feature/fix напрямую в `prod`, обходить защиту веток и обязательные проверки, отключать или ослаблять проверки ради мержа, фиксировать непроверенный SHA сервиса в корневом репозитории и подменять проверенный образ повторной сборкой перед публикацией. На production используются образы по registry digest из успешного корневого пайплайна `prod`; ручная загрузка архивов, сборка на VPS и прямые изменения кода на VPS запрещены.

Если любой обязательный этап завершился ошибкой, останови продвижение затронутого релиза, установи причину и проведи исправление через тот же PR-процесс. При сбое развёртывания проверь автоматический откат и доступность предыдущего релиза. Миграции обязаны сохранять совместимость с предыдущей версией приложения. После завершения релиза удали удалённые рабочие ветки, мердж которых подтверждён, сохраняя незавершённую работу.

Подробности эксплуатации, проверки и автоматического продвижения — [docs/release-cycle.md](docs/release-cycle.md).

## Хранилище медиа

- Для интеграционных, сквозных и ручных тестов используй изолированный MinIO со своими ключами, бакетом и БД. Не обращайся к платному Yandex Object Storage из тестов, CI или пробных загрузок. Не подключай к ним облачный файл Compose и рабочие секреты.
- Для приложения за Cloudflare используй приватный бакет через `docker-compose.yandex.yml` и локальный `.secrets/yandex-storage.env`. Передача файлов идёт по подписанным ссылкам напрямую. Не выводи ключи, полный Compose config или подписанные URL в логи.
- Перенос или удаление данных, изменения IAM, CORS и политик бакета выполняй только в явно согласованных границах. Инструкция по запуску и смене хранилища — [docs/yandex-storage.md](docs/yandex-storage.md).
