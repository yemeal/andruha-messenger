"""Reconstruct the read-only shadow handoff on a clean runner before starting services."""

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from candidate_evidence import ensure_fresh
from release_candidate import compose_model, git, inputs_at, lock, overlay, renderer_version, role_owners
from release_io import canonical_sha256, decode, require


def check(directory, sha, fingerprint, run, attempt):
    doc = decode((directory / "release.lock.json").read_bytes())
    audit = doc["audit"]
    require(doc["shadow_only"] is True and doc["release_inputs_sha256"] == fingerprint
            and canonical_sha256(doc["content"]) == fingerprint
            and audit["root_commit"] == sha == git("rev-parse", "HEAD").decode().strip()
            and audit["root_tree"] == git("rev-parse", "HEAD^{tree}").decode().strip()
            and audit["run_id"] == run and audit["attempt"] == attempt,
            "Untrusted shadow candidate")
    ensure_fresh(datetime.fromisoformat(audit["scanned_since"]), datetime.now(timezone.utc))
    sources, files = inputs_at(sha)
    sources["frontend"] = sources.pop("web")
    images = {name: doc["content"]["roles"][name]["image"] for name in set(role_owners().values())}
    require(set(sources) == set(audit["services"]) and all(
        audit["services"][name]["source_commit"] == commit
        and audit["services"][name]["image"] == images[name] for name, commit in sources.items()
    ), "Gitlink or image changed")
    require(decode((directory / "images.json").read_bytes()) == overlay(images, smoke=True),
            "Unexpected Compose overrides")
    version = renderer_version()
    require(version == doc["content"]["compose_version"], "Docker Compose version changed")
    roles, resources = compose_model(images, smoke=False)
    test_roles, test_resources = compose_model(images, smoke=True)
    expected = lock(roles=roles, resources=resources, test_roles=test_roles,
                    test_resources=test_resources, schema=doc["content"]["schema"],
                    files=files, audit=audit, compose_version=version)
    for field, value in expected["content"].items():
        require(value == doc["content"].get(field), "Changed candidate input: " + field)
    require(expected == doc, "Unexpected candidate fields")


if __name__ == "__main__":
    check(Path(sys.argv[1]), os.environ["GITHUB_SHA"], os.environ["FINGERPRINT"],
          int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"]))
