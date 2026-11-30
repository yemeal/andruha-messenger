"""Check versioned message changes through the real API Gateway."""

from uuid import uuid7

from identity import Suite


def check_message_changes(suite: Suite) -> None:
    root = "/api/v1/dialogues"
    alice, _ = suite.new_user("m2-author")
    bob, bob_id = suite.new_user("m2-owner")
    charlie, charlie_id = suite.new_user("m2-observer")
    a, b, c = (suite.login(email) for email in (alice, bob, charlie))

    def request(method, path, actor, status=200, **kwargs):
        response = suite.status(
            suite.request(method, path, cookies=actor, **kwargs), status
        )
        return response.json() if status != 204 else None

    def key():
        return {"Idempotency-Key": str(uuid7())}

    direct = request("POST", root + "/direct", a, 201, json={"peerId": bob_id})
    saved = request("POST", root + "/saved", a, 201)
    group = request(
        "POST",
        root + "/groups",
        a,
        headers=key(),
        json={"title": "Gateway M2", "initialMemberIds": [bob_id, charlie_id]},
    )
    group_id = group["dialogId"]
    request(
        "POST",
        f"{root}/{group_id}/ownership",
        a,
        headers=key(),
        json={"newOwnerId": bob_id},
    )
    sync = root + "/sync"
    groups = {"view": "groups-v1"}
    compact = {"messageView": "tombstones-v1"}
    cursor = request("GET", sync, a, params=groups)["cursor"]
    for dialog_id, reader, deleter in (
        (direct["dialog"]["dialogId"], b, a),
        (saved["dialog"]["dialogId"], a, a),
        (group_id, b, b),
    ):
        dialog = f"{root}/{dialog_id}"
        messages = dialog + "/messages"
        send = {"clientMessageId": str(uuid7()), "text": "first text"}
        original = request("POST", messages, a, json=send)["message"]
        point = messages + "/" + original["messageId"]
        first_headers = {**key(), "If-Match": '"1"'}
        second_headers = {**key(), "If-Match": '"2"'}
        first = request(
            "PATCH", point, a, headers=first_headers, json={"text": "second text"}
        )
        latest = request(
            "PATCH", point, a, headers=second_headers, json={"text": "third text"}
        )
        assert first["version"] == 2
        assert latest["version"] == 3 and latest["position"] == original["position"]
        assert (
            request(
                "PATCH", point, a, headers=first_headers, json={"text": "second text"}
            )
            == first
        )
        assert request("GET", point, reader) == latest
        assert request("POST", messages, a, json=send)["message"] == latest
        assert (
            request(
                "PATCH",
                point,
                a,
                412,
                headers={**key(), "If-Match": '"2"'},
                json={"text": "stale"},
            )["code"]
            == "message_version_conflict"
        )

        if dialog_id == group_id:
            request("DELETE", point, c, 403, headers=key())
        delete_headers = key()
        tombstone = request("DELETE", point, deleter, headers=delete_headers)
        assert tombstone == {
            "dialogId": dialog_id,
            "messageId": original["messageId"],
            "position": original["position"],
            "version": 4,
            "isDeleted": True,
        }
        assert request("DELETE", point, deleter, headers=delete_headers) == tombstone
        assert (
            request(
                "PATCH", point, a, headers=first_headers, json={"text": "second text"}
            )
            == tombstone
        )
        redacted = {**latest, "text": None, "attachmentIds": [], "version": 4}
        assert request("GET", point, reader) == redacted
        assert request("POST", messages, a, params=compact, json=send)["message"] == (
            tombstone
        )
        assert request("GET", messages, reader, params=compact)["items"] == [tombstone]
        assert (
            request("GET", dialog, reader, params=compact)["lastMessage"] == tombstone
        )
        card = next(
            item
            for item in request("GET", root + "/", reader, params=groups | compact)[
                "items"
            ]
            if item["dialogId"] == dialog_id
        )
        assert card["lastMessage"] == tombstone
        events = request("GET", sync, a, params=groups | compact | {"cursor": cursor})[
            "items"
        ]
        changes = [event for event in events if event["dialogId"] == dialog_id]
        assert sum(event["type"] == "message.deleted.v1" for event in changes) == 1
        assert all(event["message"] in (tombstone, None) for event in changes)

    request("DELETE", f"{root}/{group_id}/members/{charlie_id}", b, 204, headers=key())
    request("GET", f"{root}/{group_id}/messages", c, 404)
    assert all(
        event["message"] is None
        for event in request("GET", sync, c, params=groups)["items"]
    )
