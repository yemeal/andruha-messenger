# Сквозные проверки Andruha

Раннеры собирают сервисы из рабочего дерева и создают отдельный Compose-проект с временными БД, сетью, ключами и настройками. Нужны Docker с Linux-контейнерами, `uv` и инициализированные Git-субмодули. Рабочий каталог для E2E — `services/backend/identity-service`.

| Что проверить | Сценарий |
| --- | --- |
| Регистрацию, вход, согласованность аккаунта и профиля | [Identity и User Profile](#identity-и-user-profile) |
| Direct, «Избранное», группы, историю и sync | [Текстовая переписка](#текстовая-переписка) |
| Редактирование и удаление | [M2](#проверка-m2-через-gateway) |
| Доставку, прочтение и список читателей | [M3](#проверка-м3-через-gateway) |
| Отправку через Kafka, два узла WebSocket, набор текста и восстановление | [M4](#проверка-m4-через-два-websocket-gateway) |
| Загрузку, отправку и скачивание вложений, смену аватара и очистку | [M5](#проверка-m5-на-minio) |

Раннер выводит каталог результатов. При провале сценария код завершения ненулевой. По умолчанию раннер удаляет ресурсы своего проекта, а `--keep` оставляет их для диагностики. Для отчётов используйте обезличенные результаты из временного каталога. Ключи, параметры Compose и приватные логи хранятся там же для локальной диагностики.

## Identity и User Profile

```bash
uv run --locked python ../../../scripts/e2e/run.py --relay-repeats 2
```

Стенд запускает Gateway, Identity API, relay, reconciler и User Profile с отдельными PostgreSQL, Valkey и Kafka. Раннер проверяет результат регистрации и Kafka-события, восстановление после сбоев, отсутствие незавершённых операций и утечек учётных данных в HTTP-ошибках и логах. В `results.json` сохраняются сценарии и HTTP-статусы, в `consistency.json` — итоговые сверки состояния и доставки.

Сценарии с остановкой сервисов, SIGKILL и временным PostgreSQL-триггером работают в этом временном проекте. Остановка relay после подтверждения Kafka проверяет окно повторной доставки того же `event_id`. Profile проверяется остановкой и восстановлением PostgreSQL без перезапуска приложения.

- `--relay-repeats 2` добавляет два отдельных отчёта об автоматическом восстановлении relay.
- `--custom-identity-credentials` создаёт одноразовые реквизиты PostgreSQL через переменные корневого Compose.
- `--messages-lookup` проверяет реальный HTTP-адаптер Messages против Identity, включая независимость состояния аккаунта от состояния профиля. Результат адаптера записывается в `messages-identity-lookup.log`.
- `--only` ограничивает запуск указанными сценариями. Для зависимых сценариев с `main_user` включите `registration_login_profile`.

На сохранённом стенде можно перепроверить отдельные сценарии. Новый запуск создаёт тестовые аккаунты и заменяет `results.json`. Скопируйте прежний результат перед повтором и запускайте один сценарный процесс на один стенд.

```powershell
uv run --locked python ../../../scripts/e2e/identity.py 'C:/path/to/artifacts' --only concurrent_refresh_same_key global_consistency_and_kafka_delivery
```

## Текстовая переписка

```bash
uv run --locked python ../../../scripts/e2e/run_messages.py
```

Раннер добавляет Messages и Cassandra, создаёт keyspace и применяет все миграции. Аккаунты A, B и посторонний пользователь проходят регистрацию через Gateway. Проверяются единственный Direct для пары, параллельные повторы создания, история и её курсоры, sync, список диалогов, «Избранное», идемпотентность отправки и авторизация.

Дополнительно раннер проверяет перезапуск Messages, отключение Cassandra и последующее восстановление. Ожидаемые ответы при сбое — 503 для готовности и чтения, 200 для liveness. Метки проверок и ID образа находятся в `messages-results.json`, статус очистки — в `cleanup.json`. Этот набор проверяет HTTP-путь, а доставка с участием Kafka проверяется в M4.

## Проверка M2 через Gateway

```bash
uv run --locked python ../../../scripts/e2e/run_messages.py --m2
```

Флаг включает удаление сообщений во временном стенде. Сценарии проверяют изменение и удаление в Direct, Saved и Group, а также чтение старого sync-курсора с обычным ответом v1 и `messageView=tombstones-v1`. Результаты входят в `messages-results.json`.

## Проверка М3 через Gateway

Из того же каталога запустите стенд с записью квитанций и сохраните выведенный путь `Messages E2E artifacts`.

```powershell
$env:MESSAGING_RECEIPT_WRITES_ENABLED = 'true'
uv run --locked python ../../../scripts/e2e/run_messages.py --keep
$m3Artifacts = '<путь Messages E2E artifacts>'
uv run --locked python ../../../scripts/e2e/check_messages_m3.py $m3Artifacts
$m3Project = (Get-Content -LiteralPath (Join-Path $m3Artifacts 'manifest.json') -Raw | ConvertFrom-Json).project
docker compose -p $m3Project -f (Join-Path $m3Artifacts 'compose.json') down --volumes
```

Три аккаунта проверяют Direct ACK, групповые квитанции для сообщений двух авторов, статусы в истории, повтор после перезапуска, страницы читателей и ограничение доступа после исключения.

## Проверка M4 через два WebSocket Gateway

Дополнительно нужен Node.js 24.

```bash
uv run --locked python ../../../scripts/e2e/run_messages.py --m4 --m2
```

`--m4` добавляет два NGINX и два Rust WebSocket Gateway, Dispatcher и Kafka-роли Messages. Оба WS-узла используют один Valkey. Для Kafka создаются одноразовая CA, SCRAM и права процессов. В этот режим входят HTTP-проверки M1 и M3. Флаг `--m2` добавляет сценарии правки и удаления.

Проверяются отправка по WebSocket, доставка на оба узла, квитанции, восстановление через `/sync` после потери кадра, подтверждение брокера и итог Messages, готовность ролей и чтение при сбое Kafka или Valkey. Для команды, ожидающей перезапуска consumer, отчёт сохраняет партицию Kafka и offset до и после обработки.

Для браузерной проверки UI-07 перейдите в `services/frontend`, выполните `npm ci` и `npm exec -- playwright-core install chromium`. Вернитесь в `services/backend/identity-service` и добавьте к команде раннера `--m4-browser`. Chromium проверит отправку через один NGINX и восстановление через другой. CI передаёт `--use-compose-images`, чтобы повторно использовать образы того же checkout.

[Руководство по локальной разработке](../../docs/local-development.md#realtime-через-kafka) описывает профиль `messaging-realtime` для обычного Compose.

## Проверка M5 на MinIO

Все проверки вложений выполняются на изолированном MinIO. Не передавайте раннеру рабочие ключи, облачный Compose или адрес платного хранилища. Без Docker и сетевых запросов из корня проекта можно убедиться, что сборка стенда заменит даже случайно переданные внешние настройки.

```bash
python -m unittest discover -s scripts/e2e -p test_messages_m5.py -v
```

Запустите совмещённую проверку из `services/backend/identity-service`.

```powershell
uv run --locked python ../../../scripts/e2e/run_messages.py --m5 --m2 --m4
```

`--m5` добавляет PostgreSQL Object Storage и приватный MinIO со случайными реквизитами. Порт MinIO назначается Docker, а байты идут напрямую по подписанным URL. С `--m4` сценарий проверяет также отправку вложения по WebSocket через Kafka. Для проверки только HTTP достаточно `--m5 --m2`.

Результаты сценариев и сведения об очистке временных ресурсов записываются в `messages-results.json` и `cleanup.json`.

## Интеграции Messages на Kafka и Cassandra

Из `services/backend/messages-dialogues-service` запустите:

```bash
uv run --locked python ../../../scripts/verification/run_messages_checks.py --kafka tests/integration -q
```

Раннер поднимает временные Cassandra и Kafka на loopback-портах. Для целевого прогона укажите файл теста. Проверки охватывают broker ACK и offset, смену consumer, повтор outbox после потери ACK и миграции Cassandra с V006 на V009 с сохранением отправок и курсоров.
