"""Verify the User Profile pilot from a root gitlink. Never authorize a deployment."""

import argparse
import hashlib
import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from candidate_evidence import ensure_fresh, scan
from release_io import api, canonical_sha256, command, decode, read_artifact, require

REPO = "yemeal/andruha-user-profile-service"
SERVICE = "user-profile-service"
GITLINK = "services/backend/" + SERVICE
WORKFLOW = ".github/workflows/ci.yml"
POLICY = "service-ci-v2-pilot-1"
CHECKS = [
    "Ruff Check", "Ruff Format", "Type Check", "Repository checks", "Unit tests",
    "Integration tests", "Coverage", "Dependency audit", "Secret scan", "Quality and tests",
    "Docker Build", "SAST (Semgrep)", "SCA (Trivy)", "Smoke tests",
    "Docker build and smoke test", "Publish pilot runtime", "Registry smoke",
]
DIGEST = r"sha256:[0-9a-f]{64}"
IMAGE = r"ghcr\.io/yemeal/andruha-ci-user-profile-service@" + DIGEST


def validate_proof(*, document, run, jobs, branch, commit, tree, now):
    started = datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))
    ensure_fresh(started, now)
    return _validate_build(document=document, run=run, jobs=jobs, branch=branch,
                           commit=commit, tree=tree)


def _validate_build(*, document, run, jobs, branch, commit, tree):
    """Match the signed content to facts independently obtained by the superproject."""
    require(branch in {"dev", "prod"} and re.fullmatch("[a-f0-9]{40}", commit)
            and re.fullmatch("[a-f0-9]{40}", tree), "Invalid gitlink identity")
    require(run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO
            and run["workflow_id"] == 335699166 and run["path"] == WORKFLOW
            and run["event"] == "push" and run["head_branch"] == branch
            and run["head_sha"] == commit and run["head_commit"]["tree_id"] == tree
            and run["status"] == "completed" and run["conclusion"] == "success",
            "Wrong or unsuccessful service workflow")
    identity = {"id": run["id"], "attempt": run["run_attempt"]}
    require(sorted(job["name"] for job in jobs) == sorted([*CHECKS, "Attest pilot evidence"]),
            "Missing, duplicate or unreviewed service job")
    for job in jobs:
        require(job["run_id"] == run["id"] and job["run_attempt"] == run["run_attempt"]
                and job["status"] == "completed" and job["conclusion"] == "success",
                "Unsuccessful job or attempt mismatch")
    for key in ("build_run", "verification_run"):
        ref = document[key]
        require(set(ref) == {"id", "attempt"} and
                all(type(n) is int and n > 0 for n in ref.values()), "Invalid run reference")
    inputs = document["inputs"]
    require(inputs["policy_version"] == POLICY and all(
        re.fullmatch("[a-f0-9]{64}", inputs[key])
        for key in ("context_sha256", "dockerfile_sha256", "lock_sha256")
    ), "Invalid build inputs")
    target = inputs["target"]
    require(target["context"] == "." and target["dockerfile"] == "Dockerfile"
            and target["target"] == "runtime" and target["platforms"] == ["linux/amd64"]
            and set(target["contexts"]) == {"python-base", "uv-tool"}
            and all(re.fullmatch(r"docker-image://[^@\s]+@" + DIGEST, ref)
                    for ref in target["contexts"].values())
            and re.fullmatch(r"[^@\s]+@" + DIGEST, target["args"]["BUILDKIT_SYNTAX"])
            and re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", target["args"]["DEBIAN_SNAPSHOT"]),
            "Mutable or unsupported build input")
    require(re.fullmatch(IMAGE, document["image"]), "Unexpected GHCR package or digest")
    expected = dict(
        schema_version=1, repository=REPO, service=SERVICE, branch=branch,
        source_commit=commit, source_tree=tree, platform="linux/amd64",
        verification_run=identity, verified_at=run["run_started_at"],
        policy_version=POLICY, checks=CHECKS, build_inputs_sha256=canonical_sha256(inputs),
        provenance=f"https://github.com/{REPO}/actions/runs/{run['id']}/attempts/{run['run_attempt']}",
        image=document["image"], build_run=document["build_run"], inputs=inputs,
    )
    require(canonical_sha256(expected) == canonical_sha256(document), "Service manifest mismatch")
    return document["image"]


def check_signature(raw, run):
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "service-build.json"
        path.write_bytes(raw)
        results = decode(command(
            "gh", "attestation", "verify", str(path), "-R", REPO,
            "--deny-self-hosted-runners", "--signer-workflow", f"{REPO}/{WORKFLOW}",
            "--source-ref", "refs/heads/" + run["head_branch"],
            "--source-digest", run["head_sha"], "--format", "json",
        ))
    url = f"https://github.com/{REPO}/actions/runs/{run['id']}/attempts/{run['run_attempt']}"
    for result in results:
        predicate = result["verificationResult"]["statement"]["predicate"]
        if (predicate["runDetails"]["metadata"]["invocationId"] == url and
                predicate["buildDefinition"]["internalParameters"]["github"]["event_name"] == "push"):
            return
    raise ValueError("Attestation does not cover this push attempt")


