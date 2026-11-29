"""Check group exclusion through Gateway on a run_messages.py --keep stack."""

import argparse
from pathlib import Path
from uuid import uuid7

from identity import Suite


def check(directory: Path) -> None:
    suite = Suite(directory)
    accounts = [suite.new_user(f"remove-{name}") for name in ("a", "b", "c")]
    a, b, c = [suite.login(email) for email, _ in accounts]
    owner, peer, target = [user for _, user in accounts]
    group_id = str(uuid7())
    root = "/api/v1/dialogues/"
    members = f"{root}{group_id}/members"
    creation = {"title": "Закрытая группа", "initialMemberIds": [peer]}

    def command(method, path, session, key, status, **kwargs):
        response = suite.request(
            method, path, cookies=session, headers={"Idempotency-Key": key}, **kwargs
        )
        return suite.status(response, status)

    def read(path, session, **params):
        response = suite.request("GET", path, cookies=session, params=params)
        return suite.status(response, 200).json()

    command("POST", root + "groups", a, group_id, 200, json=creation)
    command("POST", members, b, str(uuid7()), 200, json={"userId": target})
    view = {"view": "groups-v1"}
    before = read(root + "sync", c, **view)["cursor"]
    assert read(root, c, **view)["items"][0]["dialogId"] == group_id
    operation = str(uuid7())
    target_path = f"{members}/{target}"
    command("DELETE", f"{members}/{owner}", b, str(uuid7()), 409)
    for _ in range(2):
        command("DELETE", target_path, b, operation, 204)
    assert read(root, c, **view)["items"] == []
    assert set(read(root, a, **view)["items"][0]["participantIds"]) == {owner, peer}
    notices = read(root + "sync", c, cursor=before, **view)["items"]
    assert len(notices) == 1
    assert notices[0]["type"] == "group.member_removed"
    assert notices[0]["dialogId"] == group_id and notices[0]["message"] is None
    assert read(root + "sync", c, **view)["items"] == notices
    denied = suite.request("GET", root + group_id, cookies=c)
    assert suite.status(denied, 404).json()["code"] == "not_found"
    command("DELETE", f"{members}/{peer}", c, str(uuid7()), 404)
    command("POST", members, b, str(uuid7()), 200, json={"userId": target})
    command("DELETE", target_path, b, operation, 204)
    current = command("POST", root + "groups", a, group_id, 200, json=creation).json()
    assert current["version"] == 4 and target in current["participantIds"]
    assert len(read(root, c, **view)["items"]) == 1
    print("PASS exclusion, owner protection, private sync, retry and rejoin")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
