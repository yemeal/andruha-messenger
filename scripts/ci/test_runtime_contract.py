"""Cross-repository acceptance checks for the shared service runtime."""

import tempfile
import unittest
from pathlib import Path

import runtime_contract as contract


class RuntimeTests(unittest.TestCase):
    def test_exact_inputs_include_dependencies_policy_and_platform(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "Dockerfile").write_bytes(b"FROM python-base")
            lock = root / "uv.lock"
            lock.write_bytes(b"version = 1")
            service = "identity-service"
            target = {
                "context": ".",
                "dockerfile": "Dockerfile",
                "target": "runtime",
                "platforms": ["linux/amd64"],
                "args": {"DEBIAN_SNAPSHOT": "20261228T000000Z"},
                "contexts": {
                    "python-base": "docker-image://python@sha256:" + "1" * 64,
                    "uv-tool": "docker-image://uv@sha256:" + "2" * 64,
                },
            }

            def key(policy="a" * 40):
                return contract.fingerprint(root, service, target, policy)[
                    "build_inputs_sha256"
                ]

            first = key()
            self.assertEqual(first, key())
            self.assertNotEqual(first, key("b" * 40))
            lock.write_bytes(b"version = 2")
            self.assertNotEqual(first, key())
            lock.write_bytes(b"version = 1")
            target["args"]["DEBIAN_SNAPSHOT"] = "20261229T000000Z"
            self.assertNotEqual(first, key())
            target["contexts"]["uv-tool"] = "docker-image://uv:latest"
            with self.assertRaises(ValueError):
                key()

    def test_publication_requires_all_service_jobs_from_one_attempt(self):
        names = [
            "Ruff Check",
            "Ruff Format",
            "Type Check",
            "Repository checks",
            "Unit tests",
            "Integration tests",
            "Coverage",
            "Dependency audit",
            "Secret scan",
            "Quality and tests",
            "Docker Build",
            "SAST (Semgrep)",
            "SCA (Trivy)",
            "Smoke tests",
            "Docker build and smoke test",
        ]
        jobs = [
            {"name": name, "run_id": 41, "run_attempt": 2, "conclusion": "success"}
            for name in names
        ]
        service = "object-storage-service"
        self.assertCountEqual(contract.gates(service, jobs, 41, 2), names)
        for override in (
            {"conclusion": "cancelled"},
            {"conclusion": "skipped"},
            {"conclusion": "failure"},
            {"run_attempt": 1},
            {"run_id": 42},
        ):
            with self.subTest(override=override), self.assertRaises(ValueError):
                contract.gates(service, [*jobs[:-1], {**jobs[-1], **override}], 41, 2)
        for bad in (jobs[:-1], jobs + jobs[:1]):
            with self.assertRaises(ValueError):
                contract.gates(service, bad, 41, 2)

    def test_reuse_keeps_origin_and_rejects_foreign_evidence(self):
        service = "api-gateway"
        digest = "sha256:" + "1" * 64
        image = "ghcr.io/yemeal/andruha-ci-api-gateway@" + digest
        origin = {"id": 4, "attempt": 2}
        data = {"inputs": {"service": service}, "build_inputs_sha256": "a" * 64}
        expected = {**data, "build_run": origin, "image": image}
        self.assertEqual(contract.reusable(service, data, expected), (image, origin))
        for change in (
            {"image": image.replace("api-gateway", "frontend")},
            {"build_inputs_sha256": "b" * 64},
            {"inputs": {"service": "frontend"}},
            {"build_run": {"id": 4, "attempt": 0}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                contract.reusable(service, data, {**expected, **change})

    def test_equal_verified_build_uses_digest_without_pushing_again(self):
        import os
        from unittest.mock import patch

        digest = "sha256:" + "4" * 64
        image = "ghcr.io/yemeal/andruha-ci-api-gateway@" + digest
        run = {"id": 50, "run_attempt": 1}
        names = [
            "Secret scan",
            "Docker Build",
            "SAST (Semgrep)",
            "SCA (Trivy)",
            "Smoke tests",
            "NGINX validation and smoke test",
        ]
        jobs = [
            {"name": name, "run_id": 50, "run_attempt": 1, "conclusion": "success"}
            for name in names
        ]
        with (
            patch.dict(
                os.environ,
                IMAGE_NAME="local/example:ci",
                REUSED=image,
                EXPECTED_DIGEST=digest,
            ),
            patch.object(contract, "active", return_value=run),
            patch.object(contract, "jobs_for", return_value=jobs),
            patch.object(contract, "local_digest", return_value=digest),
            patch.object(contract, "output") as output,
            patch.object(contract, "command") as command,
        ):
            contract.publish("api-gateway", Path("runtime"))
            output.assert_called_once_with(image=image)
            self.assertFalse(
                any(
                    "push" in call.args or "build" in call.args
                    for call in command.call_args_list
                )
            )
            with (
                patch.dict(os.environ, EXPECTED_DIGEST="sha256:" + "f" * 64),
                self.assertRaises(ValueError),
            ):
                contract.publish("api-gateway", Path("runtime"))
            self.assertEqual(output.call_count, 1)
