"""Prepare a read-only dev candidate from the eight root gitlinks. Never deploy this file."""

import argparse
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import profile_proof
import runtime_contract as runtime
from candidate_evidence import PUBLISHER_SHA, ensure_fresh, fetch_service, scan
from release_io import canonical_sha256, command, decode, require
from release_plan import order, role_spec
from release_shadow import (APP_ROLES, INFRA_ROLES, ONCE, ROOT, SCHEMAS, git, infra_pins,
                            inputs_at, schema_hash)

# Approved existing Caddy runtime from prod Integration 52467237523. Only its binary is used.
EDGE = "ghcr.io/yemeal/andruha-production-web@sha256:bff3b3d4153668714f15774b0bbfb198c66daa43c6f9b8223620b7cd07e93e43"
PROFILE = profile_proof.SERVICE
BASE = ["-f", "docker-compose.yml", "-f", "docker-compose.previews.yml"]


def role_owners():
    owners = {role: owner for owner, names in APP_ROLES.items() for role in names}
    return {**owners, "frontend": "frontend"}


def freeze(model, images, *, smoke=False):
    """The isolated smoke model uses the test broker, not the server's second Kafka."""
    owners = role_owners()
    pins = infra_pins()
    services = model["services"]
    expected = set(owners) | set(INFRA_ROLES)
    if smoke:
        expected.remove("messaging-kafka")
    require(set(services) == expected and set(images) == set(owners.values()),
            "Changed role or image inventory")
    require(images["web"] == EDGE, "Unreviewed edge")
    for service, image in images.items():
        if service == "web":
            continue
        require(re.fullmatch("ghcr.io/yemeal/andruha-ci-" + service + "@" + runtime.DIGEST,
                             image), "Foreign service image")
    roles = {}
    for name, original in services.items():
        spec = dict(original)
        if name in owners:
            spec.pop("build", None)
            spec["image"] = images[owners[name]]
            kind = "app"
        else:
            image = pins.get(spec["image"], "")
            require(re.fullmatch(re.escape(INFRA_ROLES[name]) + "@" + runtime.DIGEST, image),
                    "Unexpected infrastructure image for " + name)
            spec["image"] = image
            kind = "infra"
        profiles = set(spec.get("profiles", []))
        require(profiles <= {"local-minio", "unused-identity-cassandra", "messaging-realtime"},
                "Unreviewed Compose profile")
        roles[name] = role_spec(spec, kind="once" if name in ONCE else kind,
                                active=not profiles or "messaging-realtime" in profiles)
    list(order(roles))
    return roles


def renderer_version():
    version = command("docker", "compose", "version", "--short").decode().strip()
    require(re.fullmatch(r"[a-zA-Z0-9.+_-]{1,80}", version), "Invalid Compose version")
    return version


def lock(*, roles, resources, test_roles, test_resources, schema, files, audit, compose_version):
    require(set(schema) == set(SCHEMAS), "Missing migrations")
    content = {
        "schema_version": 1, "policy_version": "root-candidate-v2-1",
        "platform": runtime.PLATFORM, "publisher": PUBLISHER_SHA, "compose_version": compose_version,
        "roles": roles, "resources": canonical_sha256(resources),
        "smoke_roles": test_roles, "smoke_resources": canonical_sha256(test_resources),
        "schema": schema, "root_inputs": files,
    }
    return {"shadow_only": True, "release_inputs_sha256": canonical_sha256(content),
            "content": content, "audit": audit}


def overlay(images, *, smoke):
    """Only non-sensitive image overrides and edge routing belong in this file."""
    services = {role: {"image": images[owner]} for role, owner in role_owners().items()}
    refs = list(infra_pins().values())
    for name, repo in INFRA_ROLES.items():
        if name == "messaging-kafka" and smoke:
            continue
        ref, = (value for value in refs if value.startswith(repo + "@"))
        services[name] = {"image": ref}
    network = "andruha" if smoke else "edge"
    services["frontend"].update(networks=[network], restart="unless-stopped")
    services["web"].update(
        volumes=["./deploy/staging/edge.Caddyfile:/etc/caddy/Caddyfile:ro"],
        depends_on={"frontend": {"condition": "service_started"}},
    )
    return {"services": services}


