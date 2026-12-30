"""Deployment plan tests. No Docker endpoints, cloud overlays or credentials."""

import copy
import unittest

from release_plan import plan, role_spec


def image(name, char):
    return "ghcr.io/yemeal/andruha-production-" + name + "@sha256:" + char * 64


def model():
    identity = image("identity-service", "a")
    roles = {
        "db": role_spec({"image": image("postgres", "b")}, kind="infra"),
        "identity": role_spec({"image": identity, "depends_on": {"db": {}}}),
        "relay": role_spec({"image": identity, "depends_on": {"identity": {}},
                            "command": ["relay"]}),
        "reconciler": role_spec({"image": identity, "depends_on": ["identity"]}),
        "web": role_spec({"image": image("web", "c")}),
        "migrate": role_spec({"image": image("messages", "d")}, kind="once"),
    }
    return {"roles": roles, "schema": {"migrate": "1" * 64}, "resources": "2" * 64}


class PlanTests(unittest.TestCase):
    def test_noop_and_frontend_only(self):
        old = model()
        same = plan(old, old)
        self.assertEqual(same["action"], "noop")
        self.assertEqual(same["pull"], [])
        self.assertEqual(same["migrations"], [])
        new = copy.deepcopy(old)
        new["roles"]["web"]["image"] = image("web", "9")
        diff = plan(old, new)
        self.assertEqual(diff["groups"], [["web"]])
        self.assertEqual(diff["unchanged"], ["db", "identity", "reconciler", "relay"])
        self.assertEqual(diff["migrations"], [])
        self.assertEqual(diff["pull"], [image("web", "9")])

    def test_shared_runtime_is_pulled_once_and_started_in_dependency_order(self):
        old, new = model(), model()
        for role in ("identity", "relay", "reconciler"):
            new["roles"][role]["image"] = image("identity-service", "3")
        diff = plan(old, new)
        self.assertEqual(diff["groups"], [["identity"], ["reconciler", "relay"]])
        self.assertEqual(diff["pull"], [image("identity-service", "3")])

    def test_effective_config_and_local_generation_change_only_the_owner(self):
        old = model()
        for change in ({"environment": {"VALUE": "do-not-export"}},
                       {"healthcheck": {"test": ["CMD", "test"]}}, {"command": ["other"]}, {}):
            new = model()
            new["roles"]["web"] = role_spec(
                {"image": image("web", "c"), **change}, generation=0 if change else 2
            )
            diff = plan(old, new)
            self.assertEqual(diff["groups"], [["web"]])
            self.assertFalse(diff["pull"])
            self.assertNotIn("do-not-export", str(new) + str(diff))

    def test_schema_infra_and_topology_changes_fail_closed(self):
        for kind in ("image", "resources", "schema", "missing", "cycle"):
            old, new = model(), model()
            if kind == "image":
                new["roles"]["db"]["image"] = image("postgres", "5")
            if kind == "resources":
                new["resources"] = "9" * 64
            if kind == "schema":
                new["schema"]["migrate"] = "8" * 64
            if kind == "missing":
                del new["roles"]["db"]
            if kind == "cycle":
                new["roles"]["identity"]["depends_on"] = ["relay"]
            with self.subTest(kind):
                self.assertEqual(plan(old, new)["action"], "blocked")

    def test_drift_blocks_even_if_the_candidate_is_identical(self):
        current = model()
        diff = plan(current, current, drift=["identity"])
        self.assertEqual(diff["action"], "reconcile")
        self.assertEqual(diff["drift"], ["identity"])

    def test_reject_mutable_images_builds_and_undefined_dependencies(self):
        with self.assertRaises(ValueError):
            role_spec({"image": "postgres:latest"})
        with self.assertRaises(ValueError):
            role_spec({"image": image("web", "c"), "build": {"context": "."}})
        new = model()
        new["roles"]["web"]["depends_on"] = ["unknown"]
        self.assertEqual(plan(model(), new)["action"], "blocked")
