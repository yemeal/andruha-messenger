"""Bind the isolated M4/M5 Compose project to the root's shadow manifest."""
import hashlib
import json
import re
from pathlib import Path


def bind(services, path):
    with Path(path).open(encoding="utf-8") as file:
        document = json.load(file)
    content = document["content"]
    fingerprint = hashlib.sha256(json.dumps(
        content, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    if (document["shadow_only"] is not True or document["release_inputs_sha256"] != fingerprint
            or content["policy_version"] != "root-candidate-v2-1"
            or content["platform"] != "linux/amd64"):
        raise ValueError("Invalid shadow candidate")
    # The isolated proxy mounts profile_proxy.py and uses Identity's Python runtime.
    test_roles = {"api-gateway-peer": "api-gateway",
                  "websocket-gateway-peer": "websocket-gateway-service",
                  "profile-proxy": "identity-service"}
    images = {}
    for name, spec in services.items():
        owner = test_roles.get(name, name)
        image = content["roles"][owner]["image"]
        if "build" in spec or not re.fullmatch(r"[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}", image):
            raise ValueError(f"Unpinned or buildable E2E role: {name}")
        images[name] = image
    for name, image in images.items():
        services[name].update(image=image, platform=content["platform"])
    return images
