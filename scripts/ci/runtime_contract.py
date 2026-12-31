"""Build, sign and reuse checked Andruha service runtimes on GitHub Actions."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from release_io import canonical_sha256 as sha
from release_io import decode, read_artifact, require

PLATFORM = "linux/amd64"
POLICY = "service-ci-v2-1"
ROOT = "yemeal/andruha-messenger"
PUBLISHER = ROOT + "/.github/workflows/publish-runtime.yml"
PYTHON = {
    "identity-service",
    "object-storage-service",
    "messages-dialogues-service",
    "link-preview-service",
}
RUST = "websocket-gateway-service"
GATEWAY = "api-gateway"
WEB = "frontend"
SERVICES = PYTHON | {RUST, GATEWAY, WEB}
DIGEST = r"sha256:[0-9a-f]{64}"
PIN = r"[0-9a-f]{40}"


def fingerprint(root, service, target, policy_sha):
    """Cover exported bytes, executable bits, resolved Bake target and pinned builder policy."""
    files = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), "Symlinks not supported")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = (
                path.stat().st_mode & 0o777,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return fingerprint_from_files(files, service, target, policy_sha)


def fingerprint_from_files(files, service, target, policy_sha):
    """Same input identity for the exported build and the root's independent Git inventory."""
    require(
        service in SERVICES and re.fullmatch(PIN, policy_sha),
        "Unknown service or policy",
    )
    require(
        target["platforms"] == [PLATFORM]
        and target["target"] == "runtime"
        and target["dockerfile"] == "Dockerfile"
        and target["context"] == ".",
        "Unsupported build target",
    )
    expected = (
        {"python-base", "uv-tool"}
        if service in PYTHON
        else {
            RUST: {"rust-base"},
            GATEWAY: {"nginx-base"},
            WEB: {"node-base", "nginx-base"},
        }[service]
    )
    require(
        set(target["contexts"]) == expected
        and all(
            re.fullmatch(r"docker-image://[^@\s]+@" + DIGEST, ref)
            for ref in target["contexts"].values()
        ),
        "Mutable base image",
    )
    if service in PYTHON or service == RUST:
        require(
            re.fullmatch(r"\d{8}T\d{6}Z", target["args"]["DEBIAN_SNAPSHOT"]),
            "Missing Debian snapshot",
        )
    lock = {WEB: "package-lock.json", RUST: "Cargo.lock", GATEWAY: None}.get(
        service, "uv.lock"
    )
    inputs = {
        "service": service,
        "policy_version": POLICY,
        "policy_sha": policy_sha,
        "context_sha256": sha(files),
        "dockerfile_sha256": files["Dockerfile"][1],
        "lock_sha256": files[lock][1] if lock else None,
        "target": target,
    }
    return {"inputs": inputs, "build_inputs_sha256": sha(inputs)}


IMAGE_JOBS = ["Docker Build", "SAST (Semgrep)", "SCA (Trivy)", "Smoke tests"]
PYTHON_JOBS = [
    "Ruff Check",
    "Ruff Format",
    "Type Check",
    "Repository checks",
    "Unit tests",
    "Integration tests",
    "Coverage",
    "Dependency audit",
]
RUST_JOBS = [
    "Rustfmt",
    "Clippy",
    "Type Check",
    "Repository checks",
    "Architecture",
    "Rust tests and coverage",
    "RustSec dependency audit",
]
PUBLISH_JOBS = ["Runtime / Publish", "Runtime / Registry smoke"]
ATTEST = "Runtime / Attest"


