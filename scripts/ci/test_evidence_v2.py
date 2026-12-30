"""Only verified GitHub artifacts and the exact push invocation can supply evidence."""

import hashlib
import io
import json
import unittest
import zipfile
from unittest.mock import patch

from profile_proof import check_signature
from release_io import decode, read_artifact


def archive(name="service-build.json", payload=b"{}"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr(name, payload)
    data = stream.getvalue()
    return data, {"id": 8, "size_in_bytes": len(data), "expired": False, "workflow_run": {"id": 7},
                  "digest": "sha256:" + hashlib.sha256(data).hexdigest()}


class EvidenceTests(unittest.TestCase):
    def test_artifact_is_pinned_before_decoding(self):
        raw, facts = archive()
        with patch("release_io.command", return_value=raw):
            self.assertEqual(read_artifact("owner/repo", 7, facts, {"service-build.json"}),
                             {"service-build.json": b"{}"})
            for bad in [{"digest": "sha256:" + "f"*64}, {"expired": True},
                        {"workflow_run": {"id": 6}}]:
                with self.subTest(bad), self.assertRaises(ValueError):
                    read_artifact("owner/repo", 7, {**facts, **bad}, {"service-build.json"})

    def test_traversal_and_oversized_uncompressed_content_are_rejected(self):
        for raw, facts in (archive("../service-build.json"), archive(payload=b"x"*5000)):
            with patch("release_io.command", return_value=raw), self.assertRaises(ValueError):
                read_artifact("owner/repo", 7, facts, {"service-build.json"}, max_size=2048)

    def test_duplicate_keys_are_rejected_at_every_depth(self):
        with self.assertRaises(ValueError):
            decode(b'{"run":{"id":1,"id":2}}')

    def test_signature_is_bound_to_attempt_and_event(self):
        run = {"head_branch": "dev", "head_sha": "f"*40, "id": 120, "run_attempt": 2}
        for attempt, event in [(2, "push"), (1, "push"), (2, "pull_request")]:
            url = f"https://github.com/yemeal/andruha-user-profile-service/actions/runs/120/attempts/{attempt}"
            predicate = {
                "runDetails": {"metadata": {"invocationId": url}},
                "buildDefinition": {"internalParameters": {"github": {"event_name": event}}},
            }
            result = json.dumps([{"verificationResult": {"statement": {"predicate": predicate}}}])
            with self.subTest(attempt=attempt, event=event), patch("profile_proof.command", return_value=result):
                if attempt == 2 and event == "push":
                    check_signature(b"{}", run)
                else:
                    with self.assertRaises(ValueError):
                        check_signature(b"{}", run)
