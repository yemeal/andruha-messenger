"""Negative checks for independently verifying two completed shadow runs."""

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from release_candidate import lock
from release_io import canonical_sha256, read_artifact
import shadow_proof as proof


class ProofTests(unittest.TestCase):
    def setUp(self):
        self.head = "a" * 40
        self.run = {
            "id": 10, "run_attempt": 2, "path": proof.WORKFLOW, "head_sha": self.head,
            "event": "workflow_dispatch", "head_branch": "dev", "status": "completed",
            "conclusion": "success", "repository": {"full_name": proof.REPO},
            "head_repository": {"full_name": proof.REPO},
        }
        self.jobs = [
            {"name": name, "head_sha": self.head, "run_id": 10, "run_attempt": 2,
             "status": "completed", "conclusion": "success",
             "steps": [{"name": step, "conclusion": "success", "status": "completed"}
                       for step in steps]}
            for name, steps in proof.REQUIRED.items()
        ]

    def test_only_exact_completed_attempt_from_trusted_dev(self):
        proof.check_run(self.run, self.jobs, 10, self.head)
        for key, value in (("id", 20), ("head_branch", "prod"), ("event", "pull_request"),
                           ("path", "other.yml"), ("head_sha", "b" * 40), ("run_attempt", 1),
                           ("head_repository", {"full_name": "other/repo"}),
                           ("conclusion", "failure"), ("status", "in_progress")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                proof.check_run({**self.run, key: value}, self.jobs, 10, self.head)

    def test_partial_rerun_skips_failures_duplicates_and_missing_steps_block(self):
        first, *rest = self.jobs
        invalid = [rest, self.jobs + [first], [{**first, "steps": []}, *rest],
                   [{**first, "run_attempt": 1}, *rest]]
        for status in ("skipped", "cancelled", "failure", "timed_out"):
            invalid.append([{**first, "conclusion": status}, *rest])
            step = {**first["steps"][0], "conclusion": status}
            invalid.append([{**first, "steps": [step, *first["steps"][1:]]}, *rest])
            extra = {"name": "Upload proof", "status": "completed", "conclusion": status}
            invalid.append([{**first, "steps": [*first["steps"], extra]}, *rest])
        for jobs in invalid:
            with self.assertRaises(ValueError):
                proof.check_run(self.run, jobs, 10, self.head)

    def test_coverage_and_roles_match_v1_even_if_report_count_looks_correct(self):
        roles = {role: {"image": f"example/{role}@sha256:" + "1" * 64}
                 for role in proof.E2E_ROLES.values()}
        pins = {name: roles[owner]["image"] for name, owner in proof.E2E_ROLES.items()}
        checks = proof.coverage()
        self.assertEqual(len(checks), 33)
        self.assertEqual(len(pins), 24)
        result = {"checks": checks, "passed": len(checks), "candidate_images": pins}
        cleanup = {"containers_and_volumes_removed": True}
        proof.check_result(result, cleanup, roles)
        for change in ({"checks": checks[:-1], "passed": len(checks) - 1},
                       {"checks": checks[1:] + [checks[1]]}, {"passed": len(checks) - 1},
                       {"candidate_images": {}},
                       {"candidate_images": {**pins, "profile-proxy": pins["api-gateway"]}}):
            with self.assertRaises(ValueError):
                proof.check_result({**result, **change}, cleanup, roles)
        with self.assertRaises(ValueError):
            proof.check_result(result, {"containers_and_volumes_removed": False}, roles)

    def test_artifacts_bound_to_attempt_and_source(self):
        archive = {"name": "shadow-results-10-2", "expired": False,
                   "workflow_run": {"id": 10, "head_sha": self.head, "head_branch": "dev"}}
        self.assertEqual(proof.select([archive], self.run, "results"), archive)
        for items in ([], [archive, archive], [{**archive, "name": "shadow-results-10-1"}],
                      [{**archive, "expired": True}], [{**archive, "workflow_run": {
                          **archive["workflow_run"], "head_sha": "c" * 40}}]):
            with self.assertRaises(ValueError):
                proof.select(items, self.run, "results")

    def test_runner_requires_one_matching_report_and_cleanup_before_success(self):
        roles = {role: {"image": f"example/{role}@sha256:" + "1" * 64}
                 for role in proof.E2E_ROLES.values()}
        pins = {name: roles[owner]["image"] for name, owner in proof.E2E_ROLES.items()}
        checks = proof.coverage()
        content = {"roles": roles}
        digest = canonical_sha256(content)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "release.lock.json"
            path.write_text(json.dumps({"content": content, "release_inputs_sha256": digest,
                                        "shadow_only": True}), encoding="utf-8")
            directory = root / "andruha-identity-e2e-temp1234"
            directory.mkdir()
            report = directory / "messages-results.json"
            report.write_text(json.dumps({"passed": len(checks), "checks": checks,
                                          "candidate_images": pins}), encoding="utf-8")
            with self.assertRaises(ValueError):
                proof.check_local(path, root, digest)
            (directory / "cleanup.json").write_text(
                '{"containers_and_volumes_removed": true}', encoding="utf-8")
            proof.check_local(path, root, digest)
            with self.assertRaises(ValueError):
                proof.check_local(path, root, "0" * 64)
            other = root / "andruha-identity-e2e-other"
            other.mkdir()
            (other / "cleanup.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                proof.check_local(path, root, digest)

    @patch("shadow_proof.git", return_value=b"tree")
    @patch("shadow_proof.inputs_at")
    def test_digest_overlay_policy_and_attempt_must_match_even_after_rehash(self, inputs, _git):
        refs = {name: f"ghcr.io/yemeal/andruha-ci-{name}@sha256:" + "1" * 64
                for name in set(proof.role_owners().values())}
        refs["web"] = proof.EDGE
        files = {"overlays_sha256": "2" * 64, "policy_sha256": "3" * 64}
        pins = {name: "4" * 40 for name in refs if name != "frontend"}
        inputs.side_effect = lambda _: (pins.copy(), files)
        services = {name: {"image": ref, "source_commit": "4" * 40}
                    for name, ref in refs.items() if name != "web"}
        images = proof.overlay(refs, smoke=True)
        full = proof.overlay(refs, smoke=False)
        ts = "2026-12-31T23:11:00+00:00"
        self.run.update(run_started_at=ts, updated_at=ts)
        doc = lock(roles=full["services"], resources={}, test_roles=images["services"],
                   test_resources={}, schema={k: "5" * 64 for k in proof.SCHEMAS}, files=files,
                   compose_version="5.8.1", audit={"root_commit": self.head, "root_tree": "tree",
                   "services": services, "run_id": 10, "attempt": 2, "scanned_since": ts})
        proof.check_manifest(doc, images, self.run)
        for path, replacement in [
            (("content", "root_inputs", "overlays_sha256"), "9" * 64),
            (("content", "root_inputs", "policy_sha256"), "8" * 64),
            (("content", "roles", "identity-relay", "image"), refs["frontend"]),
            (("audit", "attempt"), 1),
            (("audit", "services", "frontend", "source_commit"), "b" * 40),
        ]:
            altered = deepcopy(doc)
            node = altered
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = replacement
            altered["release_inputs_sha256"] = canonical_sha256(altered["content"])
            with self.subTest(path=path), self.assertRaises(ValueError):
                proof.check_manifest(altered, images, self.run)
        with self.assertRaises(ValueError):
            proof.check_manifest(doc, full, self.run)

    @patch("release_io.command")
    def test_results_must_be_in_one_isolated_directory(self, command):
        def read(prefix):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("andruha-identity-e2e-temp1234/cleanup.json", b"{}")
                archive.writestr(prefix + "/messages-results.json", b"{}")
            command.return_value = raw = data.getvalue()
            meta = {"id": 11, "workflow_run": {"id": 10}, "expired": False,
                    "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
                    "size_in_bytes": len(raw)}
            return read_artifact(proof.REPO, 10, meta, proof.RESULTS, isolated=True)

        self.assertEqual(set(read("andruha-identity-e2e-temp1234")), proof.RESULTS)
        for prefix in ("andruha-identity-e2e-another", "..", "a/b"):
            with self.assertRaises(ValueError):
                read(prefix)

    def test_repeated_run_or_changed_inputs_cannot_prove_equivalence(self):
        a = {"run_id": 10, "fingerprint": "a" * 64, "scanned_since": datetime.now(timezone.utc)}
        b = {**a, "run_id": 11}
        self.assertEqual(proof.equivalent(a, b), a["fingerprint"])
        for change in ({"run_id": 10}, {"fingerprint": "b" * 64},
                       {"scanned_since": a["scanned_since"] - timedelta(days=1)}):
            with self.assertRaises(ValueError):
                proof.equivalent(a, {**b, **change})
