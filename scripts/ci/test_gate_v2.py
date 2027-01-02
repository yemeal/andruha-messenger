"""A new branch or commit is acceptable only for independently verified matching inputs."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from candidate_evidence import latest
from release_io import canonical_sha256
import candidate_gate as gate


class GateTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.services = {name: {
            "source_commit": "a" * 40, "source_tree": "b" * 40,
            "image": f"ghcr.io/yemeal/andruha-ci-{name}@sha256:" + "1" * 64,
            "build_inputs_sha256": "2" * 64, "verification_run": {"id": 8, "attempt": 1},
        } for name in gate.SERVICES}
        content = {"root_inputs": {"overlays_sha256": "3" * 64, "policy_sha256": "4" * 64}}
        self.prior = {"run_id": 13, "attempt": 1, "services": self.services,
                      "fingerprint": canonical_sha256(content), "scanned_since": self.now}
        self.current = {
            "content": content, "release_inputs_sha256": canonical_sha256(content),
            "shadow_only": True, "audit": {
                "run_id": 14, "attempt": 1, "root_commit": "c" * 40, "branch": "prod",
                "services": deepcopy(self.services), "scanned_since": self.now.isoformat(),
            },
        }

    def test_merge_sha_and_verification_attempt_are_audit_fields(self):
        for record in self.current["audit"]["services"].values():
            record.update(source_commit="d" * 40, verification_run={"id": 99, "attempt": 2})
        self.assertEqual(gate.match(self.prior, self.current), self.prior["fingerprint"])

    def test_source_tree_build_inputs_or_image_change_requires_a_new_candidate(self):
        for key in ("image", "source_tree", "build_inputs_sha256"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                changed = deepcopy(self.current)
                changed["audit"]["services"]["identity-service"][key] = "different"
                gate.match(self.prior, changed)
        for doc in (self.current, self.prior):
            altered = deepcopy(doc)
            altered.get("audit", altered)["services"].pop("frontend")
            with self.assertRaises(ValueError):
                if doc is self.current:
                    gate.match(self.prior, altered)
                else:
                    gate.match(altered, self.current)

    def test_changed_overlay_or_policy_blocks_even_with_recomputed_hash(self):
        for field in ("policy_sha256", "overlays_sha256"):
            changed = deepcopy(self.current)
            changed["content"]["root_inputs"][field] = "9" * 64
            with self.assertRaises(ValueError):
                gate.match(self.prior, changed)
            changed["release_inputs_sha256"] = canonical_sha256(changed["content"])
            with self.assertRaises(ValueError):
                gate.match(self.prior, changed)

    def test_expired_scan_and_same_run_are_rejected(self):
        stale = self.now - timedelta(days=1)
        for item in ({"scanned_since": stale}, {"run_id": 14}):
            with self.assertRaises(ValueError):
                gate.match({**self.prior, **item}, self.current)
        self.current["audit"]["scanned_since"] = stale.isoformat()
        with self.assertRaises(ValueError):
            gate.match(self.prior, self.current)

    @patch("candidate_gate.inspect_run")
    @patch("candidate_gate.selected")
    @patch("candidate_gate.check_manifest")
    @patch("candidate_gate.check_head")
    @patch("candidate_gate.api")
    @patch("candidate_gate.git")
    def test_post_merge_requires_ancestry_and_rechecks_attempt_and_both_heads(
            self, git, api, check, manifest, selected, inspect):
        source, head = "a" * 40, "c" * 40
        git.return_value = head.encode()
        inspect.return_value = self.prior
        run = {"head_sha": head, "head_branch": "prod", "id": 14, "run_attempt": 1,
               "path": ".github/workflows/cicd-v2-shadow.yml", "event": "push"}
        dev = {"commit": {"sha": source}, "protected": True}
        env = dict(GITHUB_REF_NAME="prod", GITHUB_REF="refs/heads/prod",
                   GITHUB_RUN_ID="14", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=head,
                   GITHUB_REF_PROTECTED="true", GITHUB_REPOSITORY=gate.REPO,
                   FINGERPRINT=self.current["release_inputs_sha256"])
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, env):
            root = Path(work)
            (root / "release.lock.json").write_text(json.dumps(self.current), encoding="utf-8")
            (root / "images.json").write_text("{}", encoding="utf-8")
            api.side_effect = [run, dev]
            selected.return_value = (13, 1)
            self.assertEqual(gate.verify(root, None)["fingerprint"], self.prior["fingerprint"])
            git.assert_any_call("merge-base", "--is-ancestor", source, head)
            inspect.assert_called_once_with(13, source)
            manifest.assert_called_once()
            self.assertEqual(check.call_args_list, [call(head, "prod"), call(source),
                                                    call(head, "prod")])
            api.side_effect = [run, dev]
            selected.side_effect = [(13, 1), (13, 2)]
            with self.assertRaisesRegex(ValueError, "superseded"):
                gate.verify(root, None)
            api.side_effect = [run, dev]
            selected.side_effect = [(13, 1), (13, 1)]
            check.side_effect = [None, None, ValueError("Superseded root prod")]
            with self.assertRaisesRegex(ValueError, "Superseded root prod"):
                gate.verify(root, None)
            os.environ["GITHUB_REF_PROTECTED"] = "false"
            with self.assertRaisesRegex(ValueError, "protected checkout"):
                gate.verify(root, None)

    @patch("candidate_gate.api")
    def test_latest_cancelled_candidate_never_falls_back_to_old_success(self, api):
        candidate = {"id": 13, "run_attempt": 1, "head_sha": "a" * 40,
                     "display_title": gate.TITLE, "status": "completed", "conclusion": "success"}
        api.return_value = {"workflow_runs": [
            {**candidate, "id": 15, "display_title": "Other operation"}, candidate,
        ]}
        self.assertEqual(gate.selected("a" * 40, 13), (13, 1))
        with self.assertRaises(ValueError):
            gate.selected("a" * 40, 12)
        for conclusion in ("cancelled", "failure", "skipped", None):
            api.return_value = {"workflow_runs": [
                {**candidate, "id": 14, "conclusion": conclusion}, candidate,
            ]}
            with self.assertRaises(ValueError):
                gate.selected("a" * 40, None)

    @patch("candidate_evidence.api")
    def test_prod_requires_its_own_successful_protected_push(self, api):
        name = "identity-service"
        repo = {"full_name": "yemeal/andruha-" + name}
        commit = "b" * 40
        run = {"head_sha": commit, "head_branch": "prod", "path": ".github/workflows/ci.yml",
               "head_commit": {"tree_id": "a" * 40}, "event": "push", "repository": repo,
               "head_repository": repo, "status": "completed", "conclusion": "success"}
        for branch, protected, ok in [("prod", True, True), ("dev", True, False),
                                      ("prod", False, False)]:
            api.side_effect = [{"workflow_runs": [{**run, "head_branch": branch}]},
                               {"protected": protected, "commit": {"sha": commit}}]
            if ok:
                self.assertEqual(latest(name, commit, "prod"), run)
            else:
                with self.assertRaises(ValueError):
                    latest(name, commit, "prod")
