"""Read bounded GitHub evidence without extracting untrusted archives."""

import hashlib
import io
import json
import re
import subprocess
import zipfile


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def canonical_sha256(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def unique_object(items):
    result = dict(items)
    require(len(items) == len(result), "Duplicate JSON key")
    return result


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique_object)


def command(*args, timeout=90):
    # Do not echo redirects, signed URLs, GH CLI diagnostics or raw artifact data.
    result = subprocess.run(args, capture_output=True, timeout=timeout)
    if result.returncode:
        raise ValueError(f"{args[0]} {args[1]} failed (exit {result.returncode})")
    return result.stdout


def api(repo, path):
    return decode(command("gh", "api", f"repos/{repo}/{path}"))


def read_artifact(repo, run_id, artifact, names, max_size=512 * 1024, *, isolated=False):
    require(artifact["expired"] is False and artifact["workflow_run"]["id"] == run_id,
            "Expired artifact or wrong workflow run")
    require(0 < artifact["size_in_bytes"] <= max_size, "Artifact size exceeds policy")
    raw = command("gh", "api", f"repos/{repo}/actions/artifacts/{int(artifact['id'])}/zip")
    require(len(raw) == artifact["size_in_bytes"] and
            "sha256:" + hashlib.sha256(raw).hexdigest() == artifact["digest"],
            "Artifact archive checksum mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        # upload-artifact preserves the randomly named E2E directory under RUNNER_TEMP.
        prefix = ""
        if isolated:
            folders = {name.partition("/")[0] for name in archive.namelist()}
            require(len(folders) == 1, "Expected one E2E directory")
            folder, = folders
            require(re.fullmatch(r"andruha-identity-e2e-[a-zA-Z0-9_-]+", folder),
                    "Invalid E2E directory")
            prefix = folder + "/"
        require(sorted(archive.namelist()) == sorted(prefix + name for name in names),
                "Unexpected artifact entries")
        require(sum(entry.file_size for entry in archive.infolist()) <= max_size,
                "Uncompressed evidence exceeds policy")
        return {name: archive.read(prefix + name) for name in names}
