# Вложения через приватный бакет Yandex Object Storage

Браузер получает краткоживущие ссылки через API приложения. Файл отправляется по PUT и скачивается по GET напрямую с `https://storage.yandexcloud.net`. На этапе finalize Object Storage один раз читает файл из бакета для проверки размера, типа и SHA-256. Учитывайте это чтение при оценке трафика.

## Где использовать облако

- **[Сервер ndruha.ru](server.md).** Файл `.secrets/yandex-storage.env` подключает приватный бакет `anduha`. Ключи доступны только сервису Object Storage. Для проверки готовности сервис выполняет HEAD бакета, поэтому в облачном Compose интервал после старта увеличен до пяти минут. Рабочий CORS допускает только `https://ndruha.ru`. Адреса localhost, www и временные туннели в правило не входят.
- **Разработка и проверки.** Для интеграционных, сквозных и ручных тестов используйте отдельный проект Compose с MinIO, временными ключами, своей БД и бакетом. Тестовые запросы, включая пробные загрузки, в платное облако не отправляйте. Не подключайте к тестам `.secrets/yandex-storage.env` и `docker-compose.yandex.yml`. [Стенд M5](../scripts/e2e/README.md) поднимает изолированный MinIO автоматически.
- **Секреты и данные.** Храните ключи в исключённом из Git файле, не добавляйте их в общий `.env` или сборку фронтенда. Исключайте из вывода полную конфигурацию Compose и подписанные ссылки. Перенос, удаление данных и изменение прав или настроек бакета требуют отдельного согласования.

## CORS

В существующий ресурс `yandex_storage_bucket` добавьте [правило CORS](https://yandex.cloud/ru/docs/storage/operations/buckets/cors). Сохраните запрет анонимного доступа и шифрование. Переменную объявите вне ресурса.

```hcl
variable "web_origin" {
  type = string
}

# Внутри существующего resource "yandex_storage_bucket" "anduha"
cors_rule {
  allowed_origins = [var.web_origin]
  allowed_methods = ["PUT", "GET"]
  allowed_headers = ["Content-Type", "If-None-Match", "x-amz-checksum-sha256"]
  max_age_seconds = 600
}
```

Для рабочего домена задайте в `terraform.tfvars` значение `web_origin = "https://ndruha.ru"` без пути и завершающего слеша. Менять правило при смене домена можно только после согласования. Когда зона управляется вручную, меняйте существующее правило в консоли Yandex Cloud.

## Доступ к данным

| Аккаунт | Для чего нужен | Роль на бакет | Роль на используемый ключ KMS |
| --- | --- | --- | --- |
| uploader | Подписывает PUT | `storage.uploader` | `kms.keys.encrypter` |
| viewer | Проверяет бакет и файл, подписывает GET | `storage.viewer` | `kms.keys.decrypter` |

Проверьте [права для зашифрованного бакета](https://yandex.cloud/ru/docs/storage/operations/buckets/encrypt) и действующие политики. Права на конфигурацию бакета, в том числе `storage.configurer`, проверяются отдельно. [Роль storage.uploader](https://yandex.cloud/ru/docs/iam/roles-reference#storage-uploader) допускает чтение объектов на уровне S3 и не даёт права удаления. Для фоновой очистки незавершённых загрузок сервису дополнительно нужно разрешить uploader операцию `s3:DeleteObject` только на префиксах приложения `message_attachment/` и `avatar/`. Без этого очистка не сможет удалять объекты. Не назначайте приложению администраторские права на каталог.

## Подключение

В локальном `.secrets/yandex-storage.env` задайте пять значений. Храните файл вне Git. Первая пара принадлежит uploader, вторая — viewer.

```dotenv
YANDEX_STORAGE_BUCKET=anduha
OBJECT_STORAGE_S3_ACCESS_KEY=
OBJECT_STORAGE_S3_SECRET_KEY=
OBJECT_STORAGE_S3_READ_ACCESS_KEY=
OBJECT_STORAGE_S3_READ_SECRET_KEY=
```

Проверьте конфигурацию, скрыв значения ключей.

```powershell
docker compose --env-file .env --env-file .secrets/yandex-storage.env -f docker-compose.yml -f docker-compose.yandex.yml config --quiet
```

Для [ротации статических ключей](https://yandex.cloud/ru/docs/iam/operations/authentication/manage-access-keys) создайте новые пары для тех же аккаунтов. Замените значения локально в редакторе и пересоздайте только Object Storage. Дождитесь готовности сервиса. Старые подписи на загрузку и скачивание зависят от прежних ключей. При плановой ротации учтите время их жизни перед отзывом. При утечке отзовите скомпрометированные ключи как можно скорее.

```powershell
docker compose --env-file .env --env-file .secrets/yandex-storage.env -f docker-compose.yml -f docker-compose.yandex.yml up -d --no-deps --wait object-storage-service
```

Дополнительный файл Compose задаёт [регион и HTTPS-адрес S3](https://yandex.cloud/ru/docs/storage/tools/boto), отключает создание бакета и зависимость от локального MinIO. Для ручного запуска с Yandex используйте те же параметры Compose и замените `config --quiet` на `up -d --build object-storage-service messages-dialogues-service websocket-gateway-service`. Обновите также сборку фронтенда и активные фоновые процессы Messages и WebSocket Gateway. При включённом `OBJECT_STORAGE_INITIALIZE` миграции PostgreSQL применяются при старте.

**Перед переключением действующей БД** перенесите объекты из MinIO с сохранением ключей, типов и контрольных сумм либо используйте отдельное тестовое окружение. Смена адреса сама по себе файлы не переносит. Старые сообщения и аватары иначе будут ссылаться на отсутствующие объекты.

После переключения не запускайте базовый Compose поверх той же БД без облачных параметров. Для возврата в MinIO учтите объекты, созданные после переключения, и заранее согласуйте обратный перенос.
