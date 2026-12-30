"""Migration must retain the required service gates and use one exact runtime."""

import unittest
from pathlib import Path
from unittest.mock import patch

from render_service_ci import render


class MigrationTests(unittest.TestCase):
    def test_refuse_unrecognised_build_step_even_with_matching_job_names(self):
        old = """name: CI
jobs:
  secret-scan:
    name: Secret scan
  quality:
    name: Quality and tests
    steps:
      - run: docker buildx build --load -t link-preview-ci .
"""
        with (
            patch("render_service_ci.sp.check_output", return_value=old),
            self.assertRaises(ValueError),
        ):
            render(Path("link-preview-service"), "1" * 40)
