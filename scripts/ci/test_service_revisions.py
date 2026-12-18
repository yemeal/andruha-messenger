"""The release coordinator may promote only checked revisions of the target branch."""

import unittest
from unittest.mock import patch

import service_revisions


class ServiceRevisionTests(unittest.TestCase):
    repository = "example/service"
    revision = "a" * 40

    def test_develop_success_does_not_authorize_production(self):
        def fake_api(path):
            if "branch=prod" in path:
                return {"workflow_runs": []}
            if "branch=dev" in path:
                return {"workflow_runs": [{"status": "completed", "conclusion": "success"}]}
            return {"object": {"sha": self.revision}}

        with patch.object(service_revisions, "api", side_effect=fake_api):
            self.assertTrue(service_revisions.verified(self.repository, self.revision, "dev"))
            self.assertFalse(service_revisions.verified(self.repository, self.revision, "prod"))

    def test_exact_published_revision_must_pass_ci_and_belong_to_prod(self):
        with patch.object(service_revisions, "api", side_effect=[
            {"workflow_runs": [{"status": "completed", "conclusion": "success"}]},
            {"object": {"sha": "b" * 40}},
            {"status": "diverged"},
        ]):
            self.assertFalse(service_revisions.verified(self.repository, self.revision, "prod"))


if __name__ == "__main__":
    unittest.main()