def compose_model(images, *, smoke):
    """Use only the isolated topology. Hash the cloud overlay as a Git input separately."""
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
        "SYSTEMROOT", "WINDIR", "PROGRAMFILES", "PROGRAMDATA", "COMSPEC", "PATHEXT",
    }}
    env.update(SITE_DOMAIN="localhost", LINK_PREVIEW_SERVICE_TOKEN="isolated-ci-preview-only")
    layer = "release-build" if smoke else "server"
    with tempfile.TemporaryDirectory() as work:
        empty = Path(work) / "empty.env"
        empty.touch()
        args = ["docker", "compose", "--project-name", "andruha-shadow", "--env-file", str(empty),
                "--profile", "*", *BASE, "-f", f"docker-compose.{layer}.yml"]
        def render(extra):
            result = subprocess.run([*args, *extra, "config", "--no-env-resolution",
                                     "--no-path-resolution", "--format", "json"],
                                    env=env, capture_output=True, timeout=60)
            require(result.returncode == 0, "Isolated Compose render failed")
            return decode(result.stdout)
        original = render([])
        for name, repo in INFRA_ROLES.items():
            if name == "messaging-kafka" and smoke:
                continue
            image = original["services"][name]["image"]
            require(infra_pins().get(image, "").startswith(repo + "@"),
                    "Review infrastructure change for " + name)
        override = Path(work) / "images.json"
        override.write_text(json.dumps(overlay(images, smoke=smoke)), encoding="utf-8")
        model = render(["-f", str(override)])
    for name, spec in model["services"].items():
        if name in INFRA_ROLES:
            ref = original["services"][name]["image"]
            require(spec["image"] == infra_pins()[ref], "Wrong infrastructure override")
            spec["image"] = ref
        else:
            require(spec["image"] == images[role_owners()[name]], "Wrong runtime override")
    return freeze(model, images, smoke=smoke), {k: v for k, v in model.items() if k != "services"}


def collect():
    """Fetch and scan immutable runtimes on the current protected release branch."""
    root_sha = git("rev-parse", "HEAD").decode().strip()
    branch = os.environ.get("GITHUB_REF_NAME")
    event = os.environ.get("GITHUB_EVENT_NAME")
    require(Path.cwd().resolve() == ROOT and branch in {"dev", "prod"}
            and os.environ.get("GITHUB_REF") == f"refs/heads/{branch}"
            and os.environ.get("GITHUB_REF_PROTECTED") == "true"
            and (event == "workflow_dispatch" or (branch == "prod" and event == "push"))
            and os.environ.get("GITHUB_REPOSITORY") == runtime.ROOT
            and os.environ.get("GITHUB_SHA") == root_sha, "Expected a protected root run")
    check_head(root_sha, branch)
    sources, files = inputs_at(root_sha)
    sources["frontend"] = sources.pop("web")
    require(set(sources) == runtime.SERVICES | {PROFILE}, "Unreviewed source inventory")
    os.environ["POLICY_SHA"] = PUBLISHER_SHA
    started = datetime.now(timezone.utc)
    records = {}
    for service, commit in sorted(sources.items()):
        print("Verifying", service, commit, flush=True)
        if service == PROFILE:
            proof = profile_proof.fetch_verified(branch, rescan=True)
            record = {key: proof[key] for key in (
                "image", "source_commit", "source_tree", "build_run", "verification_run",
                "provenance", "verified_at", "build_inputs_sha256",
            )}
        else:
            record = fetch_service(service, commit, branch)
            scan(record["image"])
        require(record["source_commit"] == commit, "Evidence does not match root gitlink")
        records[service] = record
    runtime.pull(EDGE)
    scan(EDGE)
    images = {name: item["image"] for name, item in records.items()}
    images["web"] = EDGE
    roles, resources = compose_model(images, smoke=False)
    test_roles, test_resources = compose_model(images, smoke=True)
    schema = {service: schema_hash(service, sources[service]) for service in SCHEMAS}
    audit = {
        "root_commit": root_sha, "root_tree": git("rev-parse", "HEAD^{tree}").decode().strip(),
        "branch": branch,
        "run_id": int(os.environ["GITHUB_RUN_ID"]), "attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
        "services": records, "edge": {"image": EDGE, "integration_run": 52467237523},
        "scanned_since": started.isoformat(),
        "scanner": command("trivy", "--version").decode().splitlines()[0],
    }
    check_head(root_sha, branch)
    ensure_fresh(started, datetime.now(timezone.utc))
    return lock(roles=roles, resources=resources, test_roles=test_roles,
                test_resources=test_resources, schema=schema, files=files, audit=audit,
                compose_version=renderer_version())


def check_head(sha, name="dev"):
    from release_io import api

    require(name in {"dev", "prod"}, "Unexpected release branch")
    branch = api(runtime.ROOT, "branches/" + name)
    require(branch["protected"] is True and branch["commit"]["sha"] == sha,
            "Superseded root " + name)


def write(directory):
    candidate = collect()
    images = {name: candidate["content"]["roles"][name]["image"] for name in
              set(role_owners().values())}
    directory.mkdir(parents=True, exist_ok=True)
    for name, doc in [("release.lock.json", candidate),
                      ("images.json", overlay(images, smoke=True))]:
        with (directory / name).open("x", encoding="utf-8") as file:
            json.dump(doc, file, sort_keys=True, indent=2)
            file.write("\n")
    print("Shadow fingerprint", candidate["release_inputs_sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    write(parser.parse_args().out)
