"""Verify membership changes through Gateway on an isolated Messages E2E stack."""

import argparse
from pathlib import Path
from uuid import uuid7

from identity import Suite


def check(directory: Path) -> None:
    suite = Suite(directory)
    owner_email, owner = suite.new_user("group-owner")
    peer_email, peer = suite.new_user("group-peer")
    new_email, newcomer = suite.new_user("group-new")
    owner_session = suite.login(owner_email)
    peer_session = suite.login(peer_email)
    new_session = suite.login(new_email)
    group_id = str(uuid7())
    create = suite.request(
        "POST",
        "/api/v1/dialogues/groups",
        cookies=owner_session,
        headers={"Idempotency-Key": group_id},
        json={"title": "Практика", "initialMemberIds": [peer]},
    )
    assert suite.status(create, 200).json()["dialogId"] == group_id
    members = f"/api/v1/dialogues/{group_id}/members"

    def add(session, user, key):
        return suite.request(
            "POST",
            members,
            cookies=session,
            headers={"Idempotency-Key": key},
            json={"userId": user},
        )

    suite.status(add(new_session, newcomer, str(uuid7())), 404)
    unknown = suite.status(add(peer_session, str(uuid7()), str(uuid7())), 409)
    assert unknown.json()["code"] == "user_not_registered"
    key = str(uuid7())
    accepted = suite.status(add(peer_session, newcomer, key), 200).json()
    assert accepted["version"] == 2
    assert set(accepted["participantIds"]) == {owner, peer, newcomer}
    assert suite.status(add(peer_session, newcomer, key), 200).json() == accepted
    suite.status(add(peer_session, owner, key), 409)
    listing = suite.request(
        "GET", "/api/v1/dialogues/", cookies=new_session, params={"view": "groups-v1"}
    )
    assert [
        card["dialogId"] for card in suite.status(listing, 200).json()["items"]
    ] == [group_id]
    print("PASS member authorization, Identity eligibility, replay and newcomer card")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
