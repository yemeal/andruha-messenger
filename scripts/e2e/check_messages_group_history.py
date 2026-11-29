"""Cross a Cassandra position bucket through the authenticated Gateway."""

import argparse
from pathlib import Path
from uuid import uuid7

from identity import Suite


def check(directory: Path) -> None:
    suite = Suite(directory)
    try:
        owner_email, _ = suite.new_user("group-history-owner")
        peer_email, peer_id = suite.new_user("group-history-reader")
        owner, peer = suite.login(owner_email), suite.login(peer_email)
        dialog = str(uuid7())
        root = "/api/v1/dialogues"
        history = f"{root}/{dialog}/messages"
        suite.status(
            suite.request(
                "POST",
                root + "/groups",
                cookies=owner,
                headers={"Idempotency-Key": dialog},
                json={"title": "History snapshot", "initialMemberIds": [peer_id]},
            ),
            200,
        )

        def send(position):
            result = suite.status(
                suite.request(
                    "POST",
                    history,
                    cookies=owner,
                    json={"text": str(position), "clientMessageId": str(uuid7())},
                ),
                200,
            )
            assert result.json()["message"]["position"] == position

        for position in range(1, 258):
            send(position)
        page = suite.status(
            suite.request("GET", history, cookies=peer, params={"limit": 100}), 200
        ).json()
        positions = [m["position"] for m in page["items"]]
        cursor = page["nextCursor"]
        assert cursor and positions == list(range(1, 101))
        suite.status(
            suite.request("GET", history, cookies=owner, params={"cursor": cursor}), 400
        )
        send(258)
        while cursor:
            page = suite.status(
                suite.request(
                    "GET",
                    history,
                    cookies=peer,
                    params={"cursor": cursor, "limit": 100},
                ),
                200,
            ).json()
            positions.extend(m["position"] for m in page["items"])
            cursor = page["nextCursor"]
        assert positions == list(range(1, 258))
        print(
            "PASS 257 positions across buckets, foreign cursor denied, late send outside snapshot"
        )
    finally:
        suite.executor.shutdown(wait=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
