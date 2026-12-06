"""Verify the public Compose configuration used to start messaging roles."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from environment import isolated_compose

ROOT = Path(__file__).resolve().parents[2]


def services(*profiles):
    compose = ["docker", "compose", "-f", str(ROOT / "docker-compose.yml")]
    for profile in profiles:
        compose.extend(("--profile", profile))
    result = subprocess.check_output(
        [*compose, "config", "--format", "json"], cwd=ROOT, encoding="utf-8"
    )
    return json.loads(result)["services"]


class RealtimeProfileTests(unittest.TestCase):
    def test_realtime_messages_roles_use_their_own_readiness_check(self):
        configured = services("messaging-realtime")
        for name, role in (
            ("messages-kafka-consumer", "consumer"),
            ("messages-outbox-publisher", "publisher"),
        ):
            with self.subTest(role=name):
                self.assertEqual(
                    configured[name].get("healthcheck", {}).get("test"),
                    ["CMD", "python", "-m", "app.entrypoints.messaging.health", role],
                )

    def test_isolated_project_wins_over_the_environment(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"COMPOSE_PROJECT_NAME": "other-project"}),
        ):
            directory = Path(temporary)
            project = "andruha-e2e-isolation-test"
            (directory / "manifest.json").write_text(json.dumps({"project": project}))
            (directory / "compose.json").write_text(
                json.dumps(
                    {
                        "name": project,
                        "services": {"fixture": {"image": "unused:test"}},
                    }
                )
            )
            result = subprocess.check_output(
                [*isolated_compose(directory), "config", "--format", "json"],
                encoding="utf-8",
            )
            self.assertEqual(json.loads(result)["name"], project)

    def test_realtime_profile_includes_the_messages_kafka_roles(self):
        configured = services("messaging-realtime")
        roles = {
            "messages-kafka-consumer": "app.entrypoints.messaging.consumer",
            "messages-outbox-publisher": "app.entrypoints.messaging.publisher",
        }
        for name, module in roles.items():
            with self.subTest(role=name):
                self.assertIn(name, configured.keys())
                service = configured[name]
                self.assertIn(module, service["command"])
                self.assertEqual(
                    service["image"], configured["messages-dialogues-service"]["image"]
                )
                self.assertEqual(
                    service["depends_on"]["messages-migrate"]["condition"],
                    "service_completed_successfully",
                )
        self.assertIn("websocket-event-dispatcher", configured.keys())

    def test_http_profile_can_run_without_messaging_kafka_roles(self):
        configured = services()
        self.assertIn("messages-dialogues-service", configured.keys())
        for name in (
            "messages-kafka-consumer",
            "messages-outbox-publisher",
            "websocket-event-dispatcher",
        ):
            self.assertNotIn(name, configured.keys())


if __name__ == "__main__":
    unittest.main()
