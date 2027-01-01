"""Verify the exact signed service attempts for a read-only root candidate."""

import hashlib
import io
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone

import runtime_contract as runtime
from release_io import api, canonical_sha256, command, decode, read_artifact, require

# SHA of the reviewed publisher, independent of the current service workflow.
PUBLISHER_SHA = "8d32dd28b9e9f08996bd3d668002d0ef7fc8636f"


def ensure_fresh(started, now):
    require(timedelta(0) <= now - started < timedelta(days=1),
            "Security evidence expired or in the future")


def scan(image):
    """Refresh security without rebuilding, retagging or exposing scanner findings."""
    require(re.fullmatch(r"ghcr.io/yemeal/andruha-[a-z-]+@" + runtime.DIGEST, image),
            "Expected an immutable application image")
    args = ("trivy", "image", "--image-src", "docker", "--timeout", "5m", "--exit-code", "1")
    command(*args, "--scanners", "secret", image, timeout=360)
    command(*args, "--scanners", "vuln", "--pkg-types", "os,library",
            "--severity", "HIGH,CRITICAL", "--ignore-unfixed", image, timeout=360)


def select_manifest(items, attempt):
    matches = [item for item in items if re.fullmatch(
        "service-build-[0-9a-f]{64}-" + str(attempt), item["name"])]
    require(len(matches) == 1 and matches[0]["expired"] is False,
            "Missing or ambiguous signed manifest")
    return matches[0]


def validate_inputs(service, policy_sha, files, data):
    target = data["inputs"]["target"]
    require(target["args"]["BUILDKIT_SYNTAX"] == runtime.SYNTAX and all(
        key in runtime.BASES and ref == "docker-image://" + runtime.BASES[key]
        for key, ref in target["contexts"].items()), "Unreviewed builder or base")
    expected = runtime.fingerprint_from_files(files, service, target, policy_sha)
    require(canonical_sha256(expected) == canonical_sha256(data),
            "Git objects, policy or input fingerprint differ from signed build")


def inventory(path, commit):
    """Hash Git blobs in one batch, ignoring checkout filters and filesystem modes."""
    entries = command("git", "-C", path, "ls-tree", "-rz", commit).rstrip(b"\0").split(b"\0")
    files, blobs = {}, {}
    for entry in entries:
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        require(kind == b"blob" and mode in (b"100644", b"100755")
                and re.fullmatch(b"[a-f0-9]{40}", oid), "Unexpected Git tree entry")
        files[name.decode()] = (int(mode, 8) & 0o777, oid)
        blobs[oid] = None
    data = subprocess.run(["git", "-C", path, "cat-file", "--batch"], capture_output=True,
                          input=b"\n".join(blobs) + b"\n", timeout=120, check=True)
    stream = io.BytesIO(data.stdout)
    for oid in blobs:
        actual, kind, size = stream.readline().split()
        require(actual == oid and kind == b"blob", "Unexpected Git object")
        blobs[oid] = hashlib.sha256(stream.read(int(size))).hexdigest()
        require(stream.read(1) == b"\n", "Truncated Git object")
    require(not stream.read(), "Unexpected trailing Git objects")
    return {path: (mode, blobs[oid]) for path, (mode, oid) in files.items()}


def latest(service, commit, branch):
    require(branch in {"dev", "prod"} and re.fullmatch(runtime.PIN, commit),
            "Expected a release branch gitlink")
    runs = api(runtime.repository(service), "actions/workflows/ci.yml/runs?"
               f"event=push&branch={branch}&head_sha={commit}&per_page=1")["workflow_runs"]
    require(len(runs) == 1, "Missing CI on gitlink")
    run = runs[0]
    runtime.check_run(service, run)
    require(run["head_sha"] == commit and run["head_branch"] == branch
            and run["status"] == "completed" and run["conclusion"] == "success",
            "Wrong or unsuccessful push attempt")
    repo = runtime.repository(service)
    head = api(repo, f"branches/{branch}")
    require(head["protected"] is True, "Unprotected service branch")
    if head["commit"]["sha"] != commit:
        comparison = api(repo, f"compare/{commit}...{head['commit']['sha']}")
        require(comparison["status"] == "ahead", "Service commit outside protected branch")
    return run


def fetch_service(service, commit, branch):
    repo = runtime.repository(service)
    path = "services/frontend" if service == "frontend" else "services/backend/" + service
    run = latest(service, commit, branch)
    tree = command("git", "-C", path, "rev-parse", commit + "^{tree}").decode().strip()
    require(run["head_commit"]["tree_id"] == tree, "Build tree differs from gitlink")
    number = run["id"]
    result = api(repo, f"actions/runs/{number}/artifacts?per_page=100")
    items = result["artifacts"]
    require(result["total_count"] == len(items), "Incomplete artifact inventory")
    manifest = select_manifest(items, run["run_attempt"])
    inputs = [item for item in items if item["name"] == "runtime-inputs" and not item["expired"]]
    require(len(inputs) == 1, "Missing or duplicate build inputs")
    data = decode(read_artifact(repo, number, inputs[0], {"inputs.json"})["inputs.json"])
    validate_inputs(service, PUBLISHER_SHA, inventory(path, commit), data)
    require(manifest["name"] == f"service-build-{data['build_inputs_sha256']}-{run['run_attempt']}",
            "Manifest not bound to the exact inputs")
    require(os.environ["POLICY_SHA"] == PUBLISHER_SHA, "Unexpected publisher policy")
    image, origin = runtime.signed_document(service, run, manifest, data)
    runtime.pull(image)
    require(runtime.identity(latest(service, commit, branch)) == runtime.identity(run),
            "CI attempt changed during verification")
    return dict(image=image, source_commit=commit, source_tree=tree, build_run=origin,
                build_inputs_sha256=data["build_inputs_sha256"],
                verification_run=runtime.identity(run), provenance=runtime.invocation(service, run),
                verified_at=run["run_started_at"], artifact_sha256=manifest["digest"])
