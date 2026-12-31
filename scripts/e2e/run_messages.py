"""Verify messaging through an isolated Identity/Profile/Messages Compose project."""

import argparse
import json
import secrets
import subprocess
import uuid

from environment import ROOT, isolated_compose, prepare
from identity import Suite


def run(
    *,
    keep=False,
    m2=False,
    m4=False,
    m4_browser=False,
    m5=False,
    use_compose_images=False,
    candidate=None,
):
    directory = prepare(custom_identity_credentials=m5)
    print(f"Messages E2E artifacts: {directory}", flush=True)
    compose_path = directory / "compose.json"
    config = json.loads(compose_path.read_text(encoding="utf-8"))
    manifest = json.loads((directory / "manifest.json").read_text())
    source = json.loads(
        subprocess.check_output(
            [
                "docker",
                "compose",
                "-f",
                str(ROOT / "docker-compose.yml"),
                *(["--profile", "messaging-realtime"] if m4 else []),
                "config",
                "--format",
                "json",
            ],
            cwd=ROOT,
            text=True,
            encoding="utf-8",
        )
    )
    tag = "messages-e2e-" + uuid.uuid4().hex[:10]
    for service in config["services"].values():
        image = service.get("image", "")
        if image.startswith("andruha/"):
            service["image"] = image.rsplit(":", 1)[0] + ":" + tag
    (directory / "cursor.key").write_bytes(secrets.token_bytes(32))
    migration_config = directory / "migration-cqltrack.yml"
    original_config = ROOT / "services/backend/messages-dialogues-service/cqltrack.yml"
    migration_config.write_text(
        original_config.read_text(encoding="utf-8")
        + "\nprofiles:\n  e2e-migration:\n    cassandra:\n      request_timeout: 30\n"
        "    schema:\n      agreement_wait: 60\n",
        encoding="utf-8",
    )
    for name in (
        "messages-cassandra",
        "messages-keyspace",
        "messages-migrate",
        "messages-dialogues-service",
    ):
        service = source["services"][name].copy()
        for field in ("networks", "secrets", "configs", "build", "ports"):
            service.pop(field, None)
        if name in ("messages-migrate", "messages-dialogues-service"):
            service["image"] = f"andruha/messages-dialogues-service:{tag}"
        for volume in service.get("volumes", []):
            config["volumes"][volume["source"]] = {}
        if "healthcheck" in service:
            service["healthcheck"].update(interval="2s", retries=90, start_period="2s")
        if name == "messages-cassandra":
            # cqlsh probes are comparatively expensive during schema creation.
            service["healthcheck"].update(interval="5s", retries=36, start_period="30s")
        if name == "messages-migrate":
            service["command"].extend(
                ["--config", "/run/e2e/migration-cqltrack.yml", "--profile", "e2e-migration"]
            )
            service.setdefault("volumes", []).append(
                f"{migration_config.as_posix()}:/run/e2e/migration-cqltrack.yml:ro"
            )
        if name == "messages-dialogues-service":
            service["environment"].update(
                {
                    "DEV_LOGS": "false",
                    "MESSAGING_ENABLED": "true",
                    "MESSAGING_IDENTITY_SERVICE_TOKEN": manifest[
                        "identity_internal_token"
                    ],
                    "MESSAGING_CURSOR_KEY_FILE": "/run/secrets/messages_cursor_key",
                    "JWT_CLOCK_SKEW_SECONDS": "0",
                }
            )
            if m2 or m5:
                service["environment"]["MESSAGING_MESSAGE_DELETE_ENABLED"] = "true"
            service["volumes"] = [
                f"{(directory / 'public.pem').as_posix()}:/run/configs/identity_jwt_public_key:ro",
                f"{(directory / 'cursor.key').as_posix()}:/run/secrets/messages_cursor_key:ro",
            ]
            service["ports"] = ["127.0.0.1::8003"]
            service["init"] = True
        config["services"][name] = service
    m4_secrets = set()
    if m4:
        from m4_environment import add_realtime

        m4_secrets = add_realtime(directory, config, source, tag)
    media_secrets = set()
    if m5:
        from m5_environment import BLOB_STORE, DATABASE, STORAGE, add_media

        media_secrets = add_media(directory, config, source, tag)
    pinned = {}
    if candidate is not None:
        from candidate_images import bind

        pinned = bind(config["services"], candidate)
    compose_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    compose = isolated_compose(directory)
    checks = []
    suite = None

    def command(arguments, label, *, timeout=600):
        with (directory / f"{label}.log").open("w", encoding="utf-8") as log:
            subprocess.run(
                arguments,
                cwd=ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
                timeout=timeout,
            )

    def check(label):
        checks.append(label)
        print(f"PASS {label}", flush=True)
        (directory / "messages-results.json").write_text(
            json.dumps({"passed": len(checks), "checks": checks}, indent=2),
            encoding="utf-8",
        )

    try:
        build_services = [
            "identity-service",
            "user-profile-service",
            "api-gateway",
            "messages-dialogues-service",
        ]
        if m4:
            build_services.append("websocket-gateway-service")
        if m5:
            build_services.append(STORAGE)
        for service in build_services:
            if candidate is not None:
                print(f"PIN {service} {pinned[service]}", flush=True)
                continue
            image = f"andruha/{service}:{tag}"
            if use_compose_images:
                print(f"LOAD {service}", flush=True)
                command(
                    [
                        "docker",
                        "image",
                        "tag",
                        source["services"][service]["image"],
                        image,
                    ],
                    f"image-{service}",
                )
                continue
            print(f"BUILD {service}", flush=True)
            build = source["services"][service]["build"]
            build_command = [
                "docker",
                "build",
                "--target",
                build["target"],
                "-t",
                image,
            ]
            for name, value in build.get("args", {}).items():
                build_command.extend(("--build-arg", f"{name}={value}"))
            for name, value in build.get("additional_contexts", {}).items():
                build_command.extend(("--build-context", f"{name}={value}"))
            command(
                [*build_command, build["context"]],
                f"build-{service}",
            )
        infrastructure = [
            "identity-postgres",
            "profile-postgres",
            "valkey",
            "kafka",
            "messages-cassandra",
        ]
        if m5:
            infrastructure.extend((DATABASE, BLOB_STORE))
        command([*compose, "up", "-d", "--wait", *infrastructure], "infrastructure")
        if m5:
            port = subprocess.check_output(
                [*compose, "port", BLOB_STORE, "9000"],
                text=True,
                timeout=30,
            ).strip()
            config["services"][STORAGE]["environment"]["OBJECT_STORAGE_PUBLIC_URL"] = (
                f"http://{port}"
            )
            compose_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        for service in ("identity-service", "user-profile-service"):
            command(
                [
                    *compose,
                    "run",
                    "--rm",
                    "-T",
                    "--no-deps",
                    service,
                    "alembic",
                    "upgrade",
                    "head",
                ],
                f"migrate-{service}",
            )
        # Identity relay has a network readiness probe. Start it after migrations
        # but before bringing up the resource-intensive realtime test topology.
        command(
            [*compose, "up", "-d", "--wait", "--wait-timeout", "120", "identity-relay"],
            "identity-relay-start",
        )
        if m4:
            from m4_environment import BROKER, EDGE_PEER, set_edge_origins

            # Give Cassandra migrations dedicated CPU before starting the second broker.
            command(
                [*compose, "up", "-d", "--wait", "messages-dialogues-service"],
                "messages-start",
            )
            command([*compose, "up", "-d", "--wait", BROKER], "m4-broker-start")
            command(
                [
                    *compose,
                    "exec",
                    "-T",
                    BROKER,
                    "bash",
                    "/m4-scripts/m4_kafka.sh",
                    "provision",
                ],
                "m4-broker-provision",
            )
            command(
                [*compose, "up", "-d", "--wait", "api-gateway", EDGE_PEER],
                "m4-edge-start",
            )
            edge_urls = [
                "http://"
                + subprocess.check_output(
                    [*compose, "port", name, "8080"], text=True, timeout=30
                ).strip()
                for name in ("api-gateway", EDGE_PEER)
            ]
            set_edge_origins(compose_path, config, edge_urls)
        command([*compose, "up", "-d", "--wait", "--wait-timeout", "240"], "startup")
        suite = Suite(directory)
        suite.secrets.update(m4_secrets)
        suite.secrets.update(media_secrets)
        email_a, user_a = suite.new_user("messages-a")
        email_b, user_b = suite.new_user("messages-b")
        email_c, _ = suite.new_user("messages-outsider")
        a, b, c = suite.login(email_a), suite.login(email_b), suite.login(email_c)
        check("A/B registration, durable profiles and Identity login")

        def request(method, path, cookies=a, **kwargs):
            return suite.request(method, path, cookies=cookies, **kwargs)

        created = suite.status(
            request("POST", "/api/v1/dialogues/direct", json={"peerId": user_b}), 201
        ).json()
        dialog = created["dialog"]["dialogId"]
        reverse = suite.status(
            request(
                "POST", "/api/v1/dialogues/direct", cookies=b, json={"peerId": user_a}
            ),
            200,
        ).json()
        assert reverse["dialog"]["dialogId"] == dialog
        check("A-B and B-A create one canonical Direct through Gateway")
        path = f"/api/v1/dialogues/{dialog}/messages"
        send = {
            "clientMessageId": str(uuid.uuid7()),
            "text": "Привет из реального Identity",
        }
        first = suite.status(request("POST", path, json=send), 200).json()
        futures = [
            suite.executor.submit(request, "POST", path, json=send) for _ in range(8)
        ]
        assert all(suite.status(job.result(), 200).json() == first for job in futures)
        assert first["message"]["position"] == 1
        check("Eight concurrent retries keep one message ID and position")
        for index in range(3):
            suite.status(
                request(
                    "POST",
                    path,
                    cookies=b if index % 2 else a,
                    json={
                        "clientMessageId": str(uuid.uuid7()),
                        "text": f"Сообщение {index}",
                    },
                ),
                200,
            )
        page = suite.status(
            request("GET", path, cookies=b, params={"limit": 2}), 200
        ).json()
        old = list(page["items"])
        suite.status(
            request(
                "POST",
                path,
                json={
                    "clientMessageId": str(uuid.uuid7()),
                    "text": "После снимка истории",
                },
            ),
            200,
        )
        while page["nextCursor"]:
            page = suite.status(
                request(
                    "GET",
                    path,
                    cookies=b,
                    params={"limit": 2, "cursor": page["nextCursor"]},
                ),
                200,
            ).json()
            old.extend(page["items"])
        assert [item["position"] for item in old] == [1, 2, 3, 4]
        history = suite.status(request("GET", path, cookies=b), 200).json()["items"]
        assert [item["position"] for item in history] == [1, 2, 3, 4, 5]
        check("History pagination holds its upper position during a concurrent send")
        sync_items = []
        cursor = None
        while True:
            page = suite.status(
                request(
                    "GET",
                    "/api/v1/dialogues/sync",
                    cookies=b,
                    params={"limit": 2, **({"cursor": cursor} if cursor else {})},
                ),
                200,
            ).json()
            sync_items.extend(page["items"])
            cursor = page["cursor"]
            if not page["hasMore"]:
                break
        synced = [item["message"] for item in sync_items if item["message"]]
        assert {item["messageId"] for item in synced} == {
            item["messageId"] for item in history
        }
        assert len(synced) == 5
        assert (
            suite.status(
                request(
                    "GET",
                    "/api/v1/dialogues/sync",
                    cookies=b,
                    params={"cursor": cursor},
                ),
                200,
            ).json()["items"]
            == []
        )
        check(
            "Recipient HTTP sync returns every send once and resumes without duplicates"
        )
        cards = suite.status(
            request("GET", "/api/v1/dialogues/", cookies=b), 200
        ).json()["items"]
        assert [item["dialogId"] for item in cards] == [dialog]
        assert cards[0]["lastPosition"] == 5
        saved = suite.status(request("POST", "/api/v1/dialogues/saved"), 201).json()[
            "dialog"
        ]["dialogId"]
        suite.status(
            request("POST", f"/api/v1/dialogues/{saved}/messages", json=send), 409
        )
        suite.status(
            request(
                "POST",
                f"/api/v1/dialogues/{saved}/messages",
                json={
                    "clientMessageId": str(uuid.uuid7()),
                    "text": "Сохранённая заметка",
                },
            ),
            200,
        )
        check("Dialog card activity, Saved text and cross-dialog send-key conflict")
        suite.status(request("GET", path, cookies=c), 404)
        suite.status(request("GET", path, cookies={}), 401)
        suite.status(request("POST", path, json=send | {"actorId": user_b}), 422)
        suite.status(
            request("GET", "/api/v1/dialogues/sync", params={"cursor": cursor}), 400
        )
        check(
            "Foreign dialog, anonymous request, actor spoof and foreign cursor denied"
        )
        suite.dc("restart", "messages-dialogues-service")
        suite.eventually(
            lambda: (
                suite.request("GET", "/health/ready", service="api-gateway").status_code
                == 200
                and request("GET", path, cookies=b).status_code == 200
            ),
            "Messages restart",
            timeout=90,
        )
        assert suite.status(request("POST", path, json=send), 200).json() == first
        check("Messages process restart preserves the send result")
        # Role readiness must follow Cassandra while process liveness remains up.
        messages_url = (
            "http://" + suite.dc("port", "messages-dialogues-service", "8003").strip()
        )
        suite.dc("stop", "messages-cassandra")
        import httpx

        with httpx.Client(timeout=10, trust_env=False) as client:
            assert client.get(messages_url + "/health/live").status_code == 200
            assert client.get(messages_url + "/health/ready").status_code == 503
        suite.status(request("GET", path, cookies=b), 503)
        if m4:
            from check_messages_m4 import wait_role_health
            from m4_environment import MESSAGES_KAFKA_ROLES

            wait_role_health(suite, MESSAGES_KAFKA_ROLES, "unhealthy")
        suite.dc("start", "messages-cassandra")
        suite.eventually(
            lambda: request("GET", path, cookies=b).status_code == 200,
            "Cassandra reconnect",
            timeout=180,
        )
        assert suite.status(request("POST", path, json=send), 200).json() == first
        if m4:
            wait_role_health(suite, MESSAGES_KAFKA_ROLES, "healthy")
        check("Cassandra outage gives 503 and recovers without losing accepted text")
        if m2:
            from check_messages_m2 import check_message_changes

            check_message_changes(suite)
            check("M2 edit, delete and late replay in Direct, Saved and Group")

        if m4:
            from check_messages_group_create import check as check_group_create
            from check_messages_group_history import check as check_group_history
            from check_messages_group_leave import check as check_group_leave
            from check_messages_group_membership import check as check_group_membership
            from check_messages_group_profile_outage import (
                check as check_group_profile_outage,
            )
            from check_messages_group_remove import check as check_group_remove
            from check_messages_group_text import check as check_group_text
            from check_messages_m3 import check as check_receipts
            from check_messages_m4 import check_browser, check_realtime

            for label, scenario in (
                ("create", check_group_create),
                ("membership", check_group_membership),
                ("leave", check_group_leave),
                ("remove", check_group_remove),
                ("text", check_group_text),
                ("history", check_group_history),
                ("Profile outage", check_group_profile_outage),
            ):
                scenario(directory)
                check(f"M1 Group {label} through Gateway")
            check_receipts(directory)
            check(
                "M3 Direct and Group ACK, readers pagination and removal through Gateway"
            )
            check_realtime(suite, edge_urls, check)
            if m4_browser:
                check_browser(suite, edge_urls, check)

        if m5:
            from check_messages_m5 import check_media

            owner_email, _ = suite.new_user("m5-owner")
            reader_email, reader_id = suite.new_user("m5-reader")
            outsider_email, _ = suite.new_user("m5-outsider")
            media_owner, media_reader, media_outsider = (
                suite.login(email)
                for email in (owner_email, reader_email, outsider_email)
            )
            media_direct = suite.status(
                request(
                    "POST",
                    "/api/v1/dialogues/direct",
                    cookies=media_owner,
                    json={"peerId": reader_id},
                ),
                201,
            ).json()["dialog"]["dialogId"]
            check_media(
                suite,
                check,
                media_owner,
                media_reader,
                media_outsider,
                media_direct,
                reader_id,
                ws_origin=edge_urls[0] if m4 else None,
            )

        images = {
            service: subprocess.check_output(
                [
                    "docker",
                    "image",
                    "inspect",
                    pinned.get(service, f"andruha/{service}:{tag}"),
                    "--format",
                    "{{.Id}}",
                ],
                text=True,
                timeout=30,
            ).strip()
            for service in build_services
            if m4 or m5 or service == "messages-dialogues-service"
        }
        (directory / "messages-results.json").write_text(
            json.dumps(
                {
                    "passed": len(checks),
                    "checks": checks,
                    "messages_image": pinned.get(
                        "messages-dialogues-service", f"andruha/messages-dialogues-service:{tag}"
                    ),
                    **({"candidate_images": pinned} if pinned else {}),
                    "messages_image_id": images["messages-dialogues-service"],
                    **({"images": images} if m4 or m5 else {}),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 0
    finally:
        try:
            if suite is not None:
                suite.executor.shutdown(wait=True)
            # Keep only non-secret readiness metadata and the relay's known event names.
            # Diagnostics must not mask the original E2E failure.
            try:
                relay_id = subprocess.check_output(
                    [*compose, "ps", "-q", "identity-relay"], text=True, timeout=15
                ).strip()
                if relay_id:
                    raw = subprocess.check_output(
                        ["docker", "inspect", "--format", "{{json .State.Health}}", relay_id],
                        text=True,
                        timeout=15,
                    )
                    health = json.loads(raw) or {}
                    relay_logs = subprocess.run(
                        [*compose, "logs", "--no-color", "identity-relay"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    ).stdout
                    known_events = (
                        "outbox_relay_starting",
                        "kafka_bootstrap_retry",
                        "kafka_broker_connected",
                        "outbox_relay_resources_released",
                        "outbox_relay_stopped_cleanly",
                    )
                    diag = {
                        "status": health.get("Status"),
                        "failing_streak": health.get("FailingStreak"),
                        "checks": [
                            {"exit_code": item.get("ExitCode"), "end": item.get("End")}
                            for item in health.get("Log", [])
                        ],
                        "event_counts": {event: relay_logs.count(event) for event in known_events},
                    }
                    (directory / "identity-relay-health.json").write_text(
                        json.dumps(diag, indent=2), encoding="utf-8"
                    )
            except (OSError, ValueError, subprocess.SubprocessError):
                print("Could not collect identity relay readiness metadata", flush=True)
            command([*compose, "ps", "--all", "--format", "json"], "containers")
            command([*compose, "logs", "--no-color", "messages-migrate"], "messages-migrate")
            command([*compose, "logs", "--no-color"], "all-containers")
            if m4 or m5:
                path = directory / "all-containers.log"
                output = path.read_text(encoding="utf-8", errors="replace")
                for secret in (
                    suite.secrets if suite is not None else m4_secrets | media_secrets
                ):
                    if secret:
                        output = output.replace(secret, "[redacted]")
                path.write_text(output, encoding="utf-8")
        finally:
            if not keep:
                command([*compose, "down", "--volumes"], "cleanup")
                (directory / "cleanup.json").write_text(
                    json.dumps({"containers_and_volumes_removed": True})
                )
            print(f"Messages E2E artifacts: {directory}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--m2", action="store_true")
    parser.add_argument(
        "--m5",
        action="store_true",
        help="verify uploads and attachments with real MinIO",
    )
    parser.add_argument(
        "--m4", action="store_true", help="run realtime checks through two WS nodes"
    )
    parser.add_argument(
        "--m4-browser",
        action="store_true",
        help="also run Chromium UI-07 (requires --m4)",
    )
    parser.add_argument(
        "--use-compose-images",
        action="store_true",
        help="reuse images already built from this checkout",
    )
    parser.add_argument("--candidate", help="use only the digests of a verified shadow manifest")
    args = parser.parse_args()
    if args.candidate and args.use_compose_images:
        parser.error("--candidate cannot be combined with --use-compose-images")
    if args.m4_browser and not args.m4:
        parser.error("--m4-browser requires --m4")
    raise SystemExit(
        run(
            keep=args.keep,
            m2=args.m2,
            m4=args.m4,
            m4_browser=args.m4_browser,
            m5=args.m5,
            use_compose_images=args.use_compose_images,
            candidate=args.candidate,
        )
    )
