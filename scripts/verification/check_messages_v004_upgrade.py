"""Verify an in-place Messages upgrade from an actual V004 checkout."""

import argparse
import asyncio
import io
import json
import os
import secrets
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid7

import httpx2
from cassandra.cluster import EXEC_PROFILE_DEFAULT, Cluster, ExecutionProfile
from cassandra.policies import DCAwareRoundRobinPolicy
from cassandra.query import dict_factory

SERVICE = (
    Path(__file__).resolve().parents[2] / "services/backend/messages-dialogues-service"
)
ROOT = "/api/v1/dialogues"


@contextmanager
def connect():
    cluster = Cluster(
        [os.environ["MESSAGES_TEST_CASSANDRA_HOST"]],
        port=int(os.environ["MESSAGES_TEST_CASSANDRA_PORT"]),
        protocol_version=5,
        execution_profiles={
            EXEC_PROFILE_DEFAULT: ExecutionProfile(
                load_balancing_policy=DCAwareRoundRobinPolicy(local_dc="datacenter1"),
                row_factory=dict_factory,
            )
        },
    )
    try:
        yield cluster.connect()
    finally:
        cluster.shutdown()


def client_for(session, actor, key):
    from app.entrypoints.http.main import create_app
    from app.entrypoints.http.routers.dialogues import get_actor
    from app.infrastructure.bootstrap.messaging import MessagingRuntime
    from app.infrastructure.security.cursors import CursorCodec

    class Identity:
        async def require_registered(self, user_id):
            assert user_id is not None

        async def require_registered_many(self, user_ids):
            assert actor in user_ids

    runtime = MessagingRuntime(session, Identity(), None, CursorCodec(key))
    app = create_app(runtime=runtime)
    app.dependency_overrides[get_actor] = lambda: actor
    client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://messages"
    )
    return runtime, client


async def seed(session, actor, key):
    from app.domain.clock import utc_now
    from app.infrastructure.persistence.cassandra.migrations import MigrationRunner

    runner = MigrationRunner(session)
    assert [row.version for row in await runner.migrate()] == [1, 2, 3, 4]
    runtime, client = client_for(session, actor, key)
    async with client:
        saved = (await client.post(ROOT + "/saved")).raise_for_status().json()["dialog"]
        direct = (
            (await client.post(ROOT + "/direct", json={"peerId": str(uuid7())}))
            .raise_for_status()
            .json()["dialog"]
        )
        messages = ROOT + f"/{saved['dialogId']}/messages"
        for text in ("V004 first", "V004 second"):
            request = {"clientMessageId": str(uuid7()), "text": text}
            (await client.post(messages, json=request)).raise_for_status()
        history = (await client.get(messages, params={"limit": 1})).json()
        cards = (await client.get(ROOT + "/", params={"limit": 1})).json()
        sync = (await client.get(ROOT + "/sync", params={"limit": 1})).json()
        assert history["nextCursor"] and cards["nextCursor"] and sync["hasMore"]

    claimed_at = utc_now()
    (unfinished,) = await runtime.messages.outbox.claim_batch(
        owner_token=uuid7(),
        claimed_at=claimed_at,
        claim_expires_at=claimed_at + timedelta(seconds=30),
        limit=1,
    )
    return {
        "checksums": [row.checksum for row in await runner.history()],
        "messages": messages,
        "direct_id": direct["dialogId"],
        "history_cursor": history["nextCursor"],
        "cards_cursor": cards["nextCursor"],
        "sync_cursor": sync["cursor"],
        "sync_sequence": sync["items"][-1]["sequence"],
        "unfinished_id": str(unfinished.id),
        "unfinished_payload": unfinished.payload,
    }


async def verify(session, actor, key, baseline):
    from app.domain.clock import utc_now
    from app.infrastructure.persistence.cassandra.schema.runner import MigrationRunner

    runner = MigrationRunner(session)
    assert [row.version for row in await runner.migrate()] == [5, 6]
    history = await runner.history()
    assert [row.version for row in history] == list(range(1, 7))
    assert [row.checksum for row in history[:4]] == baseline["checksums"]
    runtime, client = client_for(session, actor, key)
    async with client:
        routes = (
            (baseline["messages"], "history_cursor"),
            (ROOT + "/", "cards_cursor"),
            (ROOT + "/sync", "sync_cursor"),
        )
        received = []
        for route, cursor in routes:
            response = await client.get(route, params={"cursor": baseline[cursor]})
            received.append(response.raise_for_status().json()["items"])
        messages, cards, sync = received
        assert [message["text"] for message in messages] == ["V004 second"]
        assert [card["dialogId"] for card in cards] == [baseline["direct_id"]]
        assert sync[0]["sequence"] == baseline["sync_sequence"] + 1

    claimed_at = utc_now() + timedelta(minutes=2)
    available = await runtime.messages.outbox.claim_batch(
        owner_token=uuid7(),
        claimed_at=claimed_at,
        claim_expires_at=claimed_at + timedelta(seconds=30),
        limit=20,
    )
    envelopes = {str(event.id): event.payload for event in available}
    assert envelopes[baseline["unfinished_id"]] == baseline["unfinished_payload"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="443dc2c")
    parser.add_argument("--seed", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.seed:
        with connect() as session:
            session.set_keyspace(os.environ["MESSAGES_UPGRADE_KEYSPACE"])
            actor = UUID(os.environ["MESSAGES_UPGRADE_ACTOR"])
            key = bytes.fromhex(os.environ["MESSAGES_UPGRADE_CURSOR_KEY"])
            print(json.dumps(asyncio.run(seed(session, actor, key))))
        return

    sys.path.insert(0, str(SERVICE / "src"))
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", args.baseline + "^{commit}"],
        cwd=SERVICE,
        text=True,
    ).strip()
    snapshot = subprocess.check_output(
        ["git", "archive", "--format=zip", commit, "src/app"], cwd=SERVICE
    )
    keyspace = "messages_v004_" + uuid7().hex
    actor, key = uuid7(), secrets.token_bytes(32)
    with connect() as session, TemporaryDirectory(prefix="andruha-v004-") as temporary:
        session.execute(
            f"CREATE KEYSPACE {keyspace} WITH replication = "
            "{'class': 'SimpleStrategy', 'replication_factor': 1}"
        )
        try:
            session.set_keyspace(keyspace)
            with zipfile.ZipFile(io.BytesIO(snapshot)) as archive:
                archive.extractall(temporary)
            environment = os.environ | {
                "PYTHONPATH": str(Path(temporary) / "src"),
                "MESSAGES_UPGRADE_KEYSPACE": keyspace,
                "MESSAGES_UPGRADE_ACTOR": str(actor),
                "MESSAGES_UPGRADE_CURSOR_KEY": key.hex(),
            }
            baseline = subprocess.check_output(
                [sys.executable, str(Path(__file__).resolve()), "--seed"],
                cwd=temporary,
                env=environment,
                text=True,
            )
            asyncio.run(verify(session, actor, key, json.loads(baseline)))
        finally:
            session.execute(f"DROP KEYSPACE IF EXISTS {keyspace}")
    print(f"PASS {commit[:7]}: V004 to V006, three issued cursors, unfinished outbox")


if __name__ == "__main__":
    main()
