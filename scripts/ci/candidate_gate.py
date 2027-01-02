"""Independently compare the current signed composition with protected dev E2E.

The result is read-only until the production renderer and CD have migrated.
"""

import os
import re
from datetime import datetime, timezone
from pathlib import Path

from candidate_evidence import ensure_fresh
from release_candidate import PROFILE, check_head
from release_io import api, canonical_sha256, decode, require
from release_shadow import REPO, git
from runtime_contract import PIN, SERVICES as COMMON_SERVICES
from shadow_proof import check_manifest, inspect_run

SERVICES = COMMON_SERVICES | {PROFILE}
TITLE = "CI/CD v2 shadow / candidate"


def selected(head, requested):
    # Filter by operation, never by successful conclusion. A newer failed candidate wins.
    page = api(REPO, "actions/workflows/cicd-v2-shadow.yml/runs?"
               f"event=workflow_dispatch&branch=dev&head_sha={head}&per_page=100")
    run = next((r for r in page["workflow_runs"] if r["display_title"] == TITLE), None)
    require(run is not None and run["head_sha"] == head
            and run["status"] == "completed" and run["conclusion"] == "success"
            and (requested is None or requested == run["id"]),
            "Latest dev candidate is missing, superseded or unsuccessful")
    return run["id"], run["run_attempt"]


def match(prior, current):
    """Both inputs are verified separately against their own protected Git revisions."""
    audit = current["audit"]
    require(prior["run_id"] != audit["run_id"] and current["shadow_only"] is True,
            "Expected independent verification")
    now = datetime.now(timezone.utc)
    ensure_fresh(prior["scanned_since"], now)
    ensure_fresh(datetime.fromisoformat(audit["scanned_since"]), now)
    require(prior["fingerprint"] == current["release_inputs_sha256"]
            == canonical_sha256(current["content"]), "Release inputs differ from tested candidate")
    require(set(prior["services"]) == set(audit["services"]) == SERVICES,
            "Incomplete service inventory")
    for service in sorted(SERVICES):
        before, after = prior["services"][service], audit["services"][service]
        require(all(before[field] == after[field]
                    for field in ("source_tree", "build_inputs_sha256", "image")),
                "Different source tree, build inputs or image: " + service)
    return prior["fingerprint"]


def verify(directory, requested):
    head = git("rev-parse", "HEAD").decode().strip()
    branch = os.environ["GITHUB_REF_NAME"]
    number = int(os.environ["GITHUB_RUN_ID"])
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    require(branch in {"dev", "prod"} and os.environ["GITHUB_REF"] == "refs/heads/" + branch
            and os.environ["GITHUB_REF_PROTECTED"] == "true"
            and os.environ["GITHUB_SHA"] == head and os.environ["GITHUB_REPOSITORY"] == REPO,
            "Expected protected checkout")
    check_head(head, branch)
    run = api(REPO, f"actions/runs/{number}")
    require(run["head_sha"] == head and run["head_branch"] == branch
            and run["id"] == number and run["run_attempt"] == attempt
            and run["path"] == ".github/workflows/cicd-v2-shadow.yml"
            and (run["event"] == "workflow_dispatch"
                 or (branch == "prod" and run["event"] == "push")), "Wrong gate invocation")
    current = decode((directory / "release.lock.json").read_bytes())
    require(current["audit"]["branch"] == branch
            and current["release_inputs_sha256"] == os.environ["FINGERPRINT"],
            "Unexpected handoff from the verifier")
    # updated_at may still reflect job scheduling while this verification is running.
    check_manifest(current, decode((directory / "images.json").read_bytes()), run,
                   not_after=datetime.now(timezone.utc))
    dev = api(REPO, "branches/dev")
    source = dev["commit"]["sha"]
    require(dev["protected"] is True and re.fullmatch(PIN, source), "Untrusted dev ref")
    # Root promotion keeps the exact dev commit in the merge ancestry.
    git("merge-base", "--is-ancestor", source, head)
    candidate, expected_attempt = selected(source, requested)
    prior = inspect_run(candidate, source)
    require(prior["attempt"] == expected_attempt, "Changed E2E attempt")
    digest = match(prior, current)
    require(selected(source, candidate) == (candidate, expected_attempt), "E2E superseded")
    check_head(source)
    check_head(head, branch)
    return {"branch": branch, "root": head, "source": source, "run": candidate,
            "attempt": expected_attempt, "fingerprint": digest}


if __name__ == "__main__":
    value = os.environ.get("TESTED_RUN", "")
    require(not value or re.fullmatch("[1-9][0-9]*", value), "Expected a numeric run ID")
    result = verify(Path(os.environ["CANDIDATE"]), int(value) if value else None)
    print("Shadow only. No CD authorization.")
    print("Verified {branch} {root} against dev {source}, run {run}, attempt {attempt}.".format(**result))
    print("Fingerprint", result["fingerprint"])
