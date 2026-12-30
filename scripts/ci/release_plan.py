"""Compute a read-only role plan. Never print the Compose environment or credentials."""

import re
from graphlib import CycleError, TopologicalSorter

from release_io import canonical_sha256, require

IMAGE = re.compile(r"[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}")
HASH = re.compile("[0-9a-f]{64}")
ROLE = re.compile("[a-z][a-z0-9-]*")


def role_spec(service, *, kind="app", generation=0, active=True):
    """A local generation counter represents secret rotations without hashing secrets."""
    require("build" not in service and "extends" not in service, "Source-dependent role")
    require(kind in {"app", "infra", "once"} and type(active) is bool, "Invalid role")
    require(type(generation) is int and generation >= 0, "Invalid local generation")
    config = dict(service)
    image = config.pop("image")
    require(IMAGE.fullmatch(image), "Mutable image")
    return {
        "kind": kind, "active": active, "image": image,
        "depends_on": sorted(config.get("depends_on", {})),
        "config_sha256": canonical_sha256({"config": config, "generation": generation}),
    }


def order(roles):
    graph = TopologicalSorter()
    for name, spec in roles.items():
        require(ROLE.fullmatch(name) and IMAGE.fullmatch(spec["image"])
                and HASH.fullmatch(spec["config_sha256"])
                and spec["kind"] in {"app", "infra", "once"}
                and type(spec["active"]) is bool, "Invalid deployment role")
        if not spec["active"]:
            continue
        deps = spec["depends_on"]
        require(all(dep in roles and roles[dep]["active"] for dep in deps),
                "Unknown or disabled prerequisite")
        graph.add(name, *deps)
    graph.prepare()
    while graph.is_active():
        batch = sorted(graph.get_ready())
        yield batch
        graph.done(*batch)


def plan(current, candidate, *, drift=()):
    """Classify changes before pull. Any unreviewed migration requires a separate plan."""
    old, new = current["roles"], candidate["roles"]
    blockers = []
    if current["resources"] != candidate["resources"]:
        blockers.append("shared-resources")
    if set(old) != set(new):
        blockers.append("role-set")
    try:
        list(order(old))
        layers = list(order(new))
    except (CycleError, ValueError):
        layers = []
        blockers.append("invalid-dependency-graph-or-role")
    migrations = sorted(name for name in set(current["schema"]) | set(candidate["schema"])
                        if current["schema"].get(name) != candidate["schema"].get(name))
    if migrations:
        blockers.append("schema-review-required")
    changed, unchanged, infra, once = {}, [], [], []
    cached = {r["image"] for r in old.values() if r["active"] and r["kind"] != "once"}
    pull = set()
    for name in sorted(set(old) & set(new)):
        before, after = old[name], new[name]
        if (before["kind"], before["active"]) != (after["kind"], after["active"]):
            blockers.append("role-mode:" + name)
            continue
        if not after["active"]:
            continue
        reasons = []
        if before["image"] != after["image"]:
            reasons.append("image")
        if before["config_sha256"] != after["config_sha256"]:
            reasons.append("configuration")
        if before["depends_on"] != after["depends_on"]:
            reasons.append("dependencies")
        if after["kind"] == "once":
            # A different app digest alone does not mean the migration set changed.
            if set(reasons) - {"image"}:
                once.append(name)
            continue
        if not reasons:
            unchanged.append(name)
            continue
        if after["kind"] == "infra":
            infra.append(name)
            continue
        changed[name] = {"from": before["image"], "to": after["image"], "reasons": reasons}
        if after["image"] not in cached:
            pull.add(after["image"])
    if infra or once:
        blockers.append("infrastructure-or-migration-config")
    drift = sorted(set(drift))
    if any(name not in old or old[name]["kind"] != "app" for name in drift):
        blockers.append("unmanaged-drift")
    groups = [sorted(set(layer) & set(changed)) for layer in layers]
    action = "apply" if changed else "noop"
    if drift:
        action = "reconcile"
    if blockers:
        action = "blocked"
    return {
        "action": action, "blocked_by": blockers, "drift": drift,
        "groups": [group for group in groups if group] if action == "apply" else [],
        "pull": sorted(pull) if action == "apply" else [], "changed": changed,
        "unchanged": unchanged, "infrastructure": infra,
        "migrations": sorted(set(migrations) | set(once)),
    }
