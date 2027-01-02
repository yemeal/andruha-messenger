"""Audit two protected dev runs. This read-only comparison never authorizes CD."""

import argparse
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from candidate_evidence import PUBLISHER_SHA, ensure_fresh
from release_candidate import EDGE, check_head, overlay, role_owners
from release_io import api, canonical_sha256, decode, read_artifact, require
from release_shadow import INFRA_ROLES, REPO, SCHEMAS, git, infra_pins, inputs_at

WORKFLOW = ".github/workflows/cicd-v2-shadow.yml"
REQUIRED = {
    "Test release policy": {
        "Run python -m unittest discover -s scripts/ci -p 'test_*v2.py'",
        "Run python -m unittest discover -s scripts/ci -p 'test_runtime_contract.py'",
    },
    "Verify the eight signed builds and refresh image scans": {
        "Require platform-aware Docker and the containerd image store",
        "Check signed attempts, Git files, platform, migrations and Compose",
    },
    "Test the candidate by digest with disposable data": {
        "Validate the handoff and smoke the split Caddy and frontend",
        "Install Chromium test dependencies",
        "Exercise all messaging scenarios with isolated MinIO",
        "Confirm the tested root revision",
    },
}
RESULTS = {"messages-results.json", "cleanup.json"}
# The isolated M4/M5 project does not start the static site, edge, preview or legacy Cassandra.
E2E_ROLES = {
    name: name for name in (set(role_owners()) | set(INFRA_ROLES))
    - {"frontend", "web", "link-preview-service", "identity-cassandra"}
}
E2E_ROLES.update({
    "api-gateway-peer": "api-gateway",
    "websocket-gateway-peer": "websocket-gateway-service",
    "profile-proxy": "identity-service",
})


def coverage():
    return decode(Path(__file__).with_name("messaging-coverage.json").read_bytes())


def check_run(run, jobs, number, head):
    require(run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO
            and run["id"] == number and run["run_attempt"] > 0
            and run["path"] == WORKFLOW and run["event"] == "workflow_dispatch"
            and run["head_branch"] == "dev" and run["head_sha"] == head
            and run["status"] == "completed" and run["conclusion"] == "success",
            "Expected a successful shadow run on the current dev commit")
    for name, steps in REQUIRED.items():
        matches = [job for job in jobs if job["name"] == name]
        require(len(matches) == 1, "Missing or duplicate job: " + name)
        job, = matches
        require(job["run_id"] == number and job["run_attempt"] == run["run_attempt"]
                and job["head_sha"] == head and job["status"] == "completed"
                and job["conclusion"] == "success", "Unverified job: " + name)
        require(all(step["status"] == "completed" and step["conclusion"] == "success"
                    for step in job["steps"]), "Unsuccessful or skipped step in " + name)
        labels = [step["name"] for step in job["steps"]]
        for label in steps:
            require(labels.count(label) == 1, "Missing or duplicate step: " + label)


def select(items, run, kind):
    name = f"shadow-{kind}-{run['id']}-{run['run_attempt']}"
    found = [item for item in items if item["name"] == name]
    require(len(found) == 1 and found[0]["expired"] is False, "Missing or expired " + name)
    origin = found[0]["workflow_run"]
    require(origin["id"] == run["id"] and origin["head_branch"] == "dev"
            and origin["head_sha"] == run["head_sha"], "Artifact source changed")
    return found[0]


def check_result(result, cleanup, roles):
    expected = coverage()
    require(len(set(expected)) == len(expected) == result["passed"]
            and sorted(result["checks"]) == sorted(expected), "E2E coverage differs from v1")
    require(result["candidate_images"] == {
        name: roles[owner]["image"] for name, owner in E2E_ROLES.items()
    }, "Wrong E2E images or incomplete role inventory")
    require(cleanup["containers_and_volumes_removed"] is True, "Missing cleanup confirmation")


def check_local(path, temp, fingerprint):
    """Block an incomplete candidate before reporting successful E2E on the runner."""
    doc = decode(path.read_bytes())
    require(doc["shadow_only"] is True and doc["release_inputs_sha256"] == fingerprint
            and canonical_sha256(doc["content"]) == fingerprint, "Candidate changed during E2E")
    files = [p for name in RESULTS for p in temp.glob("andruha-identity-e2e-*/" + name)]
    require(len(files) == len(RESULTS) and {p.name for p in files} == RESULTS
            and len({p.parent for p in files}) == 1, "Missing, duplicate or mixed E2E reports")
    data = {p.name: decode(p.read_bytes()) for p in files}
    check_result(data["messages-results.json"], data["cleanup.json"], doc["content"]["roles"])


