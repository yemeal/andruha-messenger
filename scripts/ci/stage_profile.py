"""Exercise the profile rollout and recovery on disposable local dependencies."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "deploy/staging/profile.compose.yml"


def output(*command):
    return subprocess.check_output(command, encoding="utf-8").strip()


def stage(previous, candidate, directory, integration, exercise_plan=False):
    project = f"profile-pilot-{secrets.token_hex(6)}"
    public_key = directory / "public.pem"
    key = output(
        "docker", "run", "--pull=never", "--rm", "--network=none", previous,
        "python", "-c",
        "from cryptography.hazmat.primitives.asymmetric import rsa;"
        "from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat;"
        "print(rsa.generate_private_key(65537,2048).public_key().public_bytes("
        "Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode())",
    )
    public_key.write_text(key + "\n", encoding="ascii")
    env_file = directory / "empty.env"
    env_file.touch()
    command = [
        "docker", "compose", "--project-directory", str(directory), "--env-file",
        str(env_file), "-p", project, "-f", str(MODEL),
    ]
    env = dict(os.environ, PILOT_TOKEN=secrets.token_hex(32), PILOT_IMAGE=previous,
               PILOT_PUBLIC_KEY=public_key.as_posix(), PILOT_PROBE="ready")

    def compose(*args, check=True):
        return subprocess.run(
            [*command, *args], env=env, check=check, text=True, capture_output=True,
        )

    def port(role, internal):
        address = compose("port", role, str(internal)).stdout.strip()
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("The test port must be bound to loopback")
        return address

    def state(role):
        container = compose("ps", "-q", role).stdout.strip()
        if not container:
            return None
        return json.loads(output(
            "docker", "inspect", "--format",
            "[{{json .Id}},{{json .State.StartedAt}},{{json .Image}},"
            "{{json .State.Health.Status}},{{json .RestartCount}}]",
            container,
        ))

    def verify(expected, infrastructure):
        for role, before in infrastructure.items():
            if before != state(role):
                raise RuntimeError(f"Unexpected restart or health change: {role}")
        profile = state("profile")
        image_id = output("docker", "image", "inspect", expected, "--format", "{{.Id}}")
        if profile[2:] != [image_id, "healthy", 0]:
            raise RuntimeError("Unexpected application image, readiness or restart")
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://{port('profile', 8002)}/health/ready", timeout=5) as response:
            if json.load(response)["status"] != "ready":
                raise RuntimeError("Public profile readiness failed")
        return profile

    up = ("up", "-d", "--no-build", "--wait", "--wait-timeout", "90")
    update = (*up, "--no-deps", "--pull", "never", "profile")
    try:
        compose(*up, "--pull", "missing", "db", "cache")
        if integration:
            dsn = f"postgresql+asyncpg://profile_test:profile_test@{port('db', 5432)}/profile_test"
            subprocess.run(
                [sys.executable, "scripts/codex-service.py", "user-profile-service", "integration"],
                cwd=ROOT, check=True,
                env=dict(os.environ, TEST_PROFILE_POSTGRES_DSN=dsn,
                         TEST_IDEMPOTENCY_POSTGRES_DSN=dsn,
                         TEST_IDEMPOTENCY_REDIS_URL=f"redis://{port('cache', 6379)}/0",
                         REQUIRE_INFRASTRUCTURE_TESTS="1"),
            )
        infrastructure = {role: state(role) for role in ("db", "cache")}
        compose("run", "--rm", "--no-deps", "profile", "alembic", "upgrade", "head")
        compose(*update)
        before = verify(previous, infrastructure)
        if exercise_plan:
            from profile_rehearsal import ProfileStack, exercise
            stack = ProfileStack(compose, env, state, verify, infrastructure, [previous, candidate])
            exercise(directory, previous, candidate, stack)
            return
        env["PILOT_IMAGE"] = candidate
        compose("run", "--rm", "--no-deps", "profile", "alembic", "upgrade", "head")
        compose(*update)
        after = verify(candidate, infrastructure)
        if before[0] == after[0]:
            raise RuntimeError("Use two distinct local runtime images")
        # Repeat only the smoke for an identical candidate.
        if verify(candidate, infrastructure) != after:
            raise RuntimeError("No-op changed the application container")
        env["PILOT_PROBE"] = "deliberately-unavailable"
        failure = compose(*update, check=False)
        if not failure.returncode or "unhealthy" not in failure.stderr.lower():
            raise RuntimeError("Expected the deliberately failed readiness probe")
        env.update(PILOT_IMAGE=previous, PILOT_PROBE="ready")
        compose(*update)
        restored = verify(previous, infrastructure)
        print(json.dumps({"project": project, "infrastructure": infrastructure,
                          "before": before, "after": after, "rollback": restored},
                         indent=2))
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr.replace(env["PILOT_TOKEN"], "[redacted]"), file=sys.stderr)
        raise
    finally:
        # Only this randomly named staging project owns these disposable volumes.
        compose("down", "--volumes", "--timeout", "8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous")
    parser.add_argument("candidate")
    parser.add_argument("--integration", action="store_true")
    parser.add_argument("--exercise-plan", action="store_true",
                        help="Exercise rollback and drift with two schema-compatible local images")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        stage(args.previous, args.candidate, Path(temp), args.integration, args.exercise_plan)
