"""Check group creation on the isolated stack from run_messages.py --keep."""

import argparse
from pathlib import Path
from uuid import uuid7

from identity import Suite


def check(directory: Path) -> None:
    suite = Suite(directory)
    accounts = [suite.new_user(f"group-{label}") for label in ("a", "b", "c")]
    cookies = [suite.login(email) for email, _ in accounts]
    owner, *members = [user for _, user in accounts]
    path = "/api/v1/dialogues/groups"
    group_id = str(uuid7())
    headers = {"Idempotency-Key": group_id}
    body = {"title": "Учебная группа", "initialMemberIds": members}

    def create(payload, key=headers):
        return suite.request(
            "POST", path, cookies=cookies[0], headers=key, json=payload
        )

    first = suite.status(create(body), 200).json()
    assert first["dialogId"] == group_id and first["ownerId"] == owner
    assert set(first["participantIds"]) == {owner, *members}
    assert suite.status(create(body), 200).json() == first
    suite.status(create(body | {"title": "Другая группа"}), 409)
    suite.status(create(body | {"actorId": members[0]}), 422)
    suite.status(suite.request("POST", path, headers=headers, json=body), 401)
    suite.status(
        create(
            {"title": "Unknown", "initialMemberIds": [str(uuid7())]},
            {"Idempotency-Key": str(uuid7())},
        ),
        409,
    )

    def read(session, resource, **params):
        return suite.request(
            "GET", "/api/v1/dialogues/" + resource, cookies=session, params=params
        )

    for session in cookies:
        cards = suite.status(read(session, "", view="groups-v1"), 200).json()["items"]
        assert [card["dialogId"] for card in cards] == [group_id]
        assert set(cards[0]["participantIds"]) == {owner, *members}
        assert suite.status(read(session, ""), 200).json()["items"] == []
        sync = suite.status(read(session, "sync", view="groups-v1"), 200).json()
        assert [(item["type"], item["dialogId"]) for item in sync["items"]] == [
            ("group.created", group_id)
        ]
        assert (
            suite.status(
                read(session, "sync", view="groups-v1", cursor=sync["cursor"]), 200
            ).json()["items"]
            == []
        )
        suite.status(read(session, "sync", cursor=sync["cursor"]), 400)
        legacy = suite.status(read(session, "sync"), 200).json()
        assert legacy["items"] == [] and not legacy["hasMore"]
    print("PASS group create, replay, registration, actor, cards and sync for A/B/C")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
