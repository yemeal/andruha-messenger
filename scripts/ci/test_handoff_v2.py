"""Exercise the digest-only E2E handoff without starting containers."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from check_handoff import check
from release_io import canonical_sha256
from release_candidate import ROOT


def load_adapter():
    path = ROOT / "scripts/e2e/candidate_images.py"
    spec = importlib.util.spec_from_file_location("candidate_images", path)
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.path = self.directory / "release.lock.json"
        self.adapter = load_adapter()
        self.roles = {
            name: {"image": "ghcr.io/yemeal/andruha-ci-" + name + "@sha256:" + digest * 64}
            for name, digest in [("api-gateway", "1"), ("websocket-gateway-service", "2"),
                                 ("identity-service", "3")]
        }
        self.content = {"roles": self.roles, "platform": "linux/amd64",
                        "policy_version": "root-candidate-v2-1"}
        self.fingerprint = canonical_sha256(self.content)
        self.doc = {"shadow_only": True, "release_inputs_sha256": self.fingerprint,
                    "content": self.content, "audit": {}}
        self.write()

    def write(self):
        self.path.write_text(json.dumps(self.doc), encoding="utf-8")

    def test_isolated_profile_proxy_runs_on_the_verified_identity_runtime(self):
        proxy = {"image": "andruha/identity-service:local",
                 "entrypoint": ["python", "/e2e/profile_proxy.py"]}
        images = self.adapter.bind({"profile-proxy": proxy}, self.path)
        self.assertEqual(images["profile-proxy"], self.roles["identity-service"]["image"])
        self.assertEqual(proxy["image"], images["profile-proxy"])
        self.assertEqual(proxy["entrypoint"], ["python", "/e2e/profile_proxy.py"])

    def test_both_peers_use_the_pinned_runtime(self):
        services = {name: {"image": "andruha/previous:local"} for name in (
            "api-gateway", "api-gateway-peer", "websocket-gateway-service", "websocket-gateway-peer",
        )}
        images = self.adapter.bind(services, self.path)
        self.assertEqual(images["api-gateway-peer"], self.roles["api-gateway"]["image"])
        self.assertEqual(images["websocket-gateway-peer"],
                         self.roles["websocket-gateway-service"]["image"])
        self.assertTrue(all(spec["platform"] == "linux/amd64" for spec in services.values()))

    def test_changed_digest_or_build_field_rejected_before_application(self):
        services = {"api-gateway": {}, "websocket-gateway-service": {"build": "."}}
        with self.assertRaises(ValueError):
            self.adapter.bind(services, self.path)
        self.assertEqual(services["api-gateway"], {})
        self.roles["api-gateway"]["image"] = self.roles["websocket-gateway-service"]["image"]
        self.write()
        with self.assertRaises(ValueError):
            self.adapter.bind({"api-gateway": {}}, self.path)
        with self.assertRaises(ValueError):
            check(self.directory, "a" * 40, self.fingerprint, 1, 1)

    @patch("check_handoff.git", side_effect=[b"a" * 40, b"b" * 40])
    def test_evidence_from_another_attempt_cannot_be_substituted(self, _git):
        self.doc["audit"] = {"root_commit": "a" * 40, "root_tree": "b" * 40,
                             "run_id": 121, "attempt": 1}
        self.write()
        with self.assertRaisesRegex(ValueError, "Untrusted shadow candidate"):
            check(self.directory, "a" * 40, self.fingerprint, 121, 2)
