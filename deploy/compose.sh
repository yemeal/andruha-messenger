#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec docker compose -p andruha --env-file .secrets/server.env --env-file .secrets/yandex-storage.env \
    -f docker-compose.yml -f docker-compose.yandex.yml -f docker-compose.previews.yml \
    -f docker-compose.server.yml --profile messaging-realtime "$@"
