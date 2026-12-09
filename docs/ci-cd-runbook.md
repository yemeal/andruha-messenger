# CI и диагностика

## Что проверяет CI

[Общий workflow](../.github/workflows/integration.yml) запускается для корневого репозитория и проверяет версии из Git-субмодулей. Секреты в истории проверяет Gitleaks. Совместимость межсервисных схем проверяет набор [contract-тестов](../contracts/README.md#проверка).

После этих проверок Compose Build собирает прикладные образы. Trivy, Compose Smoke и Realtime E2E используют образы из этого запуска. Semgrep анализирует исходники и конфигурацию. Compose Smoke проверяет готовность контейнеров и публичный HTTP-вход. Messaging M4 E2E проверяет отправку и восстановление после разрыва через два узла WebSocket, в том числе в Chromium. Messaging client выполняет тесты сессии и проверяет типы Vue-клиента.

| Репозиторий | Проверки |
| --- | --- |
| Identity, User Profile, Messages, Object Storage | Ruff, ty, проверки репозитория, unit и integration, общий порог покрытия ветвей, аудит runtime-зависимостей через pip-audit |
| API Gateway | Проверка NGINX и HTTP smoke |
| WebSocket Gateway | Rustfmt, Clippy, компиляция, проверка границ модулей, Cargo-тесты с покрытием и RustSec |
| Все backend-сервисы | Gitleaks, сборка runtime-образа, Semgrep, Trivy и запуск контейнера |

Команды, версии инструментов и пороги заданы в `.github/workflows/ci.yml` каждого backend-сервиса и в общем workflow. Python-сервисы используют Python 3.14 и `uv.lock`. Текущий `COVERAGE_MIN` для них — 80%. При изменении зависимостей обновите `uv.lock` вместе с `pyproject.toml`.

## Локальные проверки

В корне нужного Python-сервиса сначала установите окружение. Запуск integration может требовать Docker или отдельные базы и брокер, перечисленные в [README сервиса](README.md#сервисы).

```bash
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked ty check --error-on-warning
uv run --locked pytest tests/unit -q
```

Команды запуска Rust-тестов, линтеров NGINX и проверок из корня Andruha приведены в [README компонентов](README.md#сервисы) и [справке по скрипту Codex](codex-environment.md).

Для общего прогона используйте [проверку схем](../contracts/README.md#проверка) и [локальный запуск Compose](local-development.md#запуск-backend). Для чистого прогона с временными БД и брокером воспользуйтесь [изолированными E2E-раннерами](../scripts/e2e/README.md).

## Semgrep и Trivy

**Semgrep** сохраняет находки в артефакте `semgrep-sast` в формате SARIF. Ошибки анализа и находки уровня `SAST_BLOCKING_SEVERITY` блокируют job. Частичный разбор файла отражается предупреждением. Общий workflow анализирует код сервисов, конфигурацию NGINX и код фронтенда.

**Trivy** сначала создаёт отчёт обо всех найденных CVE и секретах внутри runtime-образа. Затем проверяет порог для блокировки. Job завершается ошибкой при наличии исправимой HIGH или CRITICAL CVE, а также при ошибке сканера. Остальные находки доступны в отчёте. Общий workflow обходит прикладные образы из Compose, объединяя одинаковые. Точные значения порогов и имена артефактов заданы в workflow.

Отчёты находятся в **Actions → запуск → Artifacts**. Общий отчёт Trivy называется `trivy-compose-images`. Перед загрузкой отчётов CI удаляет обнаруженные значения секретов, соответствующие участки исходного содержимого и конфигурацию образа с переменными среды.

Локальное воспроизведение для Identity из корня его сервиса при установленном Trivy:

```bash
docker buildx bake -f compose.build.yml --load --set identity-service.tags=andruha/identity-service:local identity-service
trivy image --image-src docker --scanners vuln,secret --pkg-types os,library --format json --output trivy-image.json andruha/identity-service:local
trivy image --image-src docker --scanners vuln --pkg-types os,library --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 andruha/identity-service:local
```

## Диагностика

| Где остановилась проверка | Что делать |
| --- | --- |
| Ruff или ty | Откройте первую диагностику с файлом и строкой. Повторите соответствующую команду локально |
| Зависимости Python | Проверьте согласованность `pyproject.toml` и `uv.lock` через `uv lock --check` |
| Coverage | Найдите непокрытую ветку в отчёте Coverage и воспроизведите её отдельным тестом |
| Compose Smoke | Проверьте `docker compose ps -a`, затем `docker compose logs <service>`. Для Messages проверьте `messages-keyspace` и `messages-migrate` |
| Dependency audit или Trivy | Найдите затронутый пакет в отчёте и обновите зависимость либо базовый образ до исправленной версии. Повторите сборку и соответствующую проверку |
| Gitleaks | Проверьте находку в истории репозитория. При подтверждении отзовите и замените учётные данные |
| Messaging M4 E2E | Сравните результаты HTTP и двух WS-узлов в артефакте запуска. Воспроизведите [тот же сценарий локально](../scripts/e2e/README.md#проверка-m4-через-два-websocket-gateway) |

## Образы релизов

В backend-репозиториях `.github/workflows/release.yml` вызывается для релизного тега и сначала запускает общий CI своего сервиса. Затем собирается образ для GHCR с тегами версии и SHA коммита. Точные правила выбора тегов, публикации и права находятся в самих workflow. Корневой workflow собирает образы для интеграционных проверок.
