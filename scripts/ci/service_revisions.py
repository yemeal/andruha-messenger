"""Select service revisions that have passed CI on the corresponding release branch."""

import argparse
import json
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8").strip()


def api(path):
    result = subprocess.run(["gh", "api", path], encoding="utf-8", capture_output=True)
    if result.returncode == 0:
        return json.loads(result.stdout)
    # The services are public. Repository-scoped Actions tokens can be denied
    # access to other repositories, while these metadata endpoints are public.
    if "HTTP 403" not in result.stderr and "HTTP 404" not in result.stderr:
        raise RuntimeError(f"GitHub API request failed: {path}")
    request = Request("https://api.github.com/" + path, headers={"Accept": "application/vnd.github+json", "User-Agent": "andruha-release-coordinator"})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def modules():
    entries = git("config", "--file", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$")
    for line in entries.splitlines():
        key, path = line.split(" ", 1)
        url = git("config", "--file", ".gitmodules", "--get", key.removesuffix(".path") + ".url")
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise ValueError(f"Unsupported service repository: {path}")
        repository = parsed.path.strip("/").removesuffix(".git")
        yield path, repository, git("rev-parse", f"HEAD:{path}")


def verified(repository, revision, branch):
    # A successful push run on the chosen branch is mandatory, including for frontend/preview.
    endpoint = (
        f"repos/{repository}/actions/workflows/ci.yml/runs"
        f"?branch={branch}&head_sha={revision}&event=push&per_page=20"
    )
    runs = api(endpoint)["workflow_runs"]
    if not runs or runs[0]["status"] != "completed" or runs[0]["conclusion"] != "success":
        print(f"Waiting for {repository}:{branch}@{revision[:12]} CI")
        return False
    head = api(f"repos/{repository}/git/ref/heads/{branch}")["object"]["sha"]
    if revision != head:
        comparison = api(f"repos/{repository}/compare/{revision}...{head}")
        if comparison["status"] not in {"ahead", "identical"}:
            print(f"{repository}@{revision[:12]} is outside {branch}")
            return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("verify", "update"))
    parser.add_argument("branch", choices=("dev", "prod"))
    args = parser.parse_args()
    failed = []
    for path, repository, pinned in modules():
        if args.mode == "verify":
            if not verified(repository, pinned, args.branch):
                failed.append(repository)
            continue
        head = api(f"repos/{repository}/git/ref/heads/{args.branch}")["object"]["sha"]
        if head == pinned or not verified(repository, head, args.branch):
            continue
        subprocess.run(["git", "-C", path, "fetch", "--no-tags", "origin", head], cwd=ROOT, check=True)
        subprocess.run(["git", "-C", path, "checkout", "--detach", head], cwd=ROOT, check=True)
        subprocess.run(["git", "add", "--", path], cwd=ROOT, check=True)
        print(f"Updated {path} to {head}")
    if failed:
        parser.exit(1, "Required service CI has not passed: " + ", ".join(failed) + "\n")


if __name__ == "__main__":
    main()
