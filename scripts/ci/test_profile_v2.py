"""Root policy for the signed User Profile pilot, independent of service code."""

import copy
import unittest
from datetime import datetime, timezone

from profile_proof import validate_proof
from release_io import canonical_sha256


def example():
    repo = "yemeal/andruha-user-profile-service"
    sha = "1" * 40
    tree = "2" * 40
    started = "2026-12-29T04:23:00Z"
    path = ".github/workflows/ci.yml"
    names = [
        "Ruff Check", "Ruff Format", "Type Check", "Repository checks", "Unit tests",
        "Integration tests", "Coverage", "Dependency audit", "Secret scan",
        "Quality and tests", "Docker Build", "SAST (Semgrep)", "SCA (Trivy)",
        "Smoke tests", "Docker build and smoke test", "Publish pilot runtime", "Registry smoke",
    ]
    run = dict(id=102, run_attempt=2, event="push", status="completed", conclusion="success",
               workflow_id=335699166, path=path, head_sha=sha, head_branch="dev",
               run_started_at=started, head_commit={"tree_id": tree},
               head_repository={"full_name": repo}, repository={"full_name": repo})
    jobs = [dict(name=name, run_id=102, run_attempt=2, conclusion="success", status="completed")
            for name in [*names, "Attest pilot evidence"]]
    inputs = {
        "context_sha256": "a" * 64, "dockerfile_sha256": "b" * 64, "lock_sha256": "c" * 64,
        "policy_version": "service-ci-v2-pilot-1",
        "target": {
            "context": ".", "dockerfile": "Dockerfile", "target": "runtime",
            "platforms": ["linux/amd64"],
            "contexts": {"uv-tool": "docker-image://ghcr.io/astral-sh/uv@sha256:" + "d" * 64,
                         "python-base": "docker-image://python@sha256:" + "e" * 64},
            "args": {"APP_UID": "10001", "APP_GID": "10001",
                     "BUILDKIT_SYNTAX": "docker/dockerfile:1@sha256:" + "4" * 64,
                     "DEBIAN_SNAPSHOT": "20261228T000000Z"},
        },
    }
    doc = dict(schema_version=1, repository=repo, service="user-profile-service",
               source_commit=sha, source_tree=tree, branch="dev", verified_at=started,
               build_inputs_sha256=canonical_sha256(inputs), inputs=inputs,
               image="ghcr.io/yemeal/andruha-ci-user-profile-service@sha256:" + "7" * 64,
               platform="linux/amd64", build_run={"id": 102, "attempt": 2},
               verification_run={"id": 102, "attempt": 2}, checks=names,
               policy_version="service-ci-v2-pilot-1",
               provenance=f"https://github.com/{repo}/actions/runs/102/attempts/2")
    return dict(document=doc, run=run, jobs=jobs, branch="dev", commit=sha, tree=tree,
                now=datetime(2026, 12, 29, 5, tzinfo=timezone.utc))


class PilotTests(unittest.TestCase):
    def test_exact_attempt_is_accepted(self):
        facts = example()
        self.assertEqual(validate_proof(**facts), facts["document"]["image"])

    def test_deviations_are_rejected(self):
        for key, value in {
            "branch": "prod", "commit": "f" * 40, "tree": "a" * 40,
            "now": datetime(2026, 12, 30, 4, 23, tzinfo=timezone.utc),
        }.items():
            with self.subTest(key), self.assertRaises(ValueError):
                validate_proof(**{**example(), key: value})
        for key, changes in {
            "run": {"event": "pull_request", "workflow_id": 1, "path": "other.yml",
                    "status": "in_progress", "conclusion": "cancelled", "run_attempt": 3},
            "document": {"source_commit": "0"*40, "source_tree": "0"*40, "checks": [],
                         "image": "ghcr.io/yemeal/other@sha256:" + "4"*64,
                         "policy_version": "old", "verified_at": "2027-01-01T04:23:00Z",
                         "platform": "linux/arm64", "build_inputs_sha256": "a"*64},
        }.items():
            for field, value in changes.items():
                with self.subTest(key, field=field), self.assertRaises(ValueError):
                    facts = example()
                    facts[key][field] = value
                    validate_proof(**facts)

    def test_missing_duplicate_skipped_and_mixed_attempts_are_rejected(self):
        jobs = example()["jobs"]
        for bad in [jobs[:-1], jobs + [jobs[0]], *[
            [{**jobs[0], **delta}, *jobs[1:]]
            for delta in [{"run_attempt": 1}, {"conclusion": "skipped"},
                          {"conclusion": "cancelled"}, {"conclusion": "failure"}]
        ]]:
            with self.subTest(bad[0]), self.assertRaises(ValueError):
                validate_proof(**{**example(), "jobs": copy.deepcopy(bad)})