def gates(service, jobs, number, attempt, *, published=False, signed=False):
    """Match the service's complete independent gate set, including summaries."""
    require(service in SERVICES, "Unknown service")
    names = ["Secret scan"]
    if service == GATEWAY:
        names += IMAGE_JOBS + ["NGINX validation and smoke test"]
    elif service in (WEB, "link-preview-service"):
        names += ["Quality and tests", "Docker Build"]
    else:
        names += RUST_JOBS if service == RUST else PYTHON_JOBS
        names += ["Quality and tests", *IMAGE_JOBS, "Docker build and smoke test"]
    if published or signed:
        names += PUBLISH_JOBS
    if signed:
        names.append(ATTEST)
    for name in names:
        matches = [j for j in jobs if j["name"] == name]
        require(
            len(matches) == 1
            and matches[0]["run_id"] == number
            and matches[0]["run_attempt"] == attempt
            and matches[0]["conclusion"] == "success",
            "Unverified check: " + name,
        )
    require(
        all(j["name"] in names + PUBLISH_JOBS + [ATTEST] for j in jobs),
        "Review new jobs before publication",
    )
    return names


BASES = {
    "python-base": "docker.io/library/python:3.14-slim-bookworm@sha256:e08165d28f0b838b25aba0a791cbea74e5d7e1136c20b45652d70ce0e0663e2a",
    "uv-tool": "ghcr.io/astral-sh/uv:0.12.17@sha256:1194b357d63b7bea6c121d8eef5d08d29c26ffbcfc64ec5ebcefd642ea759edb",
    "nginx-base": "docker.io/library/nginx:1.30.7-alpine3.24@sha256:4d1d4ce08432dc7dfe4af762cb224ce6b5273ae878f41e020ea2425d02ea91a4",
    "rust-base": "docker.io/library/rust:1.100.1-slim-bookworm@sha256:58a798b00ab7ecb28e321b8ecab332730417120762c88fcaf145b7fe9ccf9abc",
    "node-base": "docker.io/library/node:24-bookworm-slim@sha256:1e2a191da7ef812346099744c3eabe9206ad21fdde53e9c2f5d2eaa76aeb60e0",
}
SYNTAX = "docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183"


def command(*args, cwd=None, timeout=180):
    result = subprocess.run(
        args, cwd=cwd, timeout=timeout, capture_output=True, check=False
    )
    require(result.returncode == 0, f"{args[0]} {args[1]} failed ({result.returncode})")
    return result.stdout.decode().strip()


def repository(service):
    require(service in SERVICES, "Unexpected service")
    return "yemeal/andruha-" + service


def runtime_ref(service, digest):
    require(service in SERVICES and re.fullmatch(DIGEST, digest), "Invalid runtime")
    return "ghcr.io/yemeal/andruha-ci-" + service + "@" + digest


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        for name, value in values.items():
            require(not re.search(r"[\n\r]", str(value)), "Invalid output")
            print(f"{name}={value}", file=file)


def freeze(service, work, policy_sha):
    context = work / "context"
    context.mkdir()
    command("git", "diff", "--cached", "--quiet", "HEAD", "--")
    command("git", "checkout-index", "--all", "--prefix=" + context.as_posix() + "/")
    return prepare_target(context, service, work, policy_sha)


def prepare_target(context, service, work, policy_sha):
    raw = json.loads(
        command(
            "docker",
            "buildx",
            "bake",
            "-f",
            "compose.build.yml",
            "--print",
            service,
            cwd=context,
        )
    )["target"][service]
    raw["platforms"] = [PLATFORM]
    raw["contexts"] = {
        name: "docker-image://" + BASES[name] for name in raw["contexts"]
    }
    raw.setdefault("args", {})["BUILDKIT_SYNTAX"] = SYNTAX
    if service in PYTHON or service == RUST:
        raw["args"]["DEBIAN_SNAPSHOT"] = "20261228T000000Z"
    if service == GATEWAY:
        raw["args"]["APK_PACKAGES_SHA256"] = (
            "085ae67ca75eed4eed55e4f431d714406d8878df1be6d60faed3021888f70f8b"
        )
    raw.setdefault("labels", {})["org.opencontainers.image.source"] = (
        "https://github.com/" + repository(service)
    )
    data = fingerprint(context, service, raw, policy_sha)
    (work / "target.json").write_text(
        json.dumps({"target": {service: raw}}), encoding="utf-8"
    )
    (work / "inputs.json").write_text(
        json.dumps(data, sort_keys=True), encoding="utf-8"
    )
    return data


