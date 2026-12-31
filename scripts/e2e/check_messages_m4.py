"""Run the M4 public realtime scenarios on the current E2E project."""

import json
import subprocess
from uuid import uuid7

from environment import ROOT
from m4_environment import BROKER, MESSAGES_KAFKA_ROLES, WS_NODES


def run_node(suite, script, payload, *, cwd=ROOT, timeout=240):
    result = subprocess.run(
        ["node", str(script)],
        input=json.dumps(payload),
        capture_output=True,
        encoding="utf-8",
        cwd=cwd,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        error = result.stderr
        for secret in suite.secrets:
            if secret:
                error = error.replace(secret, "[redacted]")
        raise AssertionError(f"{script.name} failed:\n{error}")
    return result.stdout.strip()


def command_offsets(suite):
    output = suite.dc(
        "exec",
        "-T",
        BROKER,
        "/opt/kafka/bin/kafka-consumer-groups.sh",
        "--bootstrap-server",
        "localhost:19092",
        "--describe",
        "--group",
        "m4-messages-commands",
    )
    offsets = {}
    for row in output.splitlines():
        fields = row.split()
        if len(fields) >= 5 and fields[1] == "messaging.commands.v1":
            partition, committed, latest = fields[2:5]
            offsets[int(partition)] = (
                int(committed) if committed != "-" else None,
                int(latest),
            )
    if not offsets:
        raise AssertionError("Kafka has no command partition offsets to inspect")
    return offsets


def wait_role_health(suite, roles, status):
    observed = {}

    def roles_ready():
        output = suite.dc("ps", "--all", "--format", "json", *roles)
        entries = [json.loads(line) for line in output.splitlines() if line.strip()]
        if len(entries) == 1 and isinstance(entries[0], list):
            entries = entries[0]
        health = {entry["Service"]: entry.get("Health") for entry in entries}
        for role in roles:
            value = health.get(role)
            observed[role] = value if value in ("starting", "healthy", "unhealthy") else "unknown"
        return all(health.get(role) == status for role in roles)

    try:
        suite.eventually(
            roles_ready,
            f"{', '.join(roles)} readiness {status}",
            timeout=60,
        )
    except AssertionError:
        # Compose ps also contains commands and arbitrary labels. Export only known health states.
        print("Last role health:", json.dumps(observed, sort_keys=True), flush=True)
        raise


def check_realtime(suite, edge_urls, check):
    a, b, c = [suite.new_user(f"m4-realtime-{label}") for label in ("a", "b", "c")]
    sessions = [suite.login(actor[0]) for actor in (a, a, b, b, c)]
    payload = {
        "origins": edge_urls,
        "sessions": sessions,
        "users": {"b": b[1], "c": c[1]},
    }
    script = ROOT / "scripts" / "e2e" / "messages_m4.mjs"
    evidence = json.loads(run_node(suite, script, payload))
    check(
        "M4 WebSocket send, fan-out, receipts and reconnect through both edge instances"
    )

    dialog_id = evidence["dialogId"]
    run_node(
        suite,
        ROOT / "scripts" / "e2e" / "messages_typing.mjs",
        {
            "origins": edge_urls,
            "tokens": {
                "sender": sessions[0]["access_token"],
                "viewer": sessions[2]["access_token"],
            },
            "dialogId": dialog_id,
            "senderId": a[1],
        },
    )
    check("M4 typing reaches only a watching socket on the other gateway")
    path = f"/api/v1/dialogues/{dialog_id}/messages"

    def history():
        return suite.status(
            suite.request("GET", path, cookies=sessions[2]), 200
        ).json()["items"]

    def attempt(mode):
        return json.loads(
            run_node(suite, script, payload | {"mode": mode, "dialogId": dialog_id})
        )

    def contains(client_id):
        return any(item["clientMessageId"] == client_id for item in history())

    def visible():
        if evidence["messageId"] not in {item["messageId"] for item in history()}:
            raise AssertionError("persisted message is missing from HTTP history")
        page = suite.status(
            suite.request("GET", "/api/v1/dialogues/sync", cookies=sessions[2]), 200
        ).json()
        if not any(
            item["message"] and item["message"]["messageId"] == evidence["messageId"]
            for item in page["items"]
        ):
            raise AssertionError("persisted message is missing from HTTP sync")

    for node in WS_NODES:
        suite.urls[node] = "http://" + suite.dc("port", node, "8004").strip()

    def wait_ws_ready(status):
        suite.eventually(
            lambda: all(
                suite.request("GET", "/health/ready", service=node).status_code
                == status
                for node in WS_NODES
            ),
            f"both WS instances readiness HTTP {status}",
        )

    with suite.stopped("messages-kafka-consumer"):
        before = command_offsets(suite)
        queued = attempt("queued")
        paused = command_offsets(suite)
        advanced = [
            part
            for part, (_, tail) in paused.items()
            if tail > before.get(part, (None, 0))[1]
        ]
        if len(advanced) != 1:
            raise AssertionError("one command must advance exactly one partition")
        partition = advanced[0]
        if paused[partition][0] != before.get(partition, (None, 0))[0]:
            raise AssertionError(
                "committed offset advanced while the consumer was stopped"
            )
        if contains(queued["clientMessageId"]):
            raise AssertionError(
                "broker ACK exposed a durable result before Messages processed it"
            )
    suite.eventually(
        lambda: contains(queued["clientMessageId"]),
        "queued command after consumer restart",
    )
    target_offset = paused[partition][1]
    suite.eventually(
        lambda: command_offsets(suite)[partition][0] == target_offset,
        "Kafka command offset commits after the durable result",
    )
    check(
        "M4 broker ACK precedes the durable result and the restarted consumer resumes the command"
    )

    event_roles = (*MESSAGES_KAFKA_ROLES, "websocket-event-dispatcher")
    wait_role_health(suite, event_roles, "healthy")
    with suite.stopped(BROKER):
        wait_ws_ready(503)
        wait_role_health(suite, event_roles, "unhealthy")
        visible()
        unavailable = attempt("unavailable")
        if contains(unavailable["clientMessageId"]):
            raise AssertionError(
                "a command sent during broker outage unexpectedly persisted"
            )
    suite.dc("up", "-d", "--wait", BROKER, timeout=120)
    wait_ws_ready(200)
    wait_role_health(suite, event_roles, "healthy")
    visible()
    check("M4 HTTP history and sync remain available during Kafka outage and recovery")

    with suite.stopped("valkey"):
        wait_ws_ready(503)
        wait_role_health(suite, ("websocket-event-dispatcher",), "unhealthy")
        visible()
        missed = suite.status(
            suite.request(
                "POST",
                path,
                cookies=sessions[0],
                json={
                    "clientMessageId": str(uuid7()),
                    "text": "M4 HTTP send during Valkey outage",
                },
            ),
            200,
        ).json()["message"]["messageId"]
    suite.dc("up", "-d", "--wait", "valkey", timeout=120)
    wait_ws_ready(200)
    wait_role_health(suite, ("websocket-event-dispatcher",), "healthy")
    visible()
    recovery = suite.status(
        suite.request(
            "GET",
            "/api/v1/dialogues/sync",
            cookies=sessions[2],
        ),
        200,
    ).json()["items"]
    if not any(
        item["message"] and item["message"]["messageId"] == missed for item in recovery
    ):
        raise AssertionError(
            "the message accepted during Valkey outage did not reach HTTP sync"
        )
    check("M4 Valkey outage changes WS readiness while HTTP sync remains available")

    evidence.update(
        cases=5,
        valkeyRecoveryMessageId=missed,
        resumedCommandId=queued["commandId"],
        kafkaCommand={
            "partition": partition,
            "committedBefore": paused[partition][0],
            "committedAfter": target_offset,
        },
    )
    (suite.directory / "m4-results.json").write_text(
        json.dumps(evidence, indent=2), encoding="utf-8"
    )


def check_browser(suite, edge_urls, check):
    email, _ = suite.new_user("m4-browser-sender")
    _, peer_id = suite.new_user("m4-browser-peer")
    actor = suite.login(email)
    created = suite.status(
        suite.request(
            "POST",
            "/api/v1/dialogues/direct",
            cookies=actor,
            json={"peerId": peer_id},
        ),
        201,
    ).json()
    frontend = ROOT / "services" / "frontend"
    result = run_node(
        suite,
        frontend / "scripts" / "m4-browser.mjs",
        {
            "origins": edge_urls,
            "email": email,
            "password": suite.password,
            "peerId": peer_id,
            "dialogId": created["dialog"]["dialogId"],
        },
        cwd=frontend,
        timeout=300,
    )
    check(result)
