"""Bounded Compose operations and evidence of which containers restarted."""

import re

from release_io import canonical_sha256, command, decode, require
from release_plan import ROLE

FORMAT = ('[{{json (index .Config.Labels "com.docker.compose.service")}},'
          '{{json .Id}},{{json .State.StartedAt}},{{json .Image}},{{json .RestartCount}}]')


def snapshot(project):
    require(re.fullmatch("[a-z0-9][a-z0-9_-]*", project), "Unexpected Compose project")
    ids = command("docker", "ps", "-aq", "--no-trunc", "--filter",
                  "label=com.docker.compose.project=" + project).decode().splitlines()
    require(ids and all(re.fullmatch("[0-9a-f]{64}", item) for item in ids),
            "Empty or invalid Compose inventory")
    rows = command("docker", "inspect", "--format", FORMAT, *ids)
    observed = {}
    for line in rows.splitlines():
        role, identifier, started, image, restarts = decode(line)
        require(ROLE.fullmatch(role) and role not in observed and identifier in ids,
                "Invalid or duplicate Compose role")
        observed[role] = [identifier, started, image, restarts]
    require(len(observed) == len(ids), "Incomplete inspection")
    return observed


def update(compose, group, timeout):
    require(group and len(group) == len(set(group)) and all(ROLE.fullmatch(n) for n in group),
            "Expected explicit, unique role names")
    compose("up", "-d", "--no-build", "--no-deps", "--pull", "never", "--wait",
            "--wait-timeout", str(timeout), *group)


def transition(before, after, targets):
    require(before.keys() == after.keys(), "Container inventory changed")
    changed = {role for role in before if before[role][0] != after[role][0]}
    require(set(targets) == changed, "Recreated roles differ from the plan")
    stable = {role: row for role, row in before.items() if role not in changed}
    require(all(row == after[role] for role, row in stable.items()),
            "Unexpected restart or image change outside the plan")
    return {"changed": sorted(changed), "unchanged": sorted(stable),
            "stable_sha256": canonical_sha256(stable)}
