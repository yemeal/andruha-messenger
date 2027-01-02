#!/usr/bin/env bash
# Run only on a fresh Actions runner, with an isolated project and throwaway keys.
set -Eeuo pipefail
[[ "$GITHUB_ACTIONS" == true && "$GITHUB_REF" == refs/heads/dev ]]
[[ "$COMPOSE_PROJECT_NAME" == "shadow-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" ]]
[[ "$CANDIDATE" == "$RUNNER_TEMP/candidate" ]]
python scripts/ci/check_handoff.py "$CANDIDATE"
mkdir -p .secrets/identity .secrets/messages
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out .secrets/identity/jwt-private.pem
openssl rsa -pubout -in .secrets/identity/jwt-private.pem -out .secrets/identity/jwt-public.pem
openssl rand -out .secrets/identity/replay-v1.key 32
openssl rand -out .secrets/messages/cursor.key 32
chmod 0644 .secrets/identity/jwt-private.pem .secrets/identity/jwt-public.pem \
    .secrets/identity/replay-v1.key .secrets/messages/cursor.key

: > "$RUNNER_TEMP/empty.env"
compose=(docker compose --env-file "$RUNNER_TEMP/empty.env" -f docker-compose.yml -f docker-compose.previews.yml
         -f docker-compose.release-build.yml -f "$CANDIDATE/images.json")
cleanup() {
    "${compose[@]}" down --volumes --remove-orphans
}
trap cleanup EXIT
extra=()
case "${1:-}" in
    "") ;;
    --rollout) extra=(identity-relay identity-registration-reconciler) ;;
    *) exit 2 ;;
esac
"${compose[@]}" config --quiet
"${compose[@]}" up --detach --no-build --wait --wait-timeout 240 \
    api-gateway identity-service user-profile-service messages-dialogues-service \
    websocket-gateway-service object-storage-service link-preview-service frontend web "${extra[@]}"
"${compose[@]}" exec -T web caddy validate --config /etc/caddy/Caddyfile
curl -fsS -D "$RUNNER_TEMP/live-headers" http://127.0.0.1:8080/health/live | grep -q '"status":"ok"'
grep -iq '^x-request-id:' "$RUNNER_TEMP/live-headers"
curl -fsS http://127.0.0.1:8080/health/ready | grep -q '"status":"ready"'
url=https://localhost:18443
curl -kfsS --retry 10 --retry-all-errors --retry-delay 2 "$url/health/ready" | grep -q '"status":"ready"'
html=$(curl -kfsS -D "$RUNNER_TEMP/html-headers" "$url/app")
asset=$(grep -oE '/assets/[A-Za-z0-9_.-]+\.js' <<< "$html" | sed -n '1p')
[[ -n "$asset" ]]
grep -iq '^cache-control: no-cache' "$RUNNER_TEMP/html-headers"
curl -kfsS -D "$RUNNER_TEMP/js-headers" "$url$asset" -o /dev/null
grep -iq '^cache-control: .*immutable' "$RUNNER_TEMP/js-headers"
[[ $(curl -ksS -o /dev/null -w '%{http_code}' "$url/assets/missing-shadow.js") == 404 ]]
[[ $(curl -ksS -o /dev/null -w '%{http_code}' "$url/design-book/") == 404 ]]
if [[ ${1:-} == --rollout ]]; then
    python scripts/ci/exercise_rollout.py
fi
