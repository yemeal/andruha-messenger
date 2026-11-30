"""Exercise M1 through the real Gateway on a private run_messages.py --keep stack."""

import argparse
from pathlib import Path
from uuid import uuid7

from identity import Suite


def check(directory: Path) -> None:
    suite = Suite(directory)
    accounts = [suite.new_user("group-text-" + name) for name in ("a", "b", "c")]
    a, b, c = [suite.login(email) for email, _ in accounts]
    a_id, b_id, c_id = [uid for _, uid in accounts]
    dialog = str(uuid7())
    root = "/api/v1/dialogues"
    resource = f"{root}/{dialog}"

    def request(method, path, actor, status=200, **kwargs):
        return suite.status(
            suite.request(method, path, cookies=actor, **kwargs), status
        )

    def key():
        return {"Idempotency-Key": str(uuid7())}

    def send(actor, text):
        body = {"clientMessageId": str(uuid7()), "text": text}
        result = request("POST", resource + "/messages", actor, json=body).json()[
            "message"
        ]
        assert (
            request("POST", resource + "/messages", actor, json=body).json()["message"]
            == result
        )
        return result

    request(
        "POST",
        root + "/groups",
        a,
        headers={"Idempotency-Key": dialog},
        json={"title": "Gateway M1", "initialMemberIds": [b_id]},
    )
    first = send(a, "before C joined")
    request("POST", resource + "/members", b, headers=key(), json={"userId": c_id})
    assert request("GET", resource + "/messages", c).json()["items"] == [first]
    assert (
        request(
            "PATCH", resource + "/group", c, headers=key(), json={"title": "New"}
        ).json()["title"]
        == "New"
    )
    second = send(c, "text by C")
    snapshot = request("GET", resource + "?view=groups-v1", b).json()
    assert snapshot["group"]["title"] == "New" and snapshot["lastMessage"] == second
    expected_profiles = request(
        "POST", "/api/v1/profiles/batch", b, json={"user_ids": [a_id, b_id, c_id]}
    ).json()
    expected = {
        profile["user_id"]: (profile["display_name"], profile["avatar_key"])
        for profile in expected_profiles
    }
    assert len(expected) == 3
    assert {
        profile["userId"]: (profile["displayName"], profile["avatarKey"])
        for profile in snapshot["profiles"]
    } == expected
    sync = root + "/sync?view=groups-v1"
    cursor = request("GET", sync, c).json()["cursor"]
    request(
        "POST", resource + "/ownership", a, headers=key(), json={"newOwnerId": b_id}
    )
    request("DELETE", resource + "/members/" + c_id, b, 204, headers=key())
    request("GET", resource + "/messages", c, 404)
    assert request("GET", resource + "/messages", b).json()["items"] == [first, second]
    assert [
        e["type"] for e in request("GET", sync + "&cursor=" + cursor, c).json()["items"]
    ] == ["group.member_removed"]
    request("POST", resource + "/leave", a, 204, headers=key())
    print(
        "PASS M1 group text, metadata, profile visibility, ownership, removal and history"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