def api(service, path):
    return json.loads(command("gh", "api", f"repos/{repository(service)}/{path}"))


def check_run(service, run):
    repo = repository(service)
    require(
        run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo
        and run["event"] == "push"
        and run["path"] == ".github/workflows/ci.yml"
        and run["head_branch"] in {"dev", "prod"}
        and re.fullmatch(PIN, run["head_sha"])
        and re.fullmatch(PIN, run["head_commit"]["tree_id"]),
        "Wrong CI provenance",
    )


def jobs_for(service, run):
    result = api(
        service,
        f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100",
    )
    require(result["total_count"] == len(result["jobs"]), "Incomplete job list")
    return result["jobs"]


def active(service):
    env = os.environ
    number, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
    run = api(service, f"actions/runs/{number}")
    check_run(service, run)
    branch = run["head_branch"]
    require(
        env["GITHUB_REF_PROTECTED"] == "true"
        and env["GITHUB_EVENT_NAME"] == "push"
        and env["GITHUB_REF"] == "refs/heads/" + branch
        and env["GITHUB_WORKFLOW_REF"]
        == repository(service) + "/.github/workflows/ci.yml@" + env["GITHUB_REF"]
        and run["id"] == number
        and run["run_attempt"] == attempt
        and run["head_sha"]
        == env["GITHUB_SHA"]
        == api(service, "git/ref/heads/" + branch)["object"]["sha"],
        "Not the current protected push",
    )
    return run


def identity(run):
    return {"id": run["id"], "attempt": run["run_attempt"]}


def invocation(service, run):
    return f"https://github.com/{repository(service)}/actions/runs/{run['id']}/attempts/{run['run_attempt']}"


def document(service, run, jobs, data, image, origin):
    check_run(service, run)
    inputs = data["inputs"]
    require(
        inputs["service"] == service
        and inputs["policy_version"] == POLICY
        and inputs["policy_sha"] == os.environ["POLICY_SHA"]
        and sha(inputs) == data["build_inputs_sha256"]
        and set(data) == {"inputs", "build_inputs_sha256"},
        "Foreign or modified inputs",
    )
    require(
        set(origin) == {"id", "attempt"}
        and all(type(n) is int and n > 0 for n in origin.values()),
        "Invalid build origin",
    )
    require(
        runtime_ref(service, image.split("@")[-1]) == image, "Wrong registry package"
    )
    return dict(
        schema_version=1,
        service=service,
        repository=repository(service),
        source_commit=run["head_sha"],
        source_tree=run["head_commit"]["tree_id"],
        branch=run["head_branch"],
        image=image,
        platform=PLATFORM,
        build_run=origin,
        verification_run=identity(run),
        policy_version=POLICY,
        checks=gates(service, jobs, run["id"], run["run_attempt"], published=True),
        verified_at=run["run_started_at"],
        provenance=invocation(service, run),
        **data,
    )


def local_digest(ref):
    records = json.loads(
        command("docker", "image", "inspect", "--platform", PLATFORM, ref)
    )
    require(
        len(records) == 1
        and records[0]["Os"] == "linux"
        and records[0]["Architecture"] == "amd64",
        "Wrong platform",
    )
    digest = records[0]["Descriptor"]["digest"]
    require(re.fullmatch(DIGEST, digest), "Missing descriptor")
    return digest


def pull(image):
    command("docker", "pull", "--platform", PLATFORM, image, timeout=600)
    require(local_digest(image) == image.split("@")[1], "Different GHCR manifest")


def reusable(service, data, doc):
    image = doc["image"]
    origin = doc["build_run"]
    require(
        doc["inputs"] == data["inputs"]
        and doc["build_inputs_sha256"] == data["build_inputs_sha256"]
        and service == data["inputs"]["service"]
        and image == runtime_ref(service, image.split("@")[-1])
        and set(origin) == {"id", "attempt"}
        and all(type(n) is int and n > 0 for n in origin.values()),
        "Foreign or modified runtime",
    )
    return image, origin


