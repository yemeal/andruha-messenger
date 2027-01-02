"""Run reversible config-only transitions on the disposable candidate smoke project."""

import json
import os
import tempfile
from pathlib import Path

from compose_rollout import snapshot, transition, update
from release_io import canonical_sha256, command, decode, require
from staging_rollout import Rehearsal

FRONT = {"frontend"}
IDENTITY = {"identity-service", "identity-relay", "identity-registration-reconciler"}
MARKER = "ANDRUHA_ROLLOUT_PROBE=1"


class NotReady(RuntimeError):
    """The deliberately failing probe was actually executed by the engine."""


class Disconnect(BaseException):
    """Simulate loss of the controlling process after up and before confirmation."""


class Stack:
    def __init__(self, project, work, compose):
        self.project = project
        self.work = work
        self.compose = compose
        self.disconnect = False

    def observe(self):
        return snapshot(self.project)

    def prefetch(self, image):
        raise AssertionError("Configuration-only changes must not pull any image")

    def up(self, release, group):
        require(set(group) <= FRONT | IDENTITY, "Unexpected rehearsal target")
        args = self.compose[:]
        if release["patch"]:
            path = self.work / "probe.json"
            path.write_text(json.dumps({"services": release["patch"]}), encoding="utf-8")
            args += ["-f", str(path)]
        before = self.observe()
        try:
            update(lambda *opts: command(*args, *opts, timeout=165), group, 120)
        except ValueError:
            if release["fault"] and group == ["frontend"]:
                container = self.observe()["frontend"][0]
                status = command("docker", "inspect", "-f", "{{.State.Health.Status}}", container)
                if status.strip() == b"unhealthy" and container != before["frontend"][0]:
                    raise NotReady("Injected readiness failure") from None
            raise
        transition(before, self.observe(), group)
        if self.disconnect:
            self.disconnect = False
            raise Disconnect()

    def smoke(self, expected):
        observed = self.observe()
        for role in sorted(FRONT | IDENTITY):
            identifier, _, image, restarts = observed[role]
            ref = expected["roles"][role]["image"]
            image_id = command("docker", "image", "inspect", ref, "-f", "{{.Id}}").decode().strip()
            require(image == image_id and restarts == 0, "Unexpected image or restart: " + role)
            # Inspect only the boolean for the known marker. Never export runtime environment.
            template = ('{{.State.Running}}{{range .Config.Env}}{{if eq . "' + MARKER
                        + '"}}-probe{{end}}{{end}}')
            actual = command("docker", "inspect", "-f", template, identifier).decode().strip()
            wanted = "true-probe" if role in expected["patch"] else "true"
            require(actual == wanted, "Unexpected active configuration: " + role)
        for path, code in (("/app", b"200"), ("/health/ready", b"200"), ("/api/v1/auth/me", b"401")):
            result = command("curl", "--noproxy", "*", "-ksS", "--max-time", "8",
                             "--retry", "5", "--retry-delay", "2", "--retry-all-errors",
                             "-o", os.devnull, "-w", "%{http_code}", "https://localhost:18443" + path)
            require(result == code, "Unexpected smoke response for " + path)


def variant(content, changed=(), *, fault=False):
    roles = {name: dict(spec) for name, spec in content["smoke_roles"].items()}
    patch = {role: {"environment": {"ANDRUHA_ROLLOUT_PROBE": "1"}} for role in changed}
    if fault:
        patch["frontend"]["healthcheck"] = {
            "test": ["CMD-SHELL", "exit 1"], "interval": "1s", "timeout": "1s",
            "retries": 2, "start_period": "1s",
        }
    for role, config in patch.items():
        roles[role]["config_sha256"] = canonical_sha256([roles[role]["config_sha256"], config])
    return {"roles": roles, "schema": content["schema"], "resources": content["smoke_resources"],
            "patch": patch, "fault": fault}


def run(stack, content, work):
    base = variant(content)
    frontend = variant(content, FRONT)
    identity = variant(content, IDENTITY)
    controller = Rehearsal(work, stack)
    controller.initialize(base)
    required = FRONT | IDENTITY | {"web", "websocket-gateway-service", "api-gateway",
                                   "identity-postgres", "minio", "object-storage-postgres",
                                   "messages-cassandra", "messages-dialogues-service", "valkey",
                                   "kafka", "profile-postgres", "user-profile-service",
                                   "object-storage-service", "link-preview-service"}
    require(required <= controller.read()["observed"].keys(), "Incomplete smoke stack")
    report = {}

    def record(label, before, touched):
        report[label] = transition(before, stack.observe(), touched)
        print(label, "recreated", sorted(touched), "preserved", len(report[label]["unchanged"]),
              flush=True)

    def apply(label, target, touched):
        before = stack.observe()
        result = controller.deploy(target)
        require(result["action"] == ("apply" if touched else "noop")
                and set(result["changed"]) == touched and not result["pull"]
                and not result["migrations"], "Unexpected plan for " + label)
        record(label, before, touched)

    apply("frontend-only", frontend, FRONT)
    apply("noop", frontend, set())
    apply("frontend-restore", base, FRONT)
    apply("identity-only", identity, IDENTITY)
    apply("identity-restore", base, IDENTITY)

    before = stack.observe()
    try:
        controller.deploy(variant(content, FRONT, fault=True))
    except NotReady:
        require(controller.read()["current"] == base and not controller.read()["pending"],
                "Failed rollback confirmation")
    else:
        raise AssertionError("Bad readiness was not detected")
    record("rollback", before, FRONT)

    before = stack.observe()
    stack.disconnect = True
    try:
        controller.deploy(frontend)
    except Disconnect:
        require(controller.read()["current"] == base and controller.read()["pending"],
                "Interrupted operation recorded as current")
    else:
        raise AssertionError("Interruption was not injected")
    resumed = Rehearsal(work, stack)
    require(resumed.deploy(base)["action"] == "reconcile" and not resumed.read()["pending"],
            "Interrupted operation not recovered")
    record("recovery", before, FRONT)
    return report


def main():
    temp = Path(os.environ["RUNNER_TEMP"])
    project = os.environ["COMPOSE_PROJECT_NAME"]
    candidate = Path(os.environ["CANDIDATE"])
    require(os.environ["GITHUB_ACTIONS"] == "true" and os.environ["GITHUB_REF"] == "refs/heads/dev"
            and project == f"shadow-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
            and candidate == temp / "candidate", "Expected an isolated shadow project")
    doc = decode((candidate / "release.lock.json").read_bytes())
    require(doc["shadow_only"] is True and canonical_sha256(doc["content"])
            == doc["release_inputs_sha256"] == os.environ["FINGERPRINT"], "Changed candidate")
    args = ["docker", "compose", "-p", project, "--env-file", str(temp / "empty.env"),
            "-f", "docker-compose.yml", "-f", "docker-compose.previews.yml",
            "-f", "docker-compose.release-build.yml", "-f", str(candidate / "images.json")]
    with tempfile.TemporaryDirectory(dir=temp) as directory:
        work = Path(directory)
        report = run(Stack(project, work, args), doc["content"], work)
    (temp / "rollout-results.json").write_text(json.dumps({
        "fingerprint": doc["release_inputs_sha256"], "transitions": report,
    }, sort_keys=True, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
