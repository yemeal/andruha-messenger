"""Compare successful v1 releases without trusting them as v2 evidence or contacting a VPS."""

import argparse
import functools
import hashlib
import json
import re
from pathlib import Path

from release_io import api, canonical_sha256, command, decode, read_artifact, require
from release_plan import order, plan, role_spec
from service_revisions import api as public_api

ROOT = Path(__file__).resolve().parents[2]
REPO = "yemeal/andruha-messenger"
FILES = {"release-id", "compose.json", "images.json", "broker.sh", "apply-release.sh"}
JOBS = {
    "Secret scan", "Link preview quality and tests", "Verify service CI", "Contract validation",
    "Messaging client", "Compose Build", "SCA (Trivy)", "SAST (Semgrep)", "Messaging M4 E2E",
    "Compose Smoke", "Compose build and smoke test", "Publish verified application images",
    "Deploy ndruha.ru",
}
APP_ROLES = {
    "api-gateway": ["api-gateway"],
    "identity-service": ["identity-service", "identity-registration-reconciler", "identity-relay"],
    "user-profile-service": ["user-profile-service"],
    "link-preview-service": ["link-preview-service"],
    "object-storage-service": ["object-storage-service"],
    "messages-dialogues-service": [
        "messages-dialogues-service", "messages-kafka-consumer", "messages-outbox-publisher",
        "messages-migrate",
    ],
    "websocket-gateway-service": ["websocket-gateway-service", "websocket-event-dispatcher"],
    "web": ["web"],
}
INFRA_ROLES = {
    "identity-cassandra": "cassandra", "identity-postgres": "postgres", "kafka": "apache/kafka",
    "messages-cassandra": "cassandra", "messages-keyspace": "cassandra",
    "messaging-kafka": "apache/kafka", "minio": "ghcr.io/projekt-manager-org/minio",
    "object-storage-postgres": "postgres", "profile-postgres": "postgres", "valkey": "valkey/valkey",
}
ONCE = {"messages-keyspace", "messages-migrate"}
SCHEMAS = ("identity-service", "user-profile-service", "object-storage-service",
           "messages-dialogues-service")


def git(*args):
    return command("git", "-C", str(ROOT), *args)


def inputs_at(commit):
    entries = git("ls-tree", "-r", "-z", commit).decode().strip("\0").split("\0")
    files, pins = {}, {}
    for entry in entries:
        meta, name = entry.split("\t", 1)
        mode, kind, oid = meta.split()
        if kind == "commit":
            app = "web" if name == "services/frontend" else name.removeprefix("services/backend/")
            pins[app] = oid
        else:
            files[name] = (mode, oid)
    require(set(pins) == set(APP_ROLES), "Unreviewed service inventory")

    def subset(prefixes):
        selected = {name: info for name, info in files.items() if name.startswith(prefixes)}
        require(selected, "Empty root input set")
        return canonical_sha256(selected)

    return pins, {
        "deployment_scripts_sha256": subset(("deploy/",)),
        "test_suite_sha256": subset(("scripts/e2e/", "contracts/")),
        "overlays_sha256": subset(("docker-compose", ".dockerignore")),
        "policy_sha256": subset((".github/", "scripts/ci/", ".gitmodules")),
    }


@functools.lru_cache(maxsize=32)
def schema_hash(service, commit):
    # Inspect the exact gitlink, including migrations located outside alembic/.
    repo = "yemeal/andruha-" + service
    response = public_api(f"repos/{repo}/git/trees/{commit}?recursive=1")
    require(response["truncated"] is False, "Incomplete service tree")
    entries = {item["path"]: item["sha"] for item in response["tree"]
               if item["type"] == "blob" and not item["path"].startswith("tests/")
               and re.search(r"(^|/)(alembic|migrations|cqltrack)([./]|$)|\.(sql|cql)$", item["path"])}
    require(entries, f"Unknown migration layout in {service}")
    return canonical_sha256(entries)


def freeze_roles(model, images, pins):
    """Keep only digests, hashes and dependency names. Never export server environment values."""
    roles = model["services"]
    owners = {role: app for app, names in APP_ROLES.items() for role in names}
    require(set(roles) == set(owners) | set(INFRA_ROLES), "Unexpected or missing Compose role")
    require(set(images) == set(APP_ROLES), "Incomplete application image set")
    result = {}
    for name, original in roles.items():
        spec = dict(original)
        if name in owners:
            owner = owners[name]
            expected = "ghcr.io/yemeal/andruha-production-" + owner + "@sha256:"
            require(spec["image"] == images[owner] and spec["image"].startswith(expected),
                    f"Image mapping mismatch for {name}")
            kind = "app"
        else:
            ref = pins.get(spec["image"])
            require(ref and ref.startswith(INFRA_ROLES[name] + "@sha256:"),
                    f"Unreviewed infrastructure image for {name}")
            spec["image"] = ref
            kind = "infra"
        profiles = set(spec.get("profiles", []))
        require(profiles <= {"local-minio", "unused-identity-cassandra", "messaging-realtime"},
                "Unreviewed Compose profile")
        result[name] = role_spec(spec, kind="once" if name in ONCE else kind,
                                 active=not profiles or "messaging-realtime" in profiles)
    list(order(result))
    return result


