# Локальная разработка

## Что установить

- **Для стенда** — Git, Docker с Linux-контейнерами и Compose v2, OpenSSL для ключей.
- **Для запуска Vue-клиента** — Node.js 24 и npm. Эту версию Node.js использует общая CI.
- **Для разработки сервиса на хосте** — инструменты из его README. Python и Rust уже входят в соответствующие Docker-образы.

## Получение кода

```bash
git clone --recurse-submodules https://github.com/yemeal/andruha-messenger.git
cd andruha-messenger
```

Для свежего клона без субмодулей выполните из корня `git submodule update --init --recursive`.

## Ключи и конфигурация

Базовый Compose использует MinIO. Скрипт `scripts/start-cloudflare.ps1` подключает [Yandex Object Storage](yandex-storage.md) при наличии локального `.secrets/yandex-storage.env`. Для тестов используйте отдельное окружение с MinIO. Если рабочая БД уже связана с облачным бакетом, запускайте её с тем же файлом Compose для Yandex.

Из корня Andruha создайте `.env` на основе [примера](../.env.example). Identity использует пару ключей RSA для JWT и 32-байтный ключ шифрования replay-кэша. Messages использует свой постоянный 32-байтный ключ для курсоров истории и синхронизации.

Для присутствия в чатах задайте отдельный `PROFILE_PRESENCE_TOKEN`. При обновлении существующей БД User Profile примените `alembic upgrade head` через контейнер сервиса до запуска новой версии. Для отладки интерфейса откройте [образцы дизайн-бука](../services/frontend/docs/design-book/index.html#presence-indicator).

После запуска обновлённого стека восстановите историю старых профилей через `python scripts/backfill-presence.py`. Для другого имени проекта Compose передайте `--project-name`. Скрипт читает подтверждённое время входа или обновления сессии из Identity и отправляет отметки через пакетный API User Profile. Повторный запуск пропускает профили с заполненным временем.

```bash
test -e .env || cp .env.example .env
mkdir -p .secrets/identity .secrets/messages
test -f .secrets/identity/jwt-private.pem || openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out .secrets/identity/jwt-private.pem
test -f .secrets/identity/jwt-public.pem || openssl pkey -in .secrets/identity/jwt-private.pem -pubout -out .secrets/identity/jwt-public.pem
test -f .secrets/identity/replay-v1.key || openssl rand -out .secrets/identity/replay-v1.key 32
test -f .secrets/messages/cursor.key || openssl rand -out .secrets/messages/cursor.key 32
```

<details>
<summary>PowerShell</summary>

Если `openssl` отсутствует в PATH, можно вызвать версию из Git for Windows.

```powershell
$gitOpenSsl = Join-Path (git --exec-path) '../../../usr/bin/openssl.exe'
Set-Alias -Name openssl -Value (Resolve-Path -LiteralPath $gitOpenSsl).Path
```

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
New-Item -ItemType Directory -Force .secrets/identity, .secrets/messages | Out-Null
if (-not (Test-Path .secrets/identity/jwt-private.pem)) {
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out .secrets/identity/jwt-private.pem
}
if (-not (Test-Path .secrets/identity/jwt-public.pem)) {
    openssl pkey -in .secrets/identity/jwt-private.pem -pubout -out .secrets/identity/jwt-public.pem
}
if (-not (Test-Path .secrets/identity/replay-v1.key)) {
    openssl rand -out .secrets/identity/replay-v1.key 32
}
if (-not (Test-Path .secrets/messages/cursor.key)) {
    openssl rand -out .secrets/messages/cursor.key 32
}
```

</details>

Пара RSA должна оставаться согласованной. При повторном запуске используйте те же ключи, чтобы уже выданные токены и курсоры оставались пригодными в пределах срока их действия. `.env` и `.secrets/` предназначены для локальной машины.

## Запуск backend

Из корня Andruha соберите и запустите публичный Gateway и сервисы мессенджера. Compose поднимет их зависимости, создаст keyspace Messages и применит миграции.

```bash
docker compose config --quiet
docker compose up --build --detach --wait --wait-timeout 300 api-gateway identity-service user-profile-service messages-dialogues-service websocket-gateway-service object-storage-service
docker compose ps -a
curl -fsS http://127.0.0.1:8080/health/ready
```

В Windows вызовите `curl.exe`. При изменении `GATEWAY_PORT` подставьте его в адрес. Ответ `{"status":"ready"}` подтверждает работу NGINX. Состояние backend смотрите по сервисам в `docker compose ps -a`. Завершение `messages-keyspace` и `messages-migrate` с кодом `0` ожидаемо.

Для работы с фоновыми задачами Identity запустите `docker compose up -d identity-relay identity-registration-reconciler`. Локальный брокер обслуживает Identity relay.

Остановить локальный Compose-стенд с сохранением данных можно из корня командой `docker compose down`.

## Realtime через Kafka

Для разработки переписки с передачей команд и событий по WebSocket проще использовать [изолированный realtime-стенд](../scripts/e2e/README.md#проверка-m4-через-два-websocket-gateway). Он сам поднимает брокер и настраивает роли.

Для запуска профиля `messaging-realtime` в обычном Compose задайте Kafka-адреса, учётные данные SASL и разрешения согласно [руководству Messages](https://github.com/yemeal/andruha-messages-dialogues-service/blob/main/docs/kafka-runbook.md) и [справочнику WebSocket Gateway](https://github.com/yemeal/andruha-websocket-gateway-service/blob/main/docs/realtime.md). Профиль запускает обработчик команд Messages, издателя outbox и WebSocket Dispatcher.

## Запуск веб-клиента

Оставьте backend запущенным. Из корня Andruha выполните следующие команды.

```bash
cd services/frontend
npm ci
npm run dev -- --port 5173 --strictPort
```

Откройте [мессенджер](http://127.0.0.1:5173/app), зарегистрируйтесь и войдите. Для проверки личного чата создайте два аккаунта в отдельных сессиях браузера, задайте им ники и найдите собеседника по нику.

Vite направляет `/api` и `/ws` в Gateway на `http://127.0.0.1:8080`. Для другого адреса задайте `ANDRUHA_GATEWAY_URL` в окружении перед запуском. `WS_ALLOWED_ORIGINS` у WebSocket Gateway должен включать origin открытой страницы.

## Работа с отдельным сервисом

Откройте [README нужного сервиса](README.md#сервисы), чтобы узнать его команды установки, миграций, запуска и тестов. Корневой Compose публикует только порт Gateway. При запуске сервиса на хосте используйте адреса зависимостей, доступные с хоста, и настройки из README этого сервиса.

### Сборка и запуск без Compose

Соберите образ из каталога сервиса командой `docker buildx bake` с локальным тегом из [README сервиса](README.md#сервисы). Чтобы вызвать `docker build` напрямую, передайте ему параметры Bake из PowerShell.

```powershell
$bake = docker buildx bake -f compose.build.yml --print | ConvertFrom-Json
$service = $bake.group.default.targets[0]
$config = $bake.target.$service
$dockerArgs = @('--target', $config.target, '--tag', "andruha/${service}:local")
foreach ($context in $config.contexts.PSObject.Properties) {
    $dockerArgs += '--build-context', "$($context.Name)=$($context.Value)"
}
foreach ($arg in $config.args.PSObject.Properties) {
    $dockerArgs += '--build-arg', "$($arg.Name)=$($arg.Value)"
}
if ($config.'no-cache-filter') {
    $dockerArgs += '--no-cache-filter', ($config.'no-cache-filter' -join ',')
}
docker build @dockerArgs $config.context
```

Для запуска через `docker run` возьмите команду из README сервиса. Если сервису нужна база или Valkey, создайте сеть `docker network create andruha-local` и подключите к ней контейнеры с именами из `.env`. Передайте настройки и ключи через окружение и монтирование файлов.

Чтобы принудительно обновить системные пакеты при сборке общего стека, выполните `docker compose build --no-cache`.

- [Локальные проверки и диагностика CI](ci-cd-runbook.md)
- [Изолированные сквозные сценарии](../scripts/e2e/README.md)