def check_manifest(doc, images, run, *, not_after=None):
    audit, content = doc["audit"], doc["content"]
    head = run["head_sha"]
    require(doc["shadow_only"] is True and content["schema_version"] == 1
            and content["policy_version"] == "root-candidate-v2-1"
            and content["publisher"] == PUBLISHER_SHA and content["platform"] == "linux/amd64"
            and doc["release_inputs_sha256"] == canonical_sha256(content)
            and audit["root_commit"] == head
            and audit["root_tree"] == git("rev-parse", head + "^{tree}").decode().strip()
            and audit["run_id"] == run["id"] and audit["attempt"] == run["run_attempt"],
            "Untrusted fingerprint, workflow or run attempt")
    sources, files = inputs_at(head)
    sources["frontend"] = sources.pop("web")
    require(files == content["root_inputs"] and set(sources) == set(audit["services"])
            and set(content["schema"]) == set(SCHEMAS), "Root inputs or gitlinks changed")
    refs = {"web": EDGE}
    for name, commit in sources.items():
        record = audit["services"][name]
        require(record["source_commit"] == commit and re.fullmatch(
            rf"ghcr[.]io/yemeal/andruha-ci-{re.escape(name)}@sha256:[a-f0-9]{{64}}",
            record["image"]), "Gitlink or image changed: " + name)
        refs[name] = record["image"]
    require(images == overlay(refs, smoke=True), "Smoke overlay changed")
    expected = {role: refs[owner] for role, owner in role_owners().items()}
    pins = infra_pins().values()
    for role, repo in INFRA_ROLES.items():
        expected[role], = (pin for pin in pins if pin.startswith(repo + "@"))
    for model in ("roles", "smoke_roles"):
        if model == "smoke_roles":
            expected.pop("messaging-kafka")
        require({name: spec["image"] for name, spec in content[model].items()} == expected,
                "Image inventory changed: " + model)
    started = datetime.fromisoformat(audit["scanned_since"])
    end = not_after if not_after is not None else datetime.fromisoformat(run["updated_at"])
    require(datetime.fromisoformat(run["run_started_at"]) <= started <= end,
            "Scan outside the run")
    return started


def inspect_run(number, head):
    path = f"actions/runs/{number}"
    run = api(REPO, path)
    attempt = run["run_attempt"]
    jobs = api(REPO, f"{path}/attempts/{attempt}/jobs?per_page=100")
    require(len(jobs["jobs"]) == jobs["total_count"], "Incomplete job inventory")
    check_run(run, jobs["jobs"], number, head)
    items = api(REPO, f"{path}/artifacts?per_page=100")["artifacts"]
    raw = read_artifact(REPO, number, select(items, run, "candidate"),
                        {"release.lock.json", "images.json"})
    doc = decode(raw["release.lock.json"])
    started = check_manifest(doc, decode(raw["images.json"]), run)
    reports = read_artifact(REPO, number, select(items, run, "results"), RESULTS, isolated=True)
    check_result(decode(reports["messages-results.json"]), decode(reports["cleanup.json"]),
                 doc["content"]["roles"])
    return {"run_id": number, "attempt": attempt, "scanned_since": started,
            "services": doc["audit"]["services"],
            "fingerprint": doc["release_inputs_sha256"]}


def equivalent(first, second):
    require(first["run_id"] != second["run_id"], "Two independent runs are required")
    now = datetime.now(timezone.utc)
    for result in (first, second):
        ensure_fresh(result["scanned_since"], now)
    require(first["fingerprint"] == second["fingerprint"], "Candidate inputs differ")
    return first["fingerprint"]


def compare(first, second):
    require(first > 0 and second > 0 and first != second, "Expected two distinct run IDs")
    head = git("rev-parse", "HEAD").decode().strip()
    check_head(head)
    records = [inspect_run(number, head) for number in (first, second)]
    for record in records:
        current = api(REPO, f"actions/runs/{record['run_id']}")
        require(current["run_attempt"] == record["attempt"] and current["status"] == "completed"
                and current["conclusion"] == "success", "Run changed during comparison")
    check_head(head)
    return equivalent(*records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="operation", required=True)
    modes.add_parser("check-local")
    pair = modes.add_parser("compare")
    pair.add_argument("first", type=int)
    pair.add_argument("second", type=int)
    args = parser.parse_args()
    if args.operation == "check-local":
        check_local(Path(os.environ["CANDIDATE"]) / "release.lock.json",
                    Path(os.environ["RUNNER_TEMP"]), os.environ["FINGERPRINT"])
        print(f"Verified {len(coverage())} checks, {len(E2E_ROLES)} isolated roles and cleanup.")
        return
    digest = compare(args.first, args.second)
    print(f"Shadow only, no deployment. Runs {args.first}, {args.second}. "
          f"{len(coverage())} checks, {len(E2E_ROLES)} isolated roles. Fingerprint {digest}")


if __name__ == "__main__":
    main()
