"""Check the pull result using Docker's platform-specific image inspection."""

import json
import unittest
from unittest.mock import patch

import profile_proof


class PlatformTests(unittest.TestCase):
    def test_pulled_platform_manifest(self):
        digest = "sha256:" + "d" * 64
        ref = "ghcr.io/yemeal/andruha-ci-user-profile-service@" + digest
        image = {"Descriptor": {"digest": digest}, "Os": "linux", "Architecture": "amd64"}
        with patch("profile_proof.command", return_value=json.dumps([image])):
            profile_proof.verify_pulled(ref)
        for override in ({"Architecture": "arm64"}, {"Os": "windows"},
                         {"Descriptor": {"digest": "sha256:" + "e" * 64}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                with patch("profile_proof.command", return_value=json.dumps([{**image, **override}])):
                    profile_proof.verify_pulled(ref)
