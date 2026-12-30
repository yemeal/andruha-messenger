"""Fault-injection scenarios constrained to the disposable profile Compose project."""

import json
import subprocess

from release_io import canonical_sha256, require
from release_plan import plan, role_spec
from staging_rollout import Rehearsal

MIGRATIONS = """
import hashlib, json
from pathlib import Path
paths = [Path('alembic.ini'), *sorted(Path('alembic').rglob('*.py'))]
assert any(p.parent.name == 'versions' for p in paths)
print(json.dumps({str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}))
"""


def digest(image):
    raw = subprocess.check_output(
        ["docker", "image", "inspect", "--platform", "linux/amd64", image,
         "--format", "{{json .Descriptor}}"], text=True
    )
    return json.loads(raw)["digest"]


class ProfileStack:
    def __init__(self, compose, env, state, verify, infrastructure, images):
        self.compose = compose
        self.env = env
        self.state = state
        self.verify = verify
        self.infrastructure = infrastructure
        self.images = {"local/profile@" + digest(tag): tag for tag in images}
        self.events = []
        self.probes = {}

    def model(self, tag, probe="ready"):
        ref = "local/profile@" + digest(tag)
        self.env.update(PILOT_IMAGE=tag, PILOT_PROBE=probe)
        # Exclude resolved test secrets. The only variable for this exercise is the probe.
        model = json.loads(self.compose("config", "--no-interpolate", "--format", "json").stdout)
        services = model.pop("services")
        roles = {name: role_spec(services[name], kind="infra") for name in ("db", "cache")}
        profile = services["profile"]
        profile["image"] = ref
        profile["healthcheck"]["test"] = [
            arg.replace("${PILOT_PROBE:-ready}", probe) for arg in profile["healthcheck"]["test"]
        ]
        roles["profile"] = role_spec(profile)
        self.probes[roles["profile"]["config_sha256"]] = probe
        schema = subprocess.check_output(
            ["docker", "run", "--pull=never", "--rm", "--network", "none", tag,
             "python", "-c", MIGRATIONS], text=True, timeout=30
        )
        return dict(roles=roles, schema={"profile": canonical_sha256(json.loads(schema))},
                    resources=canonical_sha256(model))

    def observe(self):
        return {name: self.state(name) for name in ("profile", "db", "cache")}

    def prefetch(self, image):
        self.events.append("check-local-digest")
        if image not in self.images:
            raise FileNotFoundError("Candidate unavailable in the isolated image store")
        require("local/profile@" + digest(self.images[image]) == image, "Local image changed")

    def up(self, release, group):
        require(group == ["profile"], "Rehearsal can only change the profile role")
        role = release["roles"]["profile"]
        image = self.images[role["image"]]
        self.env.update(PILOT_IMAGE=image, PILOT_PROBE=self.probes[role["config_sha256"]])
        require("local/profile@" + digest(image) == role["image"], "Unexpected local digest")
        for name, old in self.infrastructure.items():
            require(old == self.state(name), "Dependency drift")
        self.events.append("up:profile")
        self.compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "60",
                     "--no-deps", "--pull", "never", "profile")

    def smoke(self, release):
        self.events.append("smoke")
        self.verify(self.images[release["roles"]["profile"]["image"]], self.infrastructure)


def exercise(directory, previous, candidate, stack):
    import copy

    old = stack.model(previous)
    new = stack.model(candidate)
    failed = stack.model(previous, "deliberately-unavailable")
    require(plan(old, new)["action"] == "apply",
            "Use distinct profile images with the same migration set for --exercise-plan")
    rollout = Rehearsal(directory, stack)
    rollout.initialize(old)
    original = rollout.read()
    unavailable = copy.deepcopy(new)
    unavailable["roles"]["profile"]["image"] = "local/profile@sha256:" + "0" * 64
    try:
        rollout.deploy(unavailable)
    except FileNotFoundError:
        require(rollout.read() == original and stack.observe() == original["observed"],
                "Missing image changed stack")
    else:
        raise RuntimeError("Unavailable image must fail")

    update = rollout.deploy(new)
    require(update["groups"] == [["profile"]] and not update["migrations"], "Bad role plan")
    after = rollout.read()
    require(after["previous"] == old and after["current"] == new, "Bad confirmed pointers")
    marker = len(stack.events)
    repeat = rollout.deploy(new)
    require(repeat["action"] == "noop" and stack.events[marker:] == ["smoke"],
            "Expected smoke only on repeat")
    try:
        rollout.deploy(failed)
    except subprocess.CalledProcessError as error:
        if "unhealthy" not in error.stderr.lower():
            raise
        recovered = rollout.read()
        require(recovered["current"] == new and recovered["previous"] == old and
                not recovered["pending"], "Rollback was not confirmed")
    else:
        raise RuntimeError("Readiness fault did not fail deployment")

    # Simulate the effect of losing SSH after Compose switched, before commit.
    stack.up(old, ["profile"])
    restarted = Rehearsal(directory, stack)
    drift = restarted.deploy(old)
    require(drift["action"] == "reconcile" and drift["drift"] == ["profile"]
            and restarted.read()["current"] == new, "Failed to reconcile to last confirmation")
    stack.smoke(new)
    print(json.dumps({"events": stack.events, "missing_image": "preserved",
                      "updated": update["groups"], "repeat": repeat["action"],
                      "readiness_failure": "rolled back", "drift": drift["action"],
                      "unchanged": update["unchanged"], "migrations_after_startup": 0}))
