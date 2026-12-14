"""Восстанавливает время активности старых профилей из сессий Identity."""

import argparse
import json
import subprocess
from uuid import UUID

BATCH_SIZE = 100
READ_SQL = """
export PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=15000'
exec psql -X -w -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1
"""
WRITE_PRESENCE = """
import os
import sys
from urllib.request import Request, urlopen

token = os.environ.get("INTERNAL_API_PRESENCE_TOKEN")
if not token:
    raise SystemExit("В User Profile не задан INTERNAL_API_PRESENCE_TOKEN")
request = Request(
    f"http://127.0.0.1:{os.environ['PORT']}/internal/v1/presence",
    method="PUT",
    data=sys.stdin.buffer.read(),
    headers={"Content-Type": "application/json", "X-Service-Token": token},
)
with urlopen(request, timeout=15):
    pass
"""


def container_id(project: str, service: str) -> str:
    containers = subprocess.check_output(
        [
            "docker",
            "ps",
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ],
        encoding="utf-8",
    ).splitlines()
    if len(containers) != 1:
        raise SystemExit(f"В проекте {project} нужен один запущенный {service}")
    return containers[0]


def read_sql(container: str, query: str) -> str:
    return subprocess.check_output(
        ["docker", "exec", "-i", container, "sh", "-ec", READ_SQL],
        input=query,
        encoding="utf-8",
        timeout=30,
    )


def missing_profiles(container: str, after: UUID | None) -> list[UUID]:
    cursor = f"AND user_id > '{after}'::uuid" if after is not None else ""
    rows = read_sql(
        container,
        f"""
        SELECT user_id FROM profiles
        WHERE status = 'ACTIVE' AND last_seen_at IS NULL {cursor}
        ORDER BY user_id LIMIT {BATCH_SIZE};
    """,
    )
    return [UUID(row) for row in rows.splitlines()]


def session_activity(container: str, profiles: list[UUID]) -> list[dict[str, str]]:
    user_ids = ", ".join(f"'{user_id}'::uuid" for user_id in profiles)
    return json.loads(
        read_sql(
            container,
            f"""
        SELECT COALESCE(json_agg(activity), '[]'::json)
        FROM (
            SELECT s.user_id, GREATEST(MAX(s.created_at), MAX(t.used_at)) AS last_seen_at
            FROM auth_sessions AS s
            LEFT JOIN refresh_tokens AS t ON t.session_id = s.id
            WHERE s.user_id IN ({user_ids})
            GROUP BY s.user_id
        ) AS activity;
    """,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-name", default="andruha", help="имя проекта Compose")
    project = parser.parse_args().project_name
    identity_db = container_id(project, "identity-postgres")
    profile_db = container_id(project, "profile-postgres")
    profile_service = container_id(project, "user-profile-service")

    cursor: UUID | None = None
    sent = 0
    without_history = 0
    while profiles := missing_profiles(profile_db, cursor):
        items = session_activity(identity_db, profiles)
        if items:
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-i",
                    profile_service,
                    "python",
                    "-c",
                    WRITE_PRESENCE,
                ],
                input=json.dumps({"items": items}),
                encoding="utf-8",
                check=True,
                timeout=20,
            )
            sent += len(items)
        without_history += len(profiles) - len(items)
        cursor = profiles[-1]

    print(
        f"Передано отметок в User Profile — {sent}. Без истории сессий — {without_history}."
    )


if __name__ == "__main__":
    main()
