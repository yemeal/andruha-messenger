"""Добавляет PostgreSQL, приватный MinIO и Object Storage в изолированный стенд."""

import secrets
from copy import deepcopy

STORAGE = "object-storage-service"
DATABASE = "object-storage-postgres"
BLOB_STORE = "minio"
UPLOAD_TTL_SECONDS = 20


def add_media(directory, config, source, tag):
    services = config["services"]
    for name in (STORAGE, DATABASE, BLOB_STORE):
        service = deepcopy(source["services"][name])
        for field in ("networks", "secrets", "configs", "build", "ports"):
            service.pop(field, None)
        for volume in service.get("volumes", []):
            config["volumes"][volume["source"]] = {}
        service["healthcheck"].update(interval="2s", retries=90, start_period="2s")
        services[name] = service

    token, db_password, access_key, secret_key = (
        secrets.token_hex(24) for _ in range(4)
    )
    db_name = "media_" + secrets.token_hex(6)
    services[DATABASE]["environment"].update(
        POSTGRES_USER=db_name,
        POSTGRES_DB=db_name,
        POSTGRES_PASSWORD=db_password,
    )
    services[BLOB_STORE]["environment"].update(
        MINIO_ROOT_USER=access_key, MINIO_ROOT_PASSWORD=secret_key
    )
    services[BLOB_STORE]["ports"] = ["127.0.0.1::9000"]
    storage = services[STORAGE]
    storage["image"] = f"andruha/{STORAGE}:{tag}"
    storage["ports"] = ["127.0.0.1::8005"]
    storage["volumes"] = [
        f"{(directory / 'public.pem').as_posix()}:/run/configs/identity_jwt_public_key:ro"
    ]
    # Рабочие учётные данные и адреса хранилища не должны попадать в стенд.
    for key in ("OBJECT_STORAGE_S3_READ_ACCESS_KEY", "OBJECT_STORAGE_S3_READ_SECRET_KEY"):
        storage["environment"].pop(key, None)
    storage["environment"].update(
        DEV_LOGS="false",
        OBJECT_STORAGE_INITIALIZE="true",
        OBJECT_STORAGE_CREATE_BUCKET="true",
        OBJECT_STORAGE_S3_ENDPOINT=f"http://{BLOB_STORE}:9000",
        OBJECT_STORAGE_PUBLIC_URL=f"http://{BLOB_STORE}:9000",
        OBJECT_STORAGE_S3_REGION="us-east-1",
        OBJECT_STORAGE_POSTGRES_USER=db_name,
        OBJECT_STORAGE_POSTGRES_DB=db_name,
        OBJECT_STORAGE_POSTGRES_PASSWORD=db_password,
        OBJECT_STORAGE_BUCKET="media-" + secrets.token_hex(8),
        OBJECT_STORAGE_S3_ACCESS_KEY=access_key,
        OBJECT_STORAGE_S3_SECRET_KEY=secret_key,
        OBJECT_STORAGE_SERVICE_TOKEN=token,
        OBJECT_STORAGE_UPLOAD_TTL_SECONDS=str(UPLOAD_TTL_SECONDS),
        OBJECT_STORAGE_CLEANUP_GRACE_SECONDS="0",
        OBJECT_STORAGE_CLEANUP_INTERVAL_SECONDS="1",
    )
    for name in ("messages-dialogues-service", "messages-kafka-consumer"):
        if name in services:
            services[name]["environment"].update(
                MESSAGING_OBJECT_STORAGE_URL=f"http://{STORAGE}:8005",
                MESSAGING_OBJECT_STORAGE_SERVICE_TOKEN=token,
            )
    if "websocket-gateway-service" in services:
        from m4_environment import WS_NODES

        for name in WS_NODES:
            services[name]["environment"]["WS_MESSAGE_ATTACHMENTS_ENABLED"] = "true"
    return {token, db_password, access_key, secret_key}
