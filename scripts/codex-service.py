"""Run explicit setup and checks in an Andruha service."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVICES = (
    "identity-service",
    "messages-dialogues-service",
    "object-storage-service",
    "user-profile-service",
    "websocket-gateway-service",
)
RUST_SERVICE = "websocket-gateway-service"
RUST_COMMANDS = {
    "setup": [["fetch", "--locked"]],
    "check-tools": [["--version"], ["fmt", "--version"], ["clippy", "--version"]],
    "lint": [
        ["fmt", "--all", "--", "--check"],
        ["clippy", "--locked", "--all-targets", "--", "-D", "warnings"],
    ],
    "unit": [["test", "--locked", "--lib"]],
    "integration": [["test", "--locked", "--test", "*"]],
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=SERVICES)
    parser.add_argument(
        "action", choices=("setup", "check-tools", "lint", "unit", "integration")
    )
    args = parser.parse_args()
    service = Path(__file__).resolve().parents[1] / "services" / "backend" / args.service
    if args.service == RUST_SERVICE:
        if not (service / "Cargo.toml").is_file():
            parser.error(f"Missing service Cargo.toml: {service}")
        cargo = shutil.which("cargo")
        if not cargo:
            parser.error("cargo is not installed or not on PATH")
        commands = RUST_COMMANDS[args.action]
        if args.action == "integration":
            kafka = os.environ.get("WS_TEST_KAFKA_BOOTSTRAP")
            valkey = os.environ.get("WS_TEST_VALKEY_URL")
            if kafka and valkey:
                commands = [[*commands[0], "--", "--include-ignored"]]
            elif kafka:
                commands = [*commands, ["test", "--locked", "--test", "kafka_commands", "--", "--ignored"]]
            elif valkey:
                commands = [
                    *commands,
                    ["test", "--locked", "--test", "realtime", "--", "--ignored", "--skip", "kafka_"],
                ]
        return run_commands(cargo, commands, service)
    if not (service / "pyproject.toml").is_file():
        parser.error(f"Missing service pyproject.toml: {service}")
    uv = shutil.which("uv")
    if not uv:
        parser.error("uv is not installed or not on PATH")
    if args.action != "setup":
        venv = service / ".venv"
        if not venv.is_dir():
            parser.error(
                "No existing virtual environment (.venv). Run this helper with action setup first."
            )
    commands = {
        "setup": [["sync"]],
        "check-tools": [
            ["run", "python", "--version"],
            ["run", "ruff", "--version"],
            ["run", "ty", "--version"],
            ["run", "pytest", "--version"],
            ["run", "prek", "--version"],
        ],
        "lint": [
            ["run", "prek", "run", "--all-files"],
        ],
        "unit": [["run", "pytest", "tests/unit", "-q"]],
        "integration": [["run", "pytest", "tests/integration", "-q"]],
    }
    return run_commands(uv, commands[args.action], service)


def run_commands(tool, commands, service):
    for command in commands:
        print(f"[{service.name}] {Path(tool).stem} {' '.join(command)}", flush=True)
        result = subprocess.run([tool, *command], cwd=service, check=False)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
