"""Exercise partial apply and recovery through a simulated Compose boundary."""

import copy
import tempfile
import unittest
from pathlib import Path

from release_plan import role_spec
from staging_rollout import Rehearsal, exclusive


def release(version):
    return {
        "resources": "0"*64,
        "schema": {"db": "1"*64},
        "roles": {name: role_spec({"image": f"local/{name}@sha256:" + version * 64,
                                   "depends_on": parents})
                  for name, parents in (("api", []), ("worker", ["api"]))},
    }


class Stack:
    def __init__(self):
        self.live = {"api": 1, "worker": 1}
        self.events = []
        self.failure = None

    def observe(self):
        return dict(self.live)

    def smoke(self, expected):
        self.events.append("smoke")
        if self.failure == "smoke" and expected == release("2"):
            raise RuntimeError("Not ready")

    def prefetch(self, image):
        self.events.append("pull")
        if self.failure == "pull" and "worker" in image:
            raise OSError("Unavailable")

    def up(self, candidate, group):
        self.events.append(group)
        for role in group:
            self.live[role] += 1
        if self.failure == "interrupt":
            raise KeyboardInterrupt
        if self.failure == "rollback" or (self.failure == "apply" and candidate == release("2")):
            raise RuntimeError("Compose failed")


class RolloutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.stack = Stack()
        self.rollout = Rehearsal(self.directory, self.stack)
        self.rollout.initialize(release("1"))
        self.stack.events.clear()

    def test_prefetch_precedes_all_switches_and_noop_is_smoke_only(self):
        self.rollout.deploy(release("2"))
        self.assertEqual(self.stack.events, ["smoke", "pull", "pull", ["api"], ["worker"], "smoke"])
        self.stack.events.clear()
        self.rollout.deploy(release("2"))
        self.assertEqual(self.stack.events, ["smoke"])
        self.assertEqual(self.rollout.read()["previous"], release("1"))

    def test_unavailable_second_digest_never_switches_a_role(self):
        self.stack.failure = "pull"
        before = self.rollout.read()
        with self.assertRaises(OSError):
            self.rollout.deploy(release("2"))
        self.assertEqual(self.rollout.read(), before)
        self.assertEqual(self.stack.events, ["smoke", "pull", "pull"])

    def test_rollback_only_touches_attempted_roles_in_reverse_order(self):
        for fault, expected in (("apply", [["api"], ["api"]]),
                                ("smoke", [["api"], ["worker"], ["worker"], ["api"]])):
            with self.subTest(fault):
                self.stack.events.clear()
                self.stack.failure = fault
                with self.assertRaises(RuntimeError):
                    self.rollout.deploy(release("2"))
                self.assertEqual([x for x in self.stack.events if isinstance(x, list)], expected)
                self.assertEqual(self.rollout.read()["current"], release("1"))
                self.assertEqual(self.rollout.read()["pending"], [])

    def test_interruption_and_failed_rollback_leave_a_recoverable_record(self):
        for fault, error in (("interrupt", KeyboardInterrupt), ("rollback", RuntimeError)):
            with self.subTest(fault):
                self.stack.failure = fault
                with self.assertRaises(error):
                    self.rollout.deploy(release("2"))
                restarted = Rehearsal(self.directory, self.stack)
                self.assertEqual(restarted.read()["pending"], [["api"]])
                self.stack.failure = None
                self.assertEqual(restarted.deploy(release("2"))["action"], "reconcile")
                self.assertEqual(restarted.read()["current"], release("1"))
                self.assertEqual(restarted.read()["pending"], [])

    def test_breaking_change_and_parallel_apply_cannot_modify_state(self):
        incompatible = copy.deepcopy(release("2"))
        incompatible["schema"]["db"] = "9" * 64
        self.assertEqual(self.rollout.deploy(incompatible)["action"], "blocked")
        with exclusive(self.rollout.lock), self.assertRaises(OSError):
            self.rollout.deploy(release("2"))
        self.assertEqual(self.stack.events, [])
