"""Verify profile privacy and group reads during a private Profile outage."""

import argparse
from pathlib import Path
from uuid import UUID, uuid7

from identity import Suite


def check(directory: Path) -> None:
    suite = Suite(directory)
    a_email, a_id = suite.new_user("group-profile-a")
    b_email, b_id = suite.new_user("group-profile-b")
    a, b = suite.login(a_email), suite.login(b_email)
    root = "/api/v1/dialogues"
    dialog = str(uuid7())
    detail = f"{root}/{dialog}?view=groups-v1"

    def request(method, path, actor, **kwargs):
        return suite.status(suite.request(method, path, cookies=actor, **kwargs), 200)

    try:
        request(
            "POST",
            root + "/groups",
            a,
            headers={"Idempotency-Key": dialog},
            json={"title": "Profile fallback", "initialMemberIds": [b_id]},
        )
        # Profile's public PATCH does not provision avatars. Seed only this new
        # fixture in the private E2E database and set visibility through the API.
        suite.sql(
            "profile-postgres",
            f"UPDATE profiles SET avatar_key='fixture/avatar' WHERE user_id='{UUID(b_id)}'",
        )
        settings = request("GET", "/api/v1/settings/me", b)
        request(
            "PATCH",
            "/api/v1/settings/me",
            b,
            headers={
                "If-Match": settings.headers["etag"],
                "Idempotency-Key": str(uuid7()),
            },
            json={"privacy": {"who_can_see_avatar": "NOBODY"}},
        )
        for viewer, expected in ((b, "fixture/avatar"), (a, None)):
            profiles = request("GET", detail, viewer).json()["profiles"]
            assert (
                next(p for p in profiles if p["userId"] == b_id)["avatarKey"]
                == expected
            )

        suite.dc("stop", "user-profile-service")
        try:
            unavailable = request("GET", detail, a).json()
            assert unavailable["profiles"] == []
            assert set(unavailable["participantIds"]) == {a_id, b_id}
            sent = request(
                "POST",
                f"{root}/{dialog}/messages",
                a,
                json={"clientMessageId": str(uuid7()), "text": "Profile is offline"},
            )
            assert sent.json()["message"]["position"] == 1
        finally:
            suite.dc("start", "user-profile-service")
        suite.eventually(
            lambda: len(request("GET", detail, a).json()["profiles"]) == 2,
            "Profile lookup recovers",
        )
    finally:
        suite.executor.shutdown(wait=True)
    print("PASS viewer-specific avatar, Profile outage, send and recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory)
