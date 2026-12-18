"""Render a source-free Compose model, retaining server-side interpolation."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILES = (
    "docker-compose.yml",
    "docker-compose.yandex.yml",
    "docker-compose.previews.yml",
    "docker-compose.server.yml",
)
RELEASE_ID = re.compile(r"[0-9a-f]{40}-[0-9]+-[0-9]+")
IMAGE = re.compile(r"ghcr\.io/[a-z0-9_/-]+@sha256:[0-9a-f]{64}")


def render(images, release_id):
    if not RELEASE_ID.fullmatch(release_id):
        raise ValueError("Invalid release identifier")
    if not all(IMAGE.fullmatch(image) for image in images.values()):
        raise ValueError("All application images must be GHCR digests")

    compose_files = []
    for path in COMPOSE_FILES:
        compose_files.extend(("-f", path))
    model = json.loads(subprocess.check_output(
        [
            "docker", "compose", "-p", "andruha", "--profile", "messaging-realtime",
            *compose_files,
            "config", "--no-interpolate", "--no-env-resolution", "--no-path-resolution",
            "--format", "json",
        ],
        cwd=ROOT,
        encoding="utf-8",
    ))
    model = {name: value for name, value in model.items() if not name.startswith("x-")}

    used = set()
    for name, service in model["services"].items():
        if "build" in service or name == "web":
            if name in {"web", "link-preview-service"}:
                local_image = f"andruha/{name}:0.1.0"
            else:
                local_image = service["image"]
            service["image"] = images[local_image]
            service.pop("build", None)
            used.add(local_image)
        for key in list(service):
            if key.startswith("x-"):
                del service[key]

    if used != set(images):
        raise ValueError("Built images and production application images differ")

    web = model["services"]["web"]
    web["volumes"] = [
        mount for mount in web["volumes"]
        if mount["target"] not in {"/srv", "/etc/caddy/Caddyfile"}
    ]
    broker = model["services"]["messaging-kafka"]
    broker_hash = hashlib.sha256((ROOT / "deploy/broker.sh").read_bytes()).hexdigest()
    for mount in broker["volumes"]:
        if mount["target"] == "/deploy/broker.sh":
            mount["source"] = f"./release-config/broker-{broker_hash}.sh"
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("release_id")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    model = render(json.loads(args.images.read_text(encoding="utf-8")), args.release_id)
    args.output.write_text(json.dumps(model, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