def signed_document(service, run, artifact, data):
    """Reuse only when the producing workflow signed exactly this push attempt."""
    check_run(service, run)
    jobs = jobs_for(service, run)
    gates(service, jobs, run["id"], run["run_attempt"], signed=True)
    require(
        run["status"] == "completed" and run["conclusion"] == "success",
        "Incomplete build",
    )
    branch = api(service, "branches/" + run["head_branch"])
    require(
        branch["protected"]
        and api(
            service, "compare/" + run["head_sha"] + "..." + branch["commit"]["sha"]
        )["status"]
        in ("ahead", "identical"),
        "Unprotected build",
    )
    with tempfile.TemporaryDirectory() as work:
        raw = read_artifact(
            repository(service), run["id"], artifact, {"service-build.json"}
        )["service-build.json"]
        file = Path(work) / "service-build.json"
        file.write_bytes(raw)
        results = json.loads(
            command(
                "gh",
                "attestation",
                "verify",
                str(file),
                "-R",
                repository(service),
                "--deny-self-hosted-runners",
                "--signer-workflow",
                PUBLISHER,
                "--signer-digest",
                data["inputs"]["policy_sha"],
                "--source-digest",
                run["head_sha"],
                "--source-ref",
                "refs/heads/" + run["head_branch"],
                "--format",
                "json",
            )
        )
        predicates = [
            r["verificationResult"]["statement"]["predicate"] for r in results
        ]
        require(
            any(
                p["runDetails"]["metadata"]["invocationId"] == invocation(service, run)
                and p["buildDefinition"]["internalParameters"]["github"]["event_name"]
                == "push"
                for p in predicates
            ),
            "Wrong signature identity",
        )
        doc = decode(raw)
    image, origin = reusable(service, data, doc)
    require(
        sha(doc) == sha(document(service, run, jobs, data, image, origin)),
        "Manifest mismatch",
    )
    return image, origin


def resolve(service, data):
    current = active(service)
    history = api(
        service, "actions/workflows/ci.yml/runs?event=push&status=success&per_page=100"
    )
    for run in history["workflow_runs"]:
        if (
            run["head_branch"] not in {"dev", "prod"}
            or run["id"] == current["id"]
            or run["head_commit"]["tree_id"] != current["head_commit"]["tree_id"]
        ):
            continue
        name = f"service-build-{data['build_inputs_sha256']}-{run['run_attempt']}"
        artifacts = api(
            service, f"actions/runs/{run['id']}/artifacts?name={name}&per_page=100"
        )
        valid = [
            a for a in artifacts["artifacts"] if a["name"] == name and not a["expired"]
        ]
        if not valid:
            continue
        require(
            len(valid) == 1 and valid[0]["size_in_bytes"] < 512 * 1024,
            "Ambiguous evidence",
        )
        image, origin = signed_document(service, run, valid[0], data)
        pull(image)
        command("docker", "tag", image, os.environ["IMAGE_NAME"])
        output(reused=image, origin=json.dumps(origin))
        print(f"Reused {image} from run {origin['id']}, attempt {origin['attempt']}")
        return
    print("No matching signed build. Build once for this push.")


def publish(service, work):
    run = active(service)
    gates(service, jobs_for(service, run), run["id"], run["run_attempt"])
    command(
        "docker",
        "image",
        "load",
        "--input",
        str(work / "runtime-image.tar"),
        timeout=600,
    )
    tag = os.environ["IMAGE_NAME"]
    digest = local_digest(tag)
    require(
        digest == os.environ["EXPECTED_DIGEST"], "Archive differs from checked image"
    )
    image = runtime_ref(service, digest)
    if os.environ["REUSED"]:
        require(os.environ["REUSED"] == image, "Unexpected reused image")
    else:
        dest = image.split("@")[0] + f":ci-{run['id']}-{run['run_attempt']}"
        command("docker", "tag", tag, dest)
        command("docker", "push", "--platform", PLATFORM, dest, timeout=600)
        registry = json.loads(
            command(
                "docker",
                "buildx",
                "imagetools",
                "inspect",
                dest,
                "--format",
                "{{json .Manifest}}",
            )
        )
        require(
            registry["digest"] == digest, "GHCR manifest differs from checked image"
        )
    output(image=image)
    print(image)


