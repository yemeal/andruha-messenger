"""Check voluntary group departure through Gateway on a run_messages.py --keep stack."""

import argparse
from pathlib import Path
from uuid import uuid4, uuid7

from identity import Suite


def check(directory: Path) -> None:
    suite = Suite(directory)
    accounts = [suite.new_user(f"leave-{name}") for name in ("owner", "peer", "guest")]
    owner, peer, guest = [suite.login(email) for email, _ in accounts]
    owner_id, peer_id, _ = [user for _, user in accounts]
    group_id = str(uuid7())
    key = str(uuid7())
    root = "/api/v1/dialogues/"
    group = root + group_id
    leave = group + "/leave"

    def command(method, path, session, key, status, **kwargs):
        return suite.status(
            suite.request(
                method,
                path,
                cookies=session,
                headers={"Idempotency-Key": key},
                **kwargs,
            ),
            status,
        )

    def read(path, session, **params):
        return suite.status(
            suite.request("GET", path, cookies=session, params=params), 200
        ).json()

    creation = {"title": "Выход из группы", "initialMemberIds": [peer_id]}
    command("POST", root + "groups", owner, group_id, 200, json=creation)
    view = {"view": "groups-v1"}
    before = read(root + "sync", peer, **view)["cursor"]
    command("POST", leave, {}, key, 401)
    command("POST", leave, peer, str(uuid4()), 422)
    command("POST", leave, peer, key, 422, json={"actorId": owner_id})
    suite.status(suite.request("POST", leave, cookies=peer), 422)
    assert command("POST", leave, owner, key, 409).json()["code"] == "owner_protected"
    for _ in range(2):
        assert command("POST", leave, peer, key, 204).content == b""
    assert command("POST", leave, guest, key, 404).json()["code"] == "not_found"
    assert command("POST", leave, peer, str(uuid7()), 404).json()["code"] == "not_found"
    assert read(root, peer, **view)["items"] == []
    assert read(root, owner, **view)["items"][0]["participantIds"] == [owner_id]
    (notice,) = read(root + "sync", peer, cursor=before, **view)["items"]
    assert notice["type"] == "group.member_left" and notice["dialogId"] == group_id
    assert notice["message"] is None
    assert read(root + "sync", peer, **view)["items"] == [notice]
    assert read(root + "sync", peer)["items"] == []

    command(
        "POST", group + "/members", owner, str(uuid7()), 200, json={"userId": peer_id}
    )
    command("POST", leave, peer, key, 204)
    conflict = command("DELETE", group + "/members/" + peer_id, peer, key, 409)
    assert conflict.json()["code"] == "membership_conflict"
    latest = command(
        "POST", root + "groups", owner, group_id, 200, json=creation
    ).json()
    assert latest["version"] == 3 and peer_id in latest["participantIds"]
    (changed,) = read(root + "sync", peer, cursor=before, **view)["items"]
    assert changed["type"] == "group.members_changed"
    assert changed["dialogId"] == group_id
    assert changed["message"] is None
    assert changed["sequence"] > notice["sequence"]
    print("PASS voluntary leave, owner protection, private replay, sync and rejoin")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
