"""Verify receipt write and read paths through a running isolated Gateway stack."""

import argparse
from pathlib import Path
from uuid import uuid7

from identity import Suite

ROOT = "/api/v1/dialogues"
RECEIPTS = {"receiptView": "watermarks-v1"}
GROUP_RECEIPTS = RECEIPTS | {"view": "groups-v1"}


def write_key():
    return {"Idempotency-Key": str(uuid7())}


def check(directory: Path):
    suite = Suite(directory)

    def request(method, path, cookies, expected=200, **kwargs):
        response = suite.request(method, ROOT + path, cookies=cookies, **kwargs)
        suite.status(response, expected)
        return response.json() if expected != 204 else None

    def send(dialog, actor, text):
        return request(
            "POST",
            f"/{dialog}/messages",
            actor,
            json={"clientMessageId": str(uuid7()), "text": text},
        )["message"]

    def acknowledgment(message):
        return {"kind": "READ", "throughMessageId": message["messageId"]}

    try:
        accounts = [suite.new_user(f"m3-{label}") for label in ("a", "b", "c")]
        a, b, c = [suite.login(email) for email, _ in accounts]
        _, b_id, c_id = [user_id for _, user_id in accounts]
        direct = request("POST", "/direct", a, 201, json={"peerId": b_id})["dialog"][
            "dialogId"
        ]
        direct_message = send(direct, a, "Direct receipt")
        direct_body = acknowledgment(direct_message)
        request("POST", f"/{direct}/receipts", {}, 401, json=direct_body)
        request("POST", f"/{direct}/receipts", c, 404, json=direct_body)
        request("POST", f"/{direct}/receipts", a, 403, json=direct_body)
        direct_receipt = request("POST", f"/{direct}/receipts", b, json=direct_body)
        assert direct_receipt["watermark"]["readerId"] == b_id
        assert (
            direct_receipt["watermark"]["readThrough"]
            == direct_receipt["watermark"]["deliveredThrough"]
        )
        direct_readers = f"/{direct}/messages/{direct_message['messageId']}/readers"
        assert request("GET", direct_readers, a)["items"] == [
            {"readerId": b_id, "statusVersion": 2}
        ]
        print("PASS Direct ACK, actor privacy and readers through Gateway", flush=True)

        group = request(
            "POST",
            "/groups",
            a,
            headers=write_key(),
            json={"title": "M3 receipts", "initialMemberIds": [b_id, c_id]},
        )["dialogId"]
        first = send(group, a, "First author")
        last = send(group, b, "Second author")
        body = acknowledgment(last)
        cursors = [
            request("GET", "/sync", actor, params=GROUP_RECEIPTS)["cursor"]
            for actor in (a, b)
        ]
        confirmed = request("POST", f"/{group}/receipts", c, json=body)
        watermark = confirmed["watermark"]
        assert watermark["readerId"] == c_id
        assert watermark["readThrough"] == {
            "messageId": last["messageId"],
            "position": 2,
        }
        event_ids = []
        for actor, cursor in zip((a, b), cursors, strict=True):
            page = request(
                "GET", "/sync", actor, params=GROUP_RECEIPTS | {"cursor": cursor}
            )
            (event,) = page["items"]
            assert event["receipt"] == watermark
            assert event["type"] == "receipt.watermark_advanced.v2"
            event_ids.append(event["eventId"])
        assert event_ids[0] != event_ids[1]
        assert (
            request("GET", f"/{group}/messages", a, params=RECEIPTS)["items"][0][
                "deliveryStatus"
            ]
            == "READ"
        )
        print("PASS Group ACK reaches both authors and updates history", flush=True)

        suite.dc("restart", "messages-dialogues-service")
        suite.eventually(
            lambda: (
                suite.request("GET", ROOT + f"/{group}", cookies=a).status_code == 200
            ),
            "Messages restart with durable receipts",
            timeout=90,
        )
        replay = request("POST", f"/{group}/receipts", c, json=body)
        assert replay == {"changed": False, "watermark": watermark}
        request("POST", f"/{group}/receipts", b, json=acknowledgment(first))
        readers = f"/{group}/messages/{first['messageId']}/readers"
        request("DELETE", f"/{group}/members/{c_id}", a, 204, headers=write_key())
        request("POST", f"/{group}/receipts", c, 404, json=body)
        request("GET", readers, c, 404)
        page = request("GET", readers, a, params={"limit": 1})
        rest = request(
            "GET", readers, a, params={"limit": 1, "cursor": page["nextCursor"]}
        )
        assert {item["readerId"] for item in page["items"] + rest["items"]} == {
            b_id,
            c_id,
        }
        assert rest["nextCursor"] is None
        print(
            "PASS restart, readers pagination and removal through Gateway", flush=True
        )
    finally:
        suite.executor.shutdown(wait=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
