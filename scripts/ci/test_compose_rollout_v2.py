"""Fail closed at the Compose boundary and keep diagnostics free of credentials."""

import unittest
from unittest.mock import patch

from compose_rollout import snapshot, transition, update
from release_io import canonical_sha256


class ComposeRolloutTests(unittest.TestCase):
    def setUp(self):
        self.rows = {
            "web": ["a" * 64, "2027-01-01", "sha256:" + "1" * 64, 0],
            "frontend": ["b" * 64, "2027-01-01", "sha256:" + "2" * 64, 0],
        }

    def test_only_selected_roles_are_updated_offline(self):
        calls = []
        update(lambda *args: calls.append(args), ["identity-service", "identity-relay"], 120)
        self.assertEqual(calls, [
            ("up", "-d", "--no-build", "--no-deps", "--pull", "never", "--wait",
             "--wait-timeout", "120", "identity-service", "identity-relay")])
        for bad in ([], ["-a"], ["web", "web"], ["foo bar"]):
            with self.assertRaises(ValueError):
                update(lambda *args: self.fail("unsafe up"), bad, 120)

    def test_changed_roles_must_actually_switch_and_other_roles_keep_id_and_start(self):
        new = {**self.rows, "frontend": ["c" * 64, "2027-01-02", "sha256:" + "2" * 64, 0]}
        result = transition(self.rows, new, {"frontend"})
        self.assertEqual(result["changed"], ["frontend"])
        self.assertEqual(result["unchanged"], ["web"])
        self.assertEqual(result["stable_sha256"], canonical_sha256({"web": self.rows["web"]}))
        for invalid in [self.rows, {**new, "web": [*new["web"][:3], 1]},
                        {**new, "web": [new["web"][0], "later", *new["web"][2:]]},
                        {"frontend": new["frontend"]}]:
            with self.assertRaises(ValueError):
                transition(self.rows, invalid, {"frontend"})

    @patch("compose_rollout.command")
    def test_snapshot_never_requests_environment_or_raw_inspect(self, command):
        command.side_effect = [("a" * 64 + "\n").encode(),
                               ('["web","' + 'a' * 64 + '","time","id",0]\n').encode()]
        self.assertEqual(snapshot("test-123"), {"web": ["a" * 64, "time", "id", 0]})
        self.assertIn("label=com.docker.compose.project=test-123", command.call_args_list[0].args)
        args = command.call_args_list[1].args
        self.assertIn("--format", args)
        self.assertNotIn(".Env", " ".join(args))
