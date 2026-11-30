"""Exercise compatible message views and rejoin through a real Gateway."""

import argparse
from pathlib import Path
from uuid import uuid7

from identity import Suite

ROOT = "/api/v1/dialogues"
COMPACT = {"messageView": "tombstones-v1"}
GROUPS = {"view": "groups-v1"}


def key():
    return {"Idempotency-Key": str(uuid7())}


def check(directory: Path):
    suite = Suite(directory)

    def request(method, path, cookies, status=200, **kwargs):
        response = suite.request(method, ROOT + path, cookies=cookies, **kwargs)
        suite.status(response, status)
        return response.json() if status != 204 else None

    try:
        accounts = [suite.new_user(f"m1-m2-view-{label}") for label in ("a", "b", "c")]
        a, b, c = [suite.login(email) for email, _ in accounts]
        _, b_id, c_id = [user_id for _, user_id in accounts]
        saved = request("POST", "/saved", a, 201)["dialog"]["dialogId"]
        direct = request("POST", "/direct", a, 201, json={"peerId": b_id})["dialog"][
            "dialogId"
        ]
        group = request(
            "POST",
            "/groups",
            a,
            headers=key(),
            json={"title": "Compatible views", "initialMemberIds": [b_id, c_id]},
        )["dialogId"]
        request(
            "POST", f"/{group}/ownership", a, headers=key(), json={"newOwnerId": b_id}
        )

        for dialog, reader, deleter in ((saved, a, a), (direct, b, a), (group, b, b)):
            path = f"/{dialog}/messages"
            sync_cursor = request("GET", "/sync", reader, params=GROUPS)["cursor"]
            body = {"clientMessageId": str(uuid7()), "text": "Before edit"}
            message = request("POST", path, a, json=body)["message"]
            point = path + "/" + message["messageId"]
            edit_key = key() | {"If-Match": '"1"'}
            edit = {"text": "Before deletion"}
            edited = request("PATCH", point, a, headers=edit_key, json=edit)
            assert edited["version"] == 2 and edited["position"] == message["position"]
            if dialog == group:
                request("DELETE", point, c, 403, headers=key())
            delete_key = key()
            compact = request("DELETE", point, deleter, headers=delete_key)
            assert compact == {
                "dialogId": dialog,
                "messageId": message["messageId"],
                "position": message["position"],
                "version": 3,
                "isDeleted": True,
            }
            assert request("DELETE", point, deleter, headers=delete_key) == compact
            assert request("PATCH", point, a, headers=edit_key, json=edit) == compact

            legacy = {**edited, "text": None, "attachmentIds": [], "version": 3}
            for view, expected in (({}, legacy), (COMPACT, compact)):
                assert request("GET", point, reader, params=view) == expected
                assert request("GET", path, reader, params=view)["items"] == [expected]
                card = request("GET", f"/{dialog}", reader, params=GROUPS | view)
                assert card["lastMessage"] == expected
                sent = request("POST", path, a, json=body, params=view)
                assert sent["message"] == expected
                page = request(
                    "GET",
                    "/sync",
                    reader,
                    params=GROUPS | view | {"cursor": sync_cursor},
                )
                snapshots = [
                    item["message"] for item in page["items"] if item["message"]
                ]
                assert snapshots and all(item == expected for item in snapshots)
        print("PASS legacy, opt-in, edit, delete and replay in Direct, Saved and Group")

        before = request("GET", "/sync", c, params=GROUPS)["cursor"]
        members = f"/{group}/members"
        request("DELETE", f"{members}/{c_id}", b, 204, headers=key())
        removed = request("GET", "/sync", c, params=GROUPS | {"cursor": before})
        assert [item["type"] for item in removed["items"]] == ["group.member_removed"]
        request("GET", f"/{group}", c, 404, params=GROUPS)
        add_key = key()
        for _ in range(2):
            request("POST", members, b, headers=add_key, json={"userId": c_id})
        rejoined = request(
            "GET", "/sync", c, params=GROUPS | {"cursor": removed["cursor"]}
        )
        assert [(item["type"], item["dialogId"]) for item in rejoined["items"]] == [
            ("group.members_changed", group)
        ]
        print("PASS exclusion and rejoin from the saved Gateway sync cursor")
    finally:
        suite.executor.shutdown(wait=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
