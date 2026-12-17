"""Run Messages integration checks on disposable Cassandra and optional Kafka."""

import os
import socket
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def local_kafka():
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    controller_port = 19093 if port != 19093 else 19094
    name = "andruha-messages-kafka-" + uuid.uuid4().hex[:10]
    address = f"127.0.0.1:{port}"
    settings = {
        "KAFKA_NODE_ID": "1",
        "KAFKA_PROCESS_ROLES": "broker,controller",
        "KAFKA_CONTROLLER_QUORUM_VOTERS": f"1@localhost:{controller_port}",
        "KAFKA_LISTENERS": f"PLAINTEXT://:{port},CONTROLLER://:{controller_port}",
        "KAFKA_ADVERTISED_LISTENERS": f"PLAINTEXT://{address}",
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "PLAINTEXT:PLAINTEXT,CONTROLLER:PLAINTEXT",
        "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
        "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
        "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
        "KAFKA_HEAP_OPTS": "-Xms256m -Xmx512m",
    }
    run = [
        "docker",
        "run",
        "--detach",
        "--rm",
        "--name",
        name,
        "--publish",
        f"{address}:{port}",
    ]
    for key, value in settings.items():
        run.extend(("--env", f"{key}={value}"))
    subprocess.run([*run, "apache/kafka:3.9.2"], check=True, stdout=subprocess.DEVNULL)
    print(f"Disposable Kafka: {name}", flush=True)
    try:
        topics = [
            "docker",
            "exec",
            name,
            "/opt/kafka/bin/kafka-topics.sh",
            "--bootstrap-server",
            address,
        ]
        deadline = time.monotonic() + 120
        while subprocess.run(
            [*topics, "--list"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        ).returncode:
            if time.monotonic() >= deadline:
                raise TimeoutError("Disposable Kafka did not become ready")
            time.sleep(1)
        for topic in (
            "messaging.commands.v1",
            "messaging.events.v1",
            "messaging.commands.v1.dlq",
        ):
            subprocess.run(
                [
                    *topics,
                    "--create",
                    "--if-not-exists",
                    "--topic",
                    topic,
                    "--partitions",
                    "3",
                    "--replication-factor",
                    "1",
                ],
                check=True,
                timeout=30,
                stdout=subprocess.DEVNULL,
            )
        yield address
    finally:
        subprocess.run(
            ["docker", "rm", "--force", name], check=True, stdout=subprocess.DEVNULL
        )


def main() -> int:
    arguments = sys.argv[1:]
    kafka = "--kafka" in arguments
    if kafka:
        arguments.remove("--kafka")
    name = "andruha-messages-check-" + uuid.uuid4().hex[:10]
    started = False
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "--detach",
                "--rm",
                "--name",
                name,
                "--publish",
                "127.0.0.1::9042",
                "--tmpfs",
                "/var/lib/cassandra:rw,size=2048m",
                "--env",
                "MAX_HEAP_SIZE=1536M",
                "--env",
                "HEAP_NEWSIZE=256M",
                "cassandra:5.0.8-bookworm",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        started = True
        print(f"Disposable Cassandra: {name}", flush=True)
        deadline = time.monotonic() + 180
        while subprocess.run(
            [
                "docker",
                "exec",
                name,
                "cqlsh",
                "-e",
                "SELECT release_version FROM system.local;",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode:
            if time.monotonic() >= deadline:
                raise RuntimeError("Disposable Cassandra startup timed out")
            time.sleep(1)
        port = (
            subprocess.check_output(
                ["docker", "port", name, "9042/tcp"],
                text=True,
            )
            .strip()
            .rsplit(":", 1)[1]
        )
        environment = os.environ | {
            "MESSAGES_TEST_CASSANDRA_HOST": "127.0.0.1",
            "MESSAGES_TEST_CASSANDRA_PORT": port,
        }
        environment.pop("VIRTUAL_ENV", None)
        with local_kafka() if kafka else nullcontext() as bootstrap:
            if bootstrap:
                environment["MESSAGES_TEST_KAFKA_BOOTSTRAP"] = bootstrap
            if arguments:
                return subprocess.run(
                    ["uv", "run", "pytest", *arguments],
                    cwd=ROOT / "services/backend/messages-dialogues-service",
                    env=environment,
                    check=False,
                ).returncode
            return subprocess.run(
                [
                    sys.executable,
                    "scripts/codex-service.py",
                    "messages-dialogues-service",
                    "integration",
                ],
                cwd=ROOT,
                env=environment,
                check=False,
            ).returncode
    finally:
        if started:
            subprocess.run(
                ["docker", "rm", "--force", name],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


if __name__ == "__main__":
    raise SystemExit(main())
