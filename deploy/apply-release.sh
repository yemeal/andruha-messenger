#!/usr/bin/env bash
# Run on the VPS after transferring the small release descriptor.
set -Eeuo pipefail
umask 077

root=/opt/andruha
release_id=$1
registry_user=$2
[[ $release_id =~ ^[0-9a-f]{40}-[0-9]+-[0-9]+$ ]]
[[ $registry_user =~ ^[a-zA-Z0-9_-]+(\[bot\])?$ ]]
cd "$root"
candidate="releases/$release_id"
test "$(cat "$candidate/release-id")" = "$release_id"
test -s "$candidate/compose.json"
test -s "$candidate/broker.sh"

exec 9>.release.lock
flock -x 9

# The Actions read token is passed over SSH stdin and discarded after deployment.
docker_config=$(mktemp -d)
export DOCKER_CONFIG=$docker_config
trap 'rm -rf -- "$docker_config"' EXIT
docker login ghcr.io -u "$registry_user" --password-stdin

broker_hash=$(sha256sum "$candidate/broker.sh" | cut -d ' ' -f1)
mkdir -p release-config
install -m 0644 "$candidate/broker.sh" "release-config/broker-$broker_hash.sh"

compose() {
    local directory=$1
    shift
    docker compose -p andruha --project-directory "$root" \
        --env-file .secrets/server.env --env-file .secrets/yandex-storage.env \
        -f "$directory/compose.json" --profile messaging-realtime "$@"
}

verify() {
    local site=https://ndruha.ru
    local html asset
    curl --fail --silent --show-error --retry 8 --retry-delay 3 --max-time 10 \
        "$site/health/ready" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ready"' || return 1
    html=$(curl --fail --silent --show-error --retry 3 --max-time 10 "$site/app") || return 1
    asset=$(printf '%s' "$html" | python3 -c 'import re,sys; match=re.search(r"/assets/[a-zA-Z0-9_.-]+\.js",sys.stdin.read()); print(match.group() if match else "")')
    test -n "$asset" || return 1
    curl --fail --silent --show-error --max-time 10 "$site$asset" -o /dev/null || return 1
    test "$(curl --silent --show-error --max-time 10 -o /dev/null -w '%{http_code}' "$site/api/v1/auth/me")" = 401
}

current=$(cat current-release 2>/dev/null || true)
[[ -z $current || $current =~ ^[0-9a-f]{40}-[0-9]+-[0-9]+$ ]]

if [[ $current == "$release_id" ]]; then
    verify
    exit 0
fi

# Resolve and validate without displaying environment variables or secrets.
compose "$candidate" config --quiet
mapfile -t application_services < <(python3 - "$candidate/compose.json" <<'PY'
import json, sys
with open(sys.argv[1]) as file:
    model = json.load(file)
for name, service in model['services'].items():
    if service['image'].startswith('ghcr.io/') and '/andruha-production-' in service['image']:
        print(name)
PY
)
test "${#application_services[@]}" -gt 0
compose "$candidate" pull --policy missing "${application_services[@]}"

rollback() {
    local status=$?
    trap - ERR
    echo "Release failed, restoring preceding application version" >&2
    if [[ -n $current ]]; then
        compose "releases/$current" up -d --no-build --pull missing --wait --wait-timeout 240 && verify || \
            echo "Previous application version did not become ready; inspect migration compatibility" >&2
    elif [[ -f deploy/compose.sh ]]; then
        bash deploy/compose.sh up -d --no-build --pull never --wait --wait-timeout 240 && verify || \
            echo "Legacy application version did not become ready; inspect migration compatibility" >&2
    fi
    exit "$status"
}

# All volumes and the project name remain the same. Never reverse DB migrations.
trap rollback ERR
compose "$candidate" up -d --no-build --pull missing --wait --wait-timeout 240
verify
printf '%s\n' "$current" > previous-release.tmp
mv previous-release.tmp previous-release
printf '%s\n' "$release_id" > current-release.tmp
mv current-release.tmp current-release
trap - ERR

# Keep only the current and preceding release descriptors and their image refs.
# Docker itself protects images still used by containers. Never prune volumes.
for directory in releases/*; do
    [[ -d $directory ]] || continue
    name=${directory##*/}
    [[ $name =~ ^[0-9a-f]{40}-[0-9]+-[0-9]+$ ]] || continue
    [[ $name != "$release_id" && $name != "$current" ]] || continue
    if [[ -f $directory/images.json ]]; then
        while IFS= read -r image; do
            [[ $image =~ ^ghcr\.io/[a-z0-9_-]+/andruha-production-[a-z0-9-]+@sha256:[0-9a-f]{64}$ ]] || continue
            if grep -Fq "$image" "$candidate/images.json" || \
                { [[ -n $current ]] && grep -Fq "$image" "releases/$current/images.json"; }; then
                continue
            fi
            docker image rm "$image" >/dev/null 2>&1 || true
        done < <(python3 -c 'import json,sys; print(*json.load(open(sys.argv[1])).values(),sep="\n")' "$directory/images.json")
    fi
    rm -rf -- "$directory"
done

for file in release-config/broker-*.sh; do
    [[ -f $file ]] || continue
    [[ ${file##*/} =~ ^broker-[0-9a-f]{64}\.sh$ ]] || continue
    if grep -Fq "$file" "$candidate/compose.json" || \
        { [[ -n $current ]] && grep -Fq "$file" "releases/$current/compose.json"; }; then
        continue
    fi
    rm -- "$file"
done

echo "Deployed $release_id"
