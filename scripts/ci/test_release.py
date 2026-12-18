"""Validate the production release model without accessing production resources."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("render_release", ROOT / "deploy/render-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseModelTests(unittest.TestCase):
    def test_release_preserves_runtime_configuration_and_removes_build_paths(self):
        names = (
            "api-gateway", "identity-service", "messages-dialogues-service", "user-profile-service",
            "object-storage-service", "websocket-gateway-service", "link-preview-service", "web",
        )
        images = {
            f"andruha/{name}:0.1.0": f"ghcr.io/example/andruha-production-{name}@sha256:{index:064x}"
            for index, name in enumerate(names, 1)
        }
        env = {
            "SITE_DOMAIN": "example.invalid",
            "LINK_PREVIEW_SERVICE_TOKEN": "disposable-preview-only",
            "YANDEX_STORAGE_BUCKET": "fixture-only",
            "OBJECT_STORAGE_S3_ACCESS_KEY": "disposable-uploader",
            "OBJECT_STORAGE_S3_SECRET_KEY": "disposable-uploader-key",
            "OBJECT_STORAGE_S3_READ_ACCESS_KEY": "disposable-reader",
            "OBJECT_STORAGE_S3_READ_SECRET_KEY": "disposable-reader-key",
            "COMPOSE_PROJECT_NAME": "ci-project",
            "ANDRUHA_NETWORK_NAME": "fixture-network",
        }
        command = ["docker", "compose", "-p", "andruha", "--project-directory", str(ROOT), "--profile", "messaging-realtime"]
        with patch.dict(os.environ, env), tempfile.TemporaryDirectory() as temporary:
            model = release.render(images, "a" * 40 + "-1-1")
            path = Path(temporary) / "compose.json"
            path.write_text(json.dumps(model), encoding="utf-8")
            original = command.copy()
            for file in release.COMPOSE_FILES:
                original.extend(("-f", str(ROOT / file)))
            config_args = ["config", "--no-path-resolution", "--format", "json"]
            expected = json.loads(subprocess.check_output([*original, *config_args], encoding="utf-8"))
            actual = json.loads(subprocess.check_output([*command, "-f", str(path), *config_args], encoding="utf-8"))

        for key in ("name", "volumes", "networks", "secrets", "configs"):
            self.assertEqual(expected[key], actual[key], key)
        self.assertEqual(expected["services"].keys(), actual["services"].keys())
        for name, service in actual["services"].items():
            with self.subTest(service=name):
                self.assertNotIn("build", service)
                self.assertNotIn("extends", service)
                old = expected["services"][name]
                self.assertEqual(old.get("environment"), service.get("environment"))
                self.assertEqual(old.get("depends_on"), service.get("depends_on"))
                if "build" in old:
                    self.assertEqual(images[old["image"]], service["image"])
                for mount in service.get("volumes", []):
                    self.assertFalse(mount.get("source", "").startswith("./services/"))
        self.assertEqual(images["andruha/web:0.1.0"], actual["services"]["web"]["image"])
        self.assertNotIn("/srv", [mount["target"] for mount in actual["services"]["web"]["volumes"]])


if __name__ == "__main__":
    unittest.main()
