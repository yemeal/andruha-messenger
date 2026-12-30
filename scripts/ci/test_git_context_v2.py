"""Cross-check the exported Linux build context against immutable Git objects."""

import hashlib
import unittest
from unittest.mock import patch

import profile_proof
from release_io import canonical_sha256


class ContextTests(unittest.TestCase):
    def test_digest_includes_exact_bytes_paths_and_executable_bits(self):
        blob = "1" * 40
        entry = f"100755 blob {blob}\tscripts/run.sh\0".encode()
        raw = b"#!/bin/sh\necho ok\n"
        expected = canonical_sha256({"scripts/run.sh": [0o755, hashlib.sha256(raw).hexdigest()]})
        with patch("profile_proof.command", side_effect=[entry, raw]):
            self.assertEqual(profile_proof.context_digest("a" * 40), expected)
        with patch("profile_proof.command", side_effect=[entry, raw + b"\n"]):
            self.assertNotEqual(profile_proof.context_digest("a" * 40), expected)
        with patch("profile_proof.command", side_effect=[entry.replace(b"100755", b"100644"), raw]):
            self.assertNotEqual(profile_proof.context_digest("a" * 40), expected)
        with (
            patch("profile_proof.command", return_value=entry.replace(b"100755", b"120000")),
            self.assertRaises(ValueError),
        ):
            profile_proof.context_digest("a" * 40)
