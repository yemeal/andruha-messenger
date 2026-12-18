"""Forced SSH command: accept only the small descriptor of a production release."""

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path("/opt/andruha")
FILES = {"release-id", "compose.json", "images.json", "broker.sh", "apply-release.sh"}
COMMAND = re.compile(r"deploy ([0-9a-f]{40}-[0-9]+-[0-9]+) ([a-zA-Z0-9_-]+(?:\[bot\])?)")
MAX_DESCRIPTOR_SIZE = 512 * 1024


def main():
    match = COMMAND.fullmatch(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    if not match:
        raise SystemExit("Expected a production release identifier")
    release_id, registry_user = match.groups()
    token = sys.stdin.buffer.readline(4096)
    if not token.endswith(b"\n") or not token.strip():
        raise SystemExit("Missing registry credential")
    descriptor = sys.stdin.buffer.read(MAX_DESCRIPTOR_SIZE + 1)
    if len(descriptor) > MAX_DESCRIPTOR_SIZE:
        raise SystemExit("Release descriptor too large")
    files = json.loads(descriptor)
    if set(files) != FILES or not all(isinstance(value, str) for value in files.values()):
        raise SystemExit("Unexpected release descriptor files")
    if files["release-id"].strip() != release_id:
        raise SystemExit("Release identifier does not match the descriptor")

    os.umask(0o077)
    parent = ROOT / "releases"
    parent.mkdir(exist_ok=True)
    with (ROOT / ".release-upload.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = parent / release_id
        if target.exists():
            for name, value in files.items():
                if (target / name).read_bytes() != value.encode():
                    raise SystemExit("Existing release descriptor differs")
        else:
            with tempfile.TemporaryDirectory(prefix="incoming-", dir=parent) as temporary:
                directory = Path(temporary)
                for name, value in files.items():
                    (directory / name).write_bytes(value.encode())
                directory.rename(target)
        subprocess.run(
            ["bash", str(target / "apply-release.sh"), release_id, registry_user],
            input=token,
            check=True,
        )


if __name__ == "__main__":
    main()
