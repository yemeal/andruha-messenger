"""Render a service CI migration against the verified revision of this checkout."""

import argparse
import hashlib
import json
import re
import subprocess as sp
from pathlib import Path

from release_io import require
from runtime_contract import ROOT, SERVICES, command

# These are the reviewed workflows before migration, not a rolling branch allowlist.
# If an upstream job changes, review its replacement and compare both job sets first.
SOURCE_WORKFLOWS = {
    "api-gateway": "sha256:51915c48e0a74bdafd3e70fda55eba10df24d363842d2868d413cc772b153dbc",
    "identity-service": "sha256:bf3951d4af384c3f8025964970de238ee1ca874f4509e65fbf06acce5975e47d",
    "link-preview-service": "sha256:2a7748c6483aeda7b67c6e527d8c28abc8f12c1a038a6310008d5b15adfa631e",
    "messages-dialogues-service": "sha256:3c4c91eecbe0fc69445a2d4582f3c3400e8aefa16174d51bbe3a4f8d687ebd93",
    "object-storage-service": "sha256:bc4538a9a8338a1fd682773eda59437b05e64a9e82bff750447edfa2fe741c51",
    "websocket-gateway-service": "sha256:f9d9c85ac252b8a3fd08caa32b48d51378850fded2d800f6d562de0df7c9e042",
    "frontend": "sha256:eb7161b2c82db9b4a523edeeb2efdc0c9cd70b7fbdd65e964be03f5895184320",
}


def render(p, pin):
    """Preserve existing business checks and replace the image build and handoff."""
    require(
        p.name in SERVICES and re.fullmatch("[a-f0-9]{40}", pin),
        "Unknown service or policy",
    )
    full = "yemeal/andruha-" + p.name
    target = ".github/workflows/ci.yml"
    old = sp.check_output(
        ["git", "-C", str(p), "show", "HEAD:" + target], text=True, encoding="utf-8"
    )
    require(
        "sha256:" + hashlib.sha256(old.encode("utf-8")).hexdigest()
        == SOURCE_WORKFLOWS[p.name],
        "Service workflow changed since review. Check all jobs before migration.",
    )
    require(
        "build-runtime@" not in old and "  runtime:\n" not in old, "Already migrated"
    )
    ci = old
    common = """    permissions:
      contents: read
      actions: read
      attestations: read
      packages: read
    outputs:
      digest: ${{ steps.runtime.outputs.digest }}
      key: ${{ steps.runtime.outputs.key }}
      origin: ${{ steps.runtime.outputs.origin }}
      reused: ${{ steps.runtime.outputs.reused }}
    steps:
      - name: Checkout repository
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
      - name: Resolve verified image or build once
        id: runtime
        uses: yemeal/andruha-messenger/.github/actions/build-runtime@PIN
""".replace("@PIN", "@" + pin)
    if p.name in ["link-preview-service", "frontend"]:
        ci = ci.replace(
            "jobs:\n",
            "env:\n  IMAGE_NAME: local/${{ github.event.repository.name }}:ci\njobs:\n",
        )
        if p.name == "link-preview-service":
            require(
                ci.count("      - run: docker build -t link-preview-ci .") == 1,
                "Unrecognised Link Preview build step",
            )
            ci = ci.replace(
                "  quality:\n    name: Quality and tests",
                "  quality:\n    name: Quality and tests\n    needs: build",
            )
            ci = ci.replace(
                "      - run: docker build -t link-preview-ci .",
                """      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333
        with:
          name: runtime-image
          path: ${{ runner.temp }}/image
      - name: Load and verify the checked runtime
        env:
          EXPECTED_DIGEST: ${{ needs.build.outputs.digest }}
        run: |
          set -Eeuo pipefail
          docker load -i "$RUNNER_TEMP/image/runtime-image.tar"
          test "$(docker image inspect --platform linux/amd64 "$IMAGE_NAME" --format '{{json .Descriptor}}' | jq -er '.digest')" = "$EXPECTED_DIGEST"
          docker tag "$IMAGE_NAME" link-preview-ci""",
            )
            needs = "secret-scan"
        else:
            needs = "secret-scan, quality"
        ci += (
            """
  build:
    name: Docker Build
    runs-on: ubuntu-latest
    needs: [NEEDS]
    timeout-minutes: 30
""".replace("NEEDS", needs)
            + common
        )
        if p.name == "frontend":
            ci += """      - uses: aquasecurity/setup-trivy@81e514348e19b6112ce2a7e3ecbafe19c1e1f567
        with:
          version: v0.77.0
      - name: Verify static runtime and scan the exact image
        run: |
          set -Eeuo pipefail
          docker run --rm --network none "$IMAGE_NAME" -t
          trivy image --image-src docker --scanners vuln --pkg-types os,library --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$IMAGE_NAME"
          trivy image --image-src docker --scanners secret --exit-code 1 "$IMAGE_NAME"
"""
    else:
        require(
            "docker/bake-action@" in ci and "Export built image" in ci,
            "Unexpected Docker build job",
        )
        start = ci.index("    steps:", ci.index("  build:\n"))
        end = re.search(r"^  [\w-]+:\n", ci[start:], re.MULTILINE).start() + start
        ci = ci[:start] + common + "\n" + ci[end:]
        line = '        run: docker image load --input "${RUNNER_TEMP}/image/runtime-image.tar"'
        require(ci.count(line) == 2, "Review image consumers before migration")
        ci = ci.replace(
            line,
            """        env:
          EXPECTED_DIGEST: ${{ needs.build.outputs.digest }}
        run: |
          set -Eeuo pipefail
          docker image load --input "${RUNNER_TEMP}/image/runtime-image.tar"
          test "$(docker image inspect --platform linux/amd64 "$IMAGE_NAME" --format '{{json .Descriptor}}' | jq -er '.digest')" = "$EXPECTED_DIGEST" """.rstrip(),
        )
    jobs = re.findall(r"^  ([a-z0-9-]+):\n    name: ", ci, re.MULTILINE)
    require(len(jobs) == len(set(jobs)) and "build" in jobs, "Ambiguous build jobs")
    require(
        all(
            j in jobs
            for j in re.findall(r"^  ([a-z0-9-]+):\n    name: ", old, re.MULTILINE)
        ),
        "Missing original job",
    )
    ci = (
        ci.rstrip()
        + """

  runtime:
    name: Runtime
    needs: [GATES]
    if: >-
      success() && github.event_name == 'push' && github.ref_protected &&
      github.repository == 'REPO' &&
      github.workflow_ref == format('{0}/.github/workflows/ci.yml@{1}', github.repository, github.ref) &&
      (github.ref == 'refs/heads/dev' || github.ref == 'refs/heads/prod')
    permissions:
      contents: read
      actions: read
      packages: write
      id-token: write
      attestations: write
    uses: yemeal/andruha-messenger/.github/workflows/publish-runtime.yml@PIN
    with:
      policy_sha: 'PIN'
      digest: ${{ needs.build.outputs.digest }}
      key: ${{ needs.build.outputs.key }}
      reused: ${{ needs.build.outputs.reused }}
      origin: ${{ needs.build.outputs.origin }}
""".replace("GATES", ", ".join(jobs))
        .replace("REPO", full)
        .replace("PIN", pin)
    )
    return ci