def context_digest(commit):
    """Reconstruct checkout-index on Linux without executing or importing service code."""
    require(re.fullmatch("[0-9a-f]{40}", commit), "Invalid source commit")
    listing = command("git", "-C", GITLINK, "ls-tree", "-rz", commit)
    files = {}
    blobs = {}
    for item in listing.rstrip(b"\0").split(b"\0"):
        meta, name = item.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        require(kind == "blob" and mode in {"100644", "100755"}
                and re.fullmatch("[0-9a-f]{40}", oid), "Unsupported build context entry")
        if oid not in blobs:
            data = command("git", "-C", GITLINK, "cat-file", "blob", oid)
            blobs[oid] = hashlib.sha256(data).hexdigest()
        files[name.decode("utf-8")] = (int(mode, 8) & 0o777, blobs[oid])
    return canonical_sha256(files)


def verify_source(commit):
    """Read pinned Git objects without importing or executing code in the service."""
    def git(*args):
        return command("git", "-C", GITLINK, *args)

    tree = git("rev-parse", commit + "^{tree}").decode().strip()
    policy = decode(Path(__file__).with_name("profile-policy.json").read_bytes())
    for name, expected in policy.items():
        content = git("show", f"{commit}:{name}")
        require(hashlib.sha256(content).hexdigest() == expected, f"Unreviewed pilot input: {name}")
    lock = hashlib.sha256(git("show", f"{commit}:uv.lock")).hexdigest()
    return tree, policy["Dockerfile"], lock


def verify_pulled(image):
    """Docker reports OS and architecture on the image, even for a bare OCI descriptor."""
    records = decode(command("docker", "image", "inspect", "--platform", "linux/amd64", image))
    require(len(records) == 1 and records[0]["Descriptor"]["digest"] == image.split("@")[1]
            and records[0]["Os"] == "linux" and records[0]["Architecture"] == "amd64",
            "Pulled runtime mismatch")


def fetch_verified(branch, *, rescan=False):
    commit = command("git", "rev-parse", "HEAD:" + GITLINK).decode().strip()
    require(re.fullmatch("[0-9a-f]{40}", commit), "Invalid root gitlink")
    runs = api(REPO, f"actions/workflows/ci.yml/runs?event=push&branch={branch}"
                     f"&head_sha={commit}&per_page=1")["workflow_runs"]
    require(len(runs) == 1, "Missing CI on the exact service revision")
    run = runs[0]
    number = run["id"]
    attempt = run["run_attempt"]
    base = f"actions/runs/{number}"
    require(run["head_sha"] == commit and run["head_branch"] == branch
            and run["status"] == "completed" and run["conclusion"] == "success",
            "Latest CI on the gitlink is not successful")
    head = api(REPO, f"branches/{branch}")
    require(head["protected"] is True, "Unprotected service branch")
    if head["commit"]["sha"] != commit:
        comparison = api(REPO, f"compare/{commit}...{head['commit']['sha']}")
        require(comparison["status"] == "ahead", "Service commit outside protected branch")
    artifacts = api(REPO, base + "/artifacts?per_page=100")
    require(artifacts["total_count"] == len(artifacts["artifacts"]), "Incomplete artifact list")
    matches = [a for a in artifacts["artifacts"]
               if re.fullmatch(f"service-build-[a-f0-9]{{64}}-{attempt}", a["name"])]
    require(len(matches) == 1, "Expected exactly one pilot manifest for this attempt")
    tree, dockerfile_sha, lock_sha = verify_source(commit)
    raw = read_artifact(REPO, number, matches[0], {"service-build.json"})["service-build.json"]
    check_signature(raw, run)
    doc = decode(raw)
    require(doc["inputs"]["context_sha256"] == context_digest(commit),
            "Build context differs from pinned Git objects")
    require(doc["inputs"]["dockerfile_sha256"] == dockerfile_sha
            and doc["inputs"]["lock_sha256"] == lock_sha, "Build files do not match gitlink")
    require(matches[0]["name"] == f"service-build-{doc['build_inputs_sha256']}-{attempt}",
            "Artifact name does not match input identity")
    jobs = api(REPO, f"{base}/attempts/{attempt}/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]), "Incomplete job list")
    facts = dict(document=doc, jobs=jobs["jobs"], branch=branch, commit=commit, tree=tree)
    image = _validate_build(run=run, **facts)
    started = datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))
    if not rescan:
        ensure_fresh(started, datetime.now(timezone.utc))
    command("docker", "pull", "--platform", "linux/amd64", image, timeout=600)
    verify_pulled(image)
    if rescan:
        started = datetime.now(timezone.utc)
        scan(image)
    latest = api(REPO, f"actions/workflows/ci.yml/runs?event=push&branch={branch}"
                       f"&head_sha={commit}&per_page=1")["workflow_runs"]
    require(len(latest) == 1 and latest[0]["id"] == number, "Latest run changed during verification")
    _validate_build(run=latest[0], **facts)
    ensure_fresh(started, datetime.now(timezone.utc))
    return doc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("branch", choices=("dev", "prod"))
    try:
        proof = fetch_verified(parser.parse_args().branch)
        print(json.dumps({key: proof[key] for key in (
            "source_commit", "image", "verified_at", "build_inputs_sha256", "provenance",
        )}, indent=2))
    except (ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Pilot verification blocked: {error}\n")
