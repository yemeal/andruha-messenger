"""Проверяет доступ к вложениям и аватарам через Gateway, Cassandra и настоящий MinIO."""

import base64
import hashlib
import json
import struct
import zlib
from uuid import UUID, uuid7

import httpx
from environment import ROOT
from m5_environment import DATABASE, STORAGE, UPLOAD_TTL_SECONDS

OBJECTS = "/api/v1/objects"
DIALOGUES = "/api/v1/dialogues"
PDF = b"%PDF-1.4\n% Andruha E2E\n%%EOF\n"


def key():
    return {"Idempotency-Key": str(uuid7())}


def png_fixture():
    def chunk(name, body):
        return (
            struct.pack(">I", len(body))
            + name
            + body
            + struct.pack(">I", zlib.crc32(name + body))
        )

    return b"".join(
        (
            b"\x89PNG\r\n\x1a\n",
            chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)),
            chunk(b"IDAT", zlib.compress(b"\0\x80\x20\x10")),
            chunk(b"IEND", b""),
        )
    )


def upload_body(blob, media_type="application/pdf", purpose="message_attachment"):
    return {
        "purpose": purpose,
        "mediaType": media_type,
        "sizeBytes": len(blob),
        "sha256Base64": base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii"),
    }


class MediaScenario:
    def __init__(self, suite):
        self._suite = suite
        self._origin = suite.config["services"][STORAGE]["environment"][
            "OBJECT_STORAGE_PUBLIC_URL"
        ]

    def request(self, method, path, actor, status=200, **kwargs):
        response = self._suite.status(
            self._suite.request(method, path, cookies=actor, **kwargs), status
        )
        return response.json() if status != 204 else None

    def put(self, ticket, blob, *expected):
        upload = ticket["upload"]
        target = httpx.URL(upload["url"])
        origin = httpx.URL(self._origin)
        assert (target.scheme, target.host, target.port) == (
            origin.scheme,
            origin.host,
            origin.port,
        )
        assert upload["method"] == "PUT"
        with httpx.Client(timeout=10, trust_env=False) as client:
            self._suite.status(
                client.put(target, headers=upload["headers"], content=blob), *expected
            )

    def finalize(self, ticket, actor, *, headers=None, status=200):
        return self.request(
            "POST",
            f"{OBJECTS}/{ticket['objectId']}/finalize",
            actor,
            status,
            headers=headers if headers is not None else key(),
        )

    def upload(self, actor, blob, **kwargs):
        ticket = self.request(
            "POST",
            OBJECTS + "/uploads",
            actor,
            headers=key(),
            json=upload_body(blob, **kwargs),
        )
        self.put(ticket, blob, 200)
        self.finalize(ticket, actor)
        return ticket["objectId"]

    def download_bytes(self, url, expected):
        target = httpx.URL(url)
        origin = httpx.URL(self._origin)
        assert (target.scheme, target.host, target.port) == (
            origin.scheme,
            origin.host,
            origin.port,
        )
        with httpx.Client(timeout=10, trust_env=False) as client:
            response = self._suite.status(client.get(target), 200)
        assert response.content == expected


def check_uploads(media, suite, owner, other, check):
    upload = OBJECTS + "/uploads"
    intent, headers = upload_body(PDF), key()
    media.request("POST", upload, {}, 401, headers=headers, json=intent)
    ticket = media.request("POST", upload, owner, headers=headers, json=intent)
    replay = media.request("POST", upload, owner, headers=headers, json=intent)
    assert replay["objectId"] == ticket["objectId"]
    assert replay["upload"]["expiresAt"] == ticket["upload"]["expiresAt"]
    media.request(
        "POST", upload, owner, 409, headers=headers, json=upload_body(PDF + b"!")
    )
    media.finalize(ticket, other, status=404)
    final_key = key()
    media.finalize(ticket, owner, status=409, headers=final_key)
    media.put(ticket, b"!" + PDF[1:], 400)
    media.put(ticket, PDF, 200)
    attempts = [
        suite.executor.submit(media.finalize, ticket, owner, headers=final_key)
        for _ in range(2)
    ]
    first, second = [job.result() for job in attempts]
    assert first == second
    assert first == {
        "objectId": ticket["objectId"],
        "status": "ready",
        **{
            field: intent[field] for field in ("mediaType", "sizeBytes", "sha256Base64")
        },
    }
    media.put(ticket, PDF, 412)
    assert media.finalize(ticket, owner, headers=final_key) == first
    check(
        "M5 owner uploads to private MinIO, concurrent finalize and write-once ticket"
    )

    for rejected in (
        {**intent, "sha256Base64": "not-a-checksum"},
        {**intent, "sizeBytes": 25 * 1024**2 + 1},
        {**intent, "mediaType": "application/octet-stream"},
        {**intent, "purpose": "avatar"},
    ):
        media.request("POST", upload, owner, 422, headers=key(), json=rejected)
    wrong_type = media.request(
        "POST", upload, owner, headers=key(), json=upload_body(PDF, "image/png")
    )
    media.put(wrong_type, PDF, 200)
    wrong_type_key = key()
    for _ in range(2):
        assert (
            media.finalize(wrong_type, owner, headers=wrong_type_key, status=422)[
                "code"
            ]
            == "storage.media_type_mismatch"
        )
    media.request("POST", "/internal/v1/objects/validate-use", owner, 404, json={})
    check(
        "M5 rejects bad size, media type, checksum and owner; internal routes stay private"
    )
    return first


