"""Candidate fingerprint and role-contract regression checks."""

import copy
import unittest

from release_plan import plan
from release_shadow import APP_ROLES, INFRA_ROLES, SCHEMAS, make_lock


def fixture():
    images = {app: f"ghcr.io/yemeal/andruha-production-{app}@sha256:{index:064x}"
              for index, app in enumerate(APP_ROLES, 1)}
    services = {role: {"image": images[app]} for app, roles in APP_ROLES.items()
                for role in roles}
    pins = {}
    for role, name in INFRA_ROLES.items():
        services[role] = {"image": name + ":1"}
        pins[name + ":1"] = name + "@sha256:" + "f" * 64
    services["minio"]["profiles"] = ["local-minio"]
    services["identity-cassandra"]["profiles"] = ["unused-identity-cassandra"]
    services["web"]["environment"] = {"LOCAL": "no-plaintext-in-report"}
    return dict(model={"services": services, "networks": {"default": {}}}, images=images,
                pins=pins, sources={app: "a"*40 for app in APP_ROLES},
                schema={app: "b"*64 for app in SCHEMAS},
                files={"test_suite_sha256": "c"*64, "policy_sha256": "d"*64},
                audit={"root_commit": "a"*40, "attempt": 1})


class ShadowTests(unittest.TestCase):
    def test_metadata_does_not_change_fingerprint(self):
        facts = fixture()
        first = make_lock(**facts)
        facts["audit"].update(root_commit="e"*40, attempt=3)
        facts["sources"]["web"] = "b"*40
        second = make_lock(**facts)
        self.assertNotEqual(first["audit"], second["audit"])
        self.assertEqual(first["release_inputs_sha256"], second["release_inputs_sha256"])
        self.assertTrue(second["shadow_only"])
        self.assertNotIn("no-plaintext-in-report", str(second))
        self.assertEqual(len(second["content"]["roles"]), 24)

    def test_new_runtime_changes_only_web(self):
        facts = fixture()
        before = make_lock(**facts)
        web = "ghcr.io/yemeal/andruha-production-web@sha256:" + "a" * 64
        facts["images"]["web"] = web
        facts["model"]["services"]["web"]["image"] = web
        after = make_lock(**facts)
        self.assertNotEqual(before["release_inputs_sha256"], after["release_inputs_sha256"])
        diff = plan(before["content"], after["content"])
        self.assertEqual(diff["groups"], [["web"]])
        self.assertEqual(diff["migrations"], [])
        self.assertNotIn("minio", diff["unchanged"])

    def test_altered_overlay_suite_policy_or_migration_invalidates_equivalence(self):
        original = fixture()
        for field in ("overlays_sha256", "policy_sha256", "test_suite_sha256",
                      "deployment_scripts_sha256", "schema", "effective_config"):
            changed = copy.deepcopy(original)
            if field == "schema":
                changed["schema"]["object-storage-service"] = "1" * 64
            elif field == "effective_config":
                changed["model"]["services"]["web"]["healthcheck"] = {"test": ["NONE"]}
            else:
                changed["files"][field] = "0"*64
            self.assertNotEqual(make_lock(**original)["release_inputs_sha256"],
                                make_lock(**changed)["release_inputs_sha256"], field)

    def test_missing_role_unreviewed_infra_and_wrong_image_owner_block(self):
        for issue in ("missing", "unknown", "infra", "mismatch", "build"):
            data = fixture()
            services = data["model"]["services"]
            if issue == "missing":
                del services["identity-relay"]
            if issue == "unknown":
                services["new-container"] = services["web"]
            if issue == "infra":
                services["profile-postgres"]["image"] = "postgres:latest"
            if issue == "mismatch":
                services["identity-relay"]["image"] = data["images"]["web"]
            if issue == "build":
                services["api-gateway"]["build"] = "."
            with self.subTest(issue), self.assertRaises(ValueError):
                make_lock(**data)