def make_lock(model, images, pins, sources, schema, files, audit):
    require(set(sources) == set(APP_ROLES) and set(schema) == set(SCHEMAS), "Incomplete source set")
    roles = freeze_roles(model, images, pins)
    resources = canonical_sha256({k: v for k, v in model.items() if k != "services"})
    content = {
        "schema_version": 1, "policy_version": "root-shadow-v2-1", "platform": "linux/amd64",
        "roles": roles, "resources": resources, "schema": schema, "root_inputs": files,
        "compose_config_sha256": canonical_sha256(model),
    }
    # Audit references may change on merge. All bytes under test stay in the content section.
    return {
        "shadow_only": True, "release_inputs_sha256": canonical_sha256(content),
        "content": content, "audit": {**audit, "gitlinks": sources},
    }


def infra_pins():
    entries = decode((ROOT / "deploy/staging/infra-images.json").read_bytes())
    pins = {row["repository"] + ":" + row["tag"]: row["repository"] + "@" + row["digest"] for row in entries}
    require(len(pins) == len(entries), "Duplicate infrastructure image")
    return pins


def descriptor(run_id):
    require(type(run_id) is int and run_id > 0, "Invalid run id")
    path = f"actions/runs/{run_id}"
    run = api(REPO, path)
    sha, attempt = run["head_sha"], run["run_attempt"]
    require(run["id"] == run_id and run["workflow_id"] == 335701017
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO
            and run["path"] == ".github/workflows/integration.yml" and run["event"] == "push"
            and run["head_branch"] == "prod" and re.fullmatch("[0-9a-f]{40}", sha)
            and run["status"] == "completed" and run["conclusion"] == "success",
            "Expected successful root Integration push to prod")
    git("merge-base", "--is-ancestor", sha, "origin/prod")
    jobs = api(REPO, f"{path}/attempts/{attempt}/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]) == len(JOBS)
            and {j["name"] for j in jobs["jobs"]} == JOBS and all(
                j["run_id"] == run_id and j["run_attempt"] == attempt
                and j["status"] == "completed" and j["conclusion"] == "success"
                for j in jobs["jobs"]), "Incomplete or mixed root attempt")
    artifacts = api(REPO, f"{path}/artifacts?name=production-release&per_page=100")
    require(artifacts["total_count"] == len(artifacts["artifacts"]) == 1, "Ambiguous release")
    artifact = artifacts["artifacts"][0]
    require(artifact["name"] == "production-release"
            and artifact["workflow_run"]["head_sha"] == sha, "Wrong release artifact")
    raw = read_artifact(REPO, run_id, artifact, FILES)
    require(raw["release-id"].decode().strip() == f"{sha}-{run_id}-{attempt}",
            "Release attempt mismatch")
    for name in ("broker.sh", "apply-release.sh"):
        require(raw[name] == git("show", f"{sha}:deploy/{name}"), "Deployment script mismatch")
    images = decode(raw["images.json"])
    require(set(images) == {f"andruha/{app}:0.1.0" for app in APP_ROLES}, "Invalid image map")
    sources, files = inputs_at(sha)
    audit = {
        "root_commit": sha, "root_tree": git("rev-parse", sha + "^{tree}").decode().strip(),
        "run_id": run_id, "attempt": attempt, "artifact_sha256": artifact["digest"],
        "descriptor_sha256": hashlib.sha256(raw["compose.json"]).hexdigest(),
    }
    return make_lock(
        decode(raw["compose.json"]),
        {app: images[f"andruha/{app}:0.1.0"] for app in APP_ROLES},
        infra_pins(),
        sources, {app: schema_hash(app, sources[app]) for app in SCHEMAS}, files, audit,
    )


def compare(previous, candidate, directory):
    old = descriptor(previous)
    new = old if candidate == previous else descriptor(candidate)
    git("merge-base", "--is-ancestor", old["audit"]["root_commit"], new["audit"]["root_commit"])
    diff = plan(old["content"], new["content"])
    diff["fingerprint_matches"] = old["release_inputs_sha256"] == new["release_inputs_sha256"]
    diff["changed_inputs"] = sorted(key for key in old["content"]["root_inputs"]
                                    if old["content"]["root_inputs"][key] != new["content"]["root_inputs"][key])
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in [("previous.lock.json", old), ("release.lock.json", new),
                       ("plan.json", {"shadow_only": True, **diff})]:
        (directory / name).write_text(json.dumps(data, sort_keys=True, indent=2) + "\n",
                                      encoding="utf-8")
    print(json.dumps({"shadow_only": True, "action": diff["action"], "groups": diff["groups"],
                      "fingerprint_matches": diff["fingerprint_matches"],
                      "migrations": diff["migrations"], "unchanged": diff["unchanged"],
                      "pull_count": len(diff["pull"]), "blocked_by": diff["blocked_by"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=int)
    parser.add_argument("candidate", type=int)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    compare(args.previous, args.candidate, args.out)