def download_path(dialog, message, object_id):
    return f"{DIALOGUES}/{dialog}/messages/{message['messageId']}/attachments/{object_id}/download"


def new_send(*object_ids, text=None):
    return {
        "clientMessageId": str(uuid7()),
        "text": text,
        "attachmentIds": list(object_ids),
    }


def blob_exists(suite, object_id):
    script = """
import sys
import boto3
from botocore.exceptions import ClientError
from app.core.storage import StorageSettings

settings = StorageSettings.from_env()
client = boto3.client('s3', endpoint_url=settings.endpoint,
    aws_access_key_id=settings.access_key, aws_secret_access_key=settings.secret_key,
    region_name='us-east-1')
try:
    client.head_object(Bucket=settings.bucket, Key='message_attachment/' + sys.argv[1])
except ClientError as error:
    if error.response['ResponseMetadata']['HTTPStatusCode'] != 404:
        raise
    print('missing')
else:
    print('present')
"""
    return (
        suite.dc("exec", "-T", STORAGE, "python", "-c", script, str(object_id)).strip()
        == "present"
    )


def check_media(
    suite, check, owner, reader, outsider, direct_id, reader_id, *, ws_origin=None
):
    media = MediaScenario(suite)
    descriptor = check_uploads(media, suite, owner, reader, check)
    object_id = descriptor["objectId"]
    other_blob = PDF + b"% second attachment\n"
    second_id = media.upload(owner, other_blob)
    avatar = png_fixture()
    avatar_id = media.upload(owner, avatar, media_type="image/png", purpose="avatar")

    direct_path = f"{DIALOGUES}/{direct_id}/messages"
    order = [second_id, object_id]
    command = new_send(*order, text="два файла")
    message = media.request("POST", direct_path, owner, json=command)["message"]
    assert message["attachmentIds"] == order
    assert [item["objectId"] for item in message["attachments"]] == order
    assert message["attachments"][1] == {
        field: value for field, value in descriptor.items() if field != "status"
    }
    history = media.request("GET", direct_path, reader)["items"]
    assert (
        next(item for item in history if item["messageId"] == message["messageId"])[
            "attachments"
        ]
        == message["attachments"]
    )
    for object_ref, blob in zip(order, (other_blob, PDF), strict=True):
        path = download_path(direct_id, message, object_ref)
        media.request("GET", path, outsider, 404)
        media.download_bytes(media.request("GET", path, reader)["url"], blob)
    media.request("POST", direct_path, reader, 422, json=new_send(object_id))
    media.request("POST", direct_path, owner, 422, json=new_send(avatar_id))
    check(
        "M5 Direct text and ordered attachments, authorized bytes and blocked foreign/wrong-purpose use"
    )
    if ws_origin is not None:
        from check_messages_m4 import run_node

        identified = json.loads(
            run_node(
                suite,
                ROOT / "scripts/e2e/messages_m5_ws.mjs",
                {
                    "origin": ws_origin,
                    "cookies": owner,
                    "dialogId": direct_id,
                    "clientMessageId": str(uuid7()),
                    "requestId": str(uuid7()),
                    "objectId": object_id,
                },
            )
        )
        path = download_path(direct_id, identified, object_id)
        media.download_bytes(media.request("GET", path, reader)["url"], PDF)
        check(
            "M5 media-only WebSocket send via Kafka, durable Cassandra snapshot and MinIO download"
        )

    saved = media.request("POST", DIALOGUES + "/saved", owner, 201)["dialog"][
        "dialogId"
    ]
    saved_message = media.request(
        "POST", f"{DIALOGUES}/{saved}/messages", owner, json=new_send(object_id)
    )["message"]
    assert saved_message["text"] is None
    media.download_bytes(
        media.request("GET", download_path(saved, saved_message, object_id), owner)[
            "url"
        ],
        PDF,
    )
    group = media.request(
        "POST",
        DIALOGUES + "/groups",
        owner,
        headers=key(),
        json={"title": "M5 media", "initialMemberIds": [reader_id]},
    )["dialogId"]
    group_path = f"{DIALOGUES}/{group}"
    group_message = media.request(
        "POST", group_path + "/messages", owner, json=new_send(object_id)
    )["message"]
    assert group_message["text"] is None
    group_download = download_path(group, group_message, object_id)
    issued = media.request("GET", group_download, reader)
    media.download_bytes(issued["url"], PDF)
    check("M5 media-only messages persisted in Saved and Group")

    retry = new_send(second_id)
    suite.dc("stop", STORAGE)
    assert media.request("POST", direct_path, owner, json=command)["message"] == message
    assert (
        media.request("POST", direct_path, owner, 503, json=retry)["code"]
        == "attachment_validation_unavailable"
    )
    media.request(
        "POST", direct_path, owner, json=new_send(text="доступно без Object Storage")
    )
    suite.dc("up", "-d", "--wait", STORAGE)
    assert media.finalize({"objectId": object_id}, owner) == descriptor
    recovered = media.request("POST", direct_path, owner, json=retry)["message"]
    assert media.request("POST", direct_path, owner, json=retry)["message"] == recovered
    check(
        "M5 accepted replay survives Object Storage downtime; new media waits for recovery"
    )

    media.request(
        "PUT",
        group_path + "/avatar",
        owner,
        422,
        headers=key(),
        json={"objectId": object_id},
    )
    group_view = {"view": "groups-v1"}
    checkpoint = media.request("GET", DIALOGUES + "/sync", reader, params=group_view)[
        "cursor"
    ]
    assigned = media.request(
        "PUT",
        group_path + "/avatar",
        owner,
        headers=key(),
        json={"objectId": avatar_id},
    )
    assert assigned["avatarObjectId"] == avatar_id
    assert (
        media.request("GET", group_path, reader, params=group_view)["group"]["version"]
        == assigned["version"]
    )
    page = media.request("GET", DIALOGUES + "/", reader, params=group_view)
    card = next(item["group"] for item in page["items"] if item["dialogId"] == group)
    assert card["avatarObjectId"] == avatar_id
    events = media.request(
        "GET", DIALOGUES + "/sync", reader, params={**group_view, "cursor": checkpoint}
    )["items"]
    assert any(
        event["dialogId"] == group and event["type"].startswith("group.")
        for event in events
    )
    media.download_bytes(
        media.request("GET", group_path + "/avatar/download", reader)["url"], avatar
    )
    removed = media.request("DELETE", group_path + "/avatar", owner, headers=key())
    assert (
        removed["avatarObjectId"] is None and removed["version"] > assigned["version"]
    )
    media.request("GET", group_path + "/avatar/download", reader, 404)
    check(
        "M5 avatar validates purpose, updates group list and sync, and revokes tickets on removal"
    )

    media.request(
        "DELETE", f"{group_path}/members/{reader_id}", owner, 204, headers=key()
    )
    media.request("GET", group_download, reader, 404)
    media.download_bytes(issued["url"], PDF)
    media.request(
        "DELETE",
        group_path + "/messages/" + group_message["messageId"],
        owner,
        headers=key(),
    )
    media.request("GET", group_download, owner, 404)
    check(
        "M5 no new downloads after member removal or message deletion; issued URL retains its TTL"
    )

    pending = media.request(
        "POST", OBJECTS + "/uploads", owner, headers=key(), json=upload_body(PDF)
    )
    media.put(pending, PDF, 200)
    pending_id = UUID(pending["objectId"])
    assert blob_exists(suite, pending_id)
    suite.eventually(
        lambda: (
            suite.sql(
                DATABASE,
                f"SELECT status FROM stored_objects WHERE object_id = '{pending_id}'",
            )
            == "deleted"
        ),
        "expired unfinalized object is collected",
        timeout=UPLOAD_TTL_SECONDS + 25,
    )
    assert not blob_exists(suite, pending_id)
    media.finalize(pending, owner, status=410)
    media.download_bytes(
        media.request("GET", download_path(direct_id, message, object_id), reader)[
            "url"
        ],
        PDF,
    )
    check("M5 cleanup collects pending bytes without affecting a READY attachment")
