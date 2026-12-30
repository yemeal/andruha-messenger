"""Apply a role plan on an isolated rehearsal stack. No SSH or production entrypoint."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

from release_io import decode, require
from release_plan import plan


@contextmanager
def exclusive(path):
    # All locks are released by the OS even when the process disappears during up.
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def atomic(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as file:
        json.dump(value, file, sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    tmp.replace(path)


class Rehearsal:
    """A single durable record owns both confirmed pointers and the unconfirmed operation."""

    def __init__(self, directory: Path, stack):
        self.record = directory / "confirmed.json"
        self.lock = directory / "rollout.lock"
        self.stack = stack

    def initialize(self, release):
        with exclusive(self.lock):
            require(not self.record.exists(), "Existing confirmation cannot be overwritten")
            require(plan(release, release)["action"] == "noop", "Invalid initial model")
            self.stack.smoke(release)
            atomic(self.record, dict(current=release, previous=None, pending=[],
                                     observed=self.stack.observe()))

    def read(self):
        return decode(self.record.read_bytes())

    def _confirm(self, state, expected, touched, previous):
        self.stack.smoke(expected)
        observed = self.stack.observe()
        require(set(state["observed"]) == set(observed), "Unexpected container inventory")
        for name, old in state["observed"].items():
            if name not in touched:
                require(old == observed[name], f"Unplanned container change: {name}")
        atomic(self.record, dict(current=expected, previous=previous, pending=[], observed=observed))

    def _recover(self, state, changed):
        # Never roll a database schema backwards. Only restore roles already touched.
        for group in reversed(changed):
            self.stack.up(state["current"], group)
        self._confirm(state, state["current"], {r for group in changed for r in group},
                      state["previous"])

    def deploy(self, candidate):
        with exclusive(self.lock):
            state = self.read()
            actual = self.stack.observe()
            current = state["current"]
            drift = {r for r in set(actual) | set(state["observed"])
                     if actual.get(r) != state["observed"].get(r)}
            drift.update(r for group in state["pending"] for r in group)
            diff = plan(current, candidate, drift=drift)
            if diff["action"] == "blocked":
                return diff
            if drift:
                # Restore first. The caller must reevaluate a candidate on a clean stack.
                pending = state["pending"] or []
                extra = drift - {role for group in pending for role in group}
                if extra:
                    pending = [*pending, sorted(extra)]
                self._recover(state, pending)
                return diff
            if diff["action"] == "noop":
                self._confirm(state, candidate, set(), state["previous"])
                return diff

            # Validate dependencies and stage all required bytes before changing any role.
            self.stack.smoke(current)
            for image in diff["pull"]:
                self.stack.prefetch(image)
            touched = set()
            try:
                for group in diff["groups"]:
                    state["pending"].append(group)
                    atomic(self.record, state)
                    touched.update(group)
                    self.stack.up(candidate, group)
                self._confirm(state, candidate, touched, current)
            except Exception:
                self._recover(state, state["pending"])
                raise
            return diff