def verified_policy():
    root = Path(__file__).resolve().parents[2]
    sha = command("git", "rev-parse", "HEAD", cwd=root)
    require(
        not command(
            "git",
            "status",
            "--porcelain",
            "--",
            ".github/actions/build-runtime",
            ".github/workflows/publish-runtime.yml",
            "scripts/ci/runtime_contract.py",
            "scripts/ci/release_io.py",
            "scripts/ci/render_service_ci.py",
            cwd=root,
        ),
        "Shared policy has unpublished changes",
    )
    head = json.loads(command("gh", "api", f"repos/{ROOT}/branches/dev"))
    require(
        head["protected"] and head["commit"]["sha"] == sha,
        "Expected current protected root dev",
    )
    runs = json.loads(
        command(
            "gh",
            "api",
            f"repos/{ROOT}/actions/workflows/integration.yml/runs"
            f"?branch=dev&event=push&head_sha={sha}&per_page=1",
        )
    )["workflow_runs"]
    require(
        len(runs) == 1
        and runs[0]["head_sha"] == sha
        and runs[0]["conclusion"] == "success"
        and runs[0]["status"] == "completed",
        "Unverified root policy",
    )
    return sha


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", type=Path)
    parser.add_argument(
        "--out", type=Path, required=True, help="New file for manual review"
    )
    args = parser.parse_args()
    require(
        not command(
            "git",
            "status",
            "--porcelain",
            "--",
            ".github/workflows/ci.yml",
            cwd=args.service.resolve(),
        ),
        "Local CI changes must be reviewed before rendering",
    )
    rendered = render(args.service.resolve(), verified_policy())
    with args.out.open("x", encoding="utf-8", newline="\n") as file:
        file.write(rendered)