def smoke(service, image):
    require(image == runtime_ref(service, image.split("@")[-1]), "Wrong package")
    pull(image)
    probe(service, image)


def probe(service, image):
    args = ["docker", "run", "--rm", "--network", "none"]
    if service in PYTHON:
        command(
            *args,
            "--entrypoint",
            "python",
            image,
            "-c",
            "import app,ssl; ssl.create_default_context()",
        )
    elif service == GATEWAY:
        command(*args, image, "nginx", "-t")
    elif service == WEB:
        command(*args, image, "-t")
    if service in {RUST, GATEWAY, WEB, "link-preview-service"}:
        import time
        import urllib.request

        port = {RUST: 8004, "link-preview-service": 8006}.get(service, 8080)
        path = "/" if service == WEB else "/health/live"
        options = []
        if service == "link-preview-service":
            import secrets

            options = ["-e", "LINK_PREVIEW_SERVICE_TOKEN=" + secrets.token_hex(32)]
        container = command(
            "docker", "run", "--rm", "-d", "-p", f"127.0.0.1::{port}", *options, image
        )
        try:
            address = command("docker", "port", container, str(port) + "/tcp")
            require(
                re.fullmatch(r"127\.0\.0\.1:[0-9]+", address),
                "Expected loopback binding",
            )
            for attempt in range(30):
                try:
                    with urllib.request.urlopen(
                        f"http://{address}{path}", timeout=3
                    ) as response:
                        require(
                            response.status == 200 and response.read(1),
                            "Empty smoke response",
                        )
                        break
                except OSError:
                    require(
                        command(
                            "docker", "inspect", "-f", "{{.State.Running}}", container
                        )
                        == "true",
                        "Runtime exited before readiness",
                    )
                    if attempt == 29:
                        raise
                    time.sleep(1)
        finally:
            subprocess.run(
                ["docker", "stop", container],
                timeout=30,
                capture_output=True,
                check=False,
            )
    print("Verified runtime", image)


def main(action):
    service = os.environ["GITHUB_REPOSITORY"].removeprefix("yemeal/andruha-")
    require(repository(service) == os.environ["GITHUB_REPOSITORY"], "Wrong repository")
    work = Path(os.environ["RUNNER_TEMP"])
    if action == "freeze":
        data = freeze(service, work, os.environ["POLICY_SHA"])
        output(key=data["build_inputs_sha256"], service=service)
    elif action == "resolve":
        resolve(service, decode((work / "inputs.json").read_bytes()))
    elif action == "export":
        tag = os.environ["IMAGE_NAME"]
        command(
            "docker", "save", "-o", str(work / "runtime-image.tar"), tag, timeout=600
        )
        output(digest=local_digest(tag))
    elif action == "publish":
        publish(service, work)
    elif action == "smoke":
        smoke(service, os.environ["IMAGE"])
    elif action == "manifest":
        run = active(service)
        data = decode((work / "inputs.json").read_bytes())
        require(
            data["build_inputs_sha256"] == os.environ["EXPECTED_KEY"],
            "Input archive mismatch",
        )
        origin = (
            json.loads(os.environ["ORIGIN"]) if os.environ["REUSED"] else identity(run)
        )
        doc = document(
            service, run, jobs_for(service, run), data, os.environ["IMAGE"], origin
        )
        (work / "service-build.json").write_text(
            json.dumps(doc, sort_keys=True), encoding="utf-8"
        )
    else:
        raise ValueError("Unknown runtime operation")


if __name__ == "__main__":
    main(sys.argv[1])
