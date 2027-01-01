"""Candidate input policy. No network, registry or running Compose project required."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from candidate_evidence import ensure_fresh, scan, select_manifest, validate_inputs
from release_io import canonical_sha256
from runtime_contract import BASES, SYNTAX
from release_candidate import freeze, lock, role_owners, EDGE, PROFILE, ROOT
from release_shadow import INFRA_ROLES, SCHEMAS, infra_pins


class SecurityTests(unittest.TestCase):
    def test_candidate_and_browser_use_the_same_supported_runner(self):
        source = (ROOT / ".github/workflows/cicd-v2-shadow.yml").read_text(encoding="utf-8")
        for job in ("candidate", "exercise"):
            block = source.split(f"\n  {job}:\n", 1)[1].split("\n    steps:", 1)[0]
            self.assertIn("\n    runs-on: ubuntu-24.04\n", block)

    def test_shadow_inspects_descriptors_and_shares_a_pinned_compose(self):
        source = (ROOT / ".github/workflows/cicd-v2-shadow.yml").read_text(encoding="utf-8")
        verifier, browser = source.split("\n  candidate:\n", 1)[1].split("\n  exercise:\n")
        before_pull = verifier.split("Authenticate to GHCR", 1)[0]
        self.assertRegex(before_pull, r"docker/setup-docker-action@[0-9a-f]{40}")
        self.assertIn('"containerd-snapshotter": true', before_pull)
        # Trivy uses the Docker API directly and must scan the same daemon as the CLI.
        self.assertIn("set-host: true", before_pull)
        for job in (verifier, browser):
            setup = job.split("Authenticate to GHCR", 1)[0].split("docker/setup-compose-action@", 1)
            self.assertEqual(len(setup), 2)
            self.assertRegex(setup[1], r"^[0-9a-f]{40}[^\n]*\n +with:\n +version: v5\.8\.1\n")

    def test_only_exact_unique_attempt_is_accepted(self):
        item = {"name": "service-build-" + "a" * 64 + "-2", "expired": False}
        self.assertEqual(select_manifest([item], 2), item)
        for items in ([], [item, item], [dict(item, expired=True)],
                      [dict(item, name=item["name"] + "0")]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                select_manifest(items, 2)

    def test_expired_or_future_scans_never_admit_a_candidate(self):
        now = datetime.now(timezone.utc)
        ensure_fresh(now - timedelta(hours=23), now)
        for delta in (timedelta(days=1), timedelta(seconds=-1)):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                ensure_fresh(now - delta, now)

    @patch("candidate_evidence.command")
    def test_both_secret_and_vulnerability_policies_are_blocking(self, run):
        image = "ghcr.io/yemeal/andruha-ci-frontend@sha256:" + "3" * 64
        scan(image)
        args = [call.args for call in run.call_args_list]
        self.assertEqual(len(args), 2)
        for call, scanner in zip(args, ("secret", "vuln")):
            self.assertEqual(call[-1], image)
            self.assertIn(scanner, call)
            self.assertEqual(call[call.index("--exit-code") + 1], "1")
        self.assertIn("--ignore-unfixed", args[1])
        self.assertIn("HIGH,CRITICAL", args[1])
        run.side_effect = ValueError("scan failed")
        with self.assertRaises(ValueError):
            scan(image)

    def test_foreign_builder_or_mutable_input_rejected_even_with_matching_hash(self):
        target = dict(context=".", dockerfile="Dockerfile", target="runtime",
                      platforms=["linux/amd64"], args={"BUILDKIT_SYNTAX": SYNTAX},
                      contexts={key: "docker-image://" + BASES[key]
                                for key in ("nginx-base", "node-base")})
        files = {"Dockerfile": (420, "2" * 64), "package-lock.json": (420, "3" * 64)}
        inputs = dict(service="frontend", policy_version="service-ci-v2-1", policy_sha="a" * 40,
                      target=target, context_sha256=canonical_sha256(files),
                      dockerfile_sha256="2" * 64, lock_sha256="3" * 64)

        def verify(**changes):
            data = {**inputs, **changes}
            validate_inputs("frontend", "a" * 40, files, {
                "inputs": data, "build_inputs_sha256": canonical_sha256(data),
            })

        verify()
        for change in (dict(policy_sha="c" * 40), dict(context_sha256="d" * 64),
                       dict(lock_sha256="b" * 64), dict(target=dict(target, contexts={})),
                       dict(target=dict(target, args={"BUILDKIT_SYNTAX": "latest"})),
                       dict(target=dict(target, platforms=["linux/arm64"]))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify(**change)


class CompositionTests(unittest.TestCase):
    def setUp(self):
        self.images = {name: "ghcr.io/yemeal/andruha-ci-" + name + "@sha256:" + "1" * 64
                       for name in set(role_owners().values())}
        self.images["web"] = EDGE
        self.model = {"services": {name: {"image": "local:old", "build": {"context": "."}}
                                   for name in role_owners()}}
        for name, repo in INFRA_ROLES.items():
            tag = next(t for t in infra_pins() if t.startswith(repo + ":"))
            self.model["services"][name] = {"image": tag}

    def test_every_role_is_pinned_and_shared_images_keep_distinct_config(self):
        self.model["services"]["identity-relay"]["command"] = ["relay"]
        roles = freeze(self.model, self.images)
        self.assertEqual(len(roles), 25)
        self.assertEqual(roles["identity-relay"]["image"], roles["identity-service"]["image"])
        self.assertNotEqual(roles["identity-relay"]["config_sha256"],
                            roles["identity-service"]["config_sha256"])
        self.assertEqual(roles[PROFILE]["image"], self.images[PROFILE])
        self.assertEqual(roles["web"]["image"], EDGE)
        self.assertNotEqual(roles["frontend"]["image"], EDGE)

    def test_unexpected_roles_unpinned_infra_and_wrong_package_fail(self):
        with self.assertRaises(ValueError):
            freeze(self.model, {**self.images, PROFILE: self.images["frontend"]})
        with self.assertRaises(ValueError):
            freeze(self.model, {**self.images, "web": "caddy:latest"})
        with self.assertRaises(ValueError):
            freeze({"services": {**self.model["services"], "unknown": {}}}, self.images)
        self.model["services"]["kafka"]["image"] = "apache/kafka:latest"
        with self.assertRaises(ValueError):
            freeze(self.model, self.images)

    def test_audit_metadata_does_not_change_fingerprint_but_test_policy_does(self):
        roles = freeze(self.model, self.images)
        args = dict(roles=roles, resources={}, test_roles=roles, test_resources={},
                    schema={k: "5" * 64 for k in SCHEMAS}, files={"policy": "a"},
                    compose_version="5.1.0",
                    audit={"root_commit": "a" * 40, "attempt": 1})
        old = lock(**args)
        self.assertTrue(old["shadow_only"])
        args["audit"] = {"root_commit": "b" * 40, "attempt": 2}
        self.assertEqual(old["release_inputs_sha256"], lock(**args)["release_inputs_sha256"])
        changed_tool = lock(**{**args, "compose_version": "5.2.0"})
        self.assertNotEqual(old["release_inputs_sha256"], changed_tool["release_inputs_sha256"])
        args["files"]["policy"] = "b"
        self.assertNotEqual(old["release_inputs_sha256"], lock(**args)["release_inputs_sha256"])
