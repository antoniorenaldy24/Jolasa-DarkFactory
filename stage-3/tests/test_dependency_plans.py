import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from planner import make_plan, starting_plan
from state import State
from storage import Store


class DependencyPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.reset = {
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                             "windows": list(range(7))}],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        }
        self.call("POST", "/_test/reset", body=self.reset)

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None):
        headers = {"Idempotency-Key": uuid.uuid4().hex}
        if role is not None:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return self.api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, package, version, requires=None, ecosystem="plain"):
        body = {"ecosystem": ecosystem, "package": package, "version": version, "day": 0}
        if requires is not None:
            body["requires"] = requires
        self.assertEqual(self.call("POST", "/releases", "feed", body)[0], 201)

    def advisory(self, package="libz", fixed="3.0.0", ecosystem="plain"):
        self.assertEqual(self.call("POST", "/advisories", "feed", {
            "advisory_id": "A1", "ecosystem": ecosystem, "package": package,
            "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
            "severity": 75, "likelihood": 120, "day": 0,
        })[0], 201)

    def scan(self, packages, day=1, deployment_id="d1"):
        rows = [{"ecosystem": ecosystem, "package": package, "version": version}
                for ecosystem, package, version in packages]
        self.assertEqual(self.call("POST", f"/deployments/{deployment_id}/scans", "scanner",
                                   {"day": day, "packages": rows})[0], 200)

    def test_requirement_repair_uses_oldest_version_that_holds(self):
        for value in ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "2.0.0"):
            self.release("libz", value)
        self.release("app", "1.0.0", [{"package": "libz", "range": {
            "introduced": "1.2.0", "fixed": "2.0.0"}}])
        self.advisory()
        self.scan([("plain", "app", "1.0.0"), ("plain", "libz", "1.0.0")])
        status, answer = self.call("POST", "/plans", "ops", {"day": 7, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(answer["plan"]["upgrades"], [{
            "deployment_id": "d1", "ecosystem": "plain", "package": "libz",
            "version": "1.2.0",
        }])

    def test_simultaneous_upgrades_satisfy_requirements_in_both_directions(self):
        for value in ("1.0.0", "1.1.0", "2.0.0"):
            self.release("libz", value, ecosystem="wren")
        self.release("api", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": "1.1.0"}}], ecosystem="wren")
        self.release("worker", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": "1.1.0"}}], ecosystem="wren")
        self.release("api", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.1.0", "fixed": None}}], ecosystem="wren")
        self.release("worker", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.1.0", "fixed": "2.0.0"}}], ecosystem="wren")
        self.advisory(fixed="1.1.0", ecosystem="wren")
        self.scan([("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
                   ("wren", "worker", "1.0.0")], day=0)
        upgrades = make_plan(self.state, 0, 3)
        self.assertEqual({(row["package"], row["version"]) for row in upgrades},
                         {("libz", "1.1.0"), ("api", "2.0.0"), ("worker", "2.0.0")})
        self.assertEqual(make_plan(self.state, 0, 2), [])

    def test_an_upgrade_cannot_break_an_installed_packages_requirement(self):
        self.release("libz", "1.0.0")
        self.release("libz", "2.0.0")
        self.release("app", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": "2.0.0"}}])
        self.advisory(fixed="2.0.0")
        self.scan([("plain", "libz", "1.0.0"), ("plain", "app", "1.0.0")], day=0)
        self.assertEqual(make_plan(self.state, 0, 1), [])

    def test_an_upgrade_cannot_introduce_an_unmet_requirement(self):
        self.release("libz", "1.0.0")
        self.release("app", "1.0.0")
        self.release("app", "2.0.0", [{"package": "libz", "range": {
            "introduced": "3.0.0", "fixed": None}}])
        self.advisory(package="app", fixed="2.0.0")
        self.scan([("plain", "libz", "1.0.0"), ("plain", "app", "1.0.0")], day=0)
        self.assertEqual(make_plan(self.state, 0, 1), [])

    def test_compatible_sets_share_slots_across_deployments(self):
        self.assertEqual(self.call("POST", "/_test/reset", body={
            **self.reset,
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
            ],
        })[0], 204)
        for value in ("1.0.0", "1.1.0", "2.0.0"):
            self.release("libz", value, ecosystem="wren")
        for package in ("api", "worker"):
            self.release(package, "1.0.0", [{"package": "libz", "range": {
                "introduced": None, "fixed": "1.1.0"}}], ecosystem="wren")
        self.release("api", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.1.0", "fixed": None}}], ecosystem="wren")
        self.release("worker", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.1.0", "fixed": "2.0.0"}}], ecosystem="wren")
        self.advisory(fixed="1.1.0", ecosystem="wren")
        packages = [("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
                    ("wren", "worker", "1.0.0")]
        self.scan(packages, day=0)
        self.assertEqual(self.call("POST", "/deployments/d2/scans", "scanner", {
            "day": 0, "packages": [{"ecosystem": ecosystem, "package": package,
                                    "version": value} for ecosystem, package, value in packages],
        })[0], 200)

        upgrades = make_plan(self.state, 0, 4)
        self.assertEqual(len(upgrades), 6)
        self.assertEqual({row["deployment_id"] for row in upgrades}, {"d1", "d2"})
        self.assertEqual({(row["package"], row["version"]) for row in upgrades},
                         {("libz", "1.1.0"), ("api", "2.0.0"), ("worker", "2.0.0")})
        self.assertEqual(len({(row["ecosystem"], row["package"], row["version"])
                              for row in upgrades}), 3)

    def test_full_shared_slot_groups_cover_every_deployment(self):
        self.assertEqual(self.call("POST", "/_test/reset", body={
            **self.reset,
            "deployments": [
                {"deployment_id": deployment_id, "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))}
                for deployment_id in ("d1", "d2", "d3")
            ],
        })[0], 204)
        for value in ("1.0.0", "1.5.0"):
            self.release("libz", value, ecosystem="wren")
        self.release("app", "1.0.0", [{"package": "libz", "range": {
            "introduced": "1.0.0", "fixed": "2.0.0"}}], ecosystem="wren")
        self.release("app", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.5.0", "fixed": "2.0.0"}}], ecosystem="wren")
        self.advisory(package="app", fixed="2.0.0", ecosystem="wren")
        packages = [("wren", "app", "1.0.0"), ("wren", "libz", "1.0.0")]
        for deployment_id in ("d1", "d2", "d3"):
            self.scan(packages, day=0, deployment_id=deployment_id)

        status, answer = self.call("POST", "/plans", "ops", {"day": 8, "slots": 2})
        self.assertEqual(status, 201)
        self.assertEqual({(row["deployment_id"], row["package"], row["version"])
                          for row in answer["plan"]["upgrades"]},
                         {(deployment_id, package, value)
                          for deployment_id in ("d1", "d2", "d3")
                          for package, value in (("app", "2.0.0"), ("libz", "1.5.0"))})

    def test_starting_policy_chooses_a_set_with_the_fewest_upgrades(self):
        for value in ("1.0.0", "1.1.0", "2.0.0"):
            self.release("libz", value)
        self.release("api", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": "1.1.0"}}])
        self.release("api", "2.0.0", [
            {"package": "libz", "range": {"introduced": "1.1.0", "fixed": "2.0.0"}},
            {"package": "worker", "range": {"introduced": "2.0.0", "fixed": None}},
        ])
        self.release("api", "3.0.0", [{"package": "libz", "range": {
            "introduced": "2.0.0", "fixed": None}}])
        self.release("worker", "1.0.0")
        self.release("worker", "2.0.0")
        self.advisory(fixed="1.1.0")
        self.scan([("plain", "libz", "1.0.0"), ("plain", "api", "1.0.0"),
                   ("plain", "worker", "1.0.0")], day=0)

        upgrades = starting_plan(self.state, 0, 3)
        self.assertEqual({(row["package"], row["version"]) for row in upgrades},
                         {("libz", "2.0.0"), ("api", "3.0.0")})

    def test_optimized_target_values_all_advisories_on_the_package(self):
        for value in ("1.0.0", "1.5.0", "2.0.0", "3.0.0"):
            self.release("libz", value)
        self.release("app", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": None}}])
        self.advisory(fixed="1.5.0")
        self.assertEqual(self.call("POST", "/advisories", "feed", {
            "advisory_id": "A2", "ecosystem": "plain", "package": "libz",
            "ranges": [{"introduced": "1.5.0", "fixed": "3.0.0"}],
            "severity": 85, "likelihood": 120, "day": 0,
        })[0], 201)
        self.scan([("plain", "libz", "1.0.0"), ("plain", "app", "1.0.0")], day=0)

        self.assertEqual(starting_plan(self.state, 0, 1), [{
            "deployment_id": "d1", "ecosystem": "plain", "package": "libz",
            "version": "1.5.0",
        }])
        self.assertEqual(make_plan(self.state, 0, 1), [{
            "deployment_id": "d1", "ecosystem": "plain", "package": "libz",
            "version": "3.0.0",
        }])
    def test_compatible_set_uses_dependency_target_that_closes_both_exposures(self):
        for value in ("1.0.0", "2.0.0", "2.1.0"):
            self.release("lib", value)
        self.release("app", "1.0.0", [{"package": "lib", "range": {
            "introduced": "1.0.0", "fixed": "2.0.0"}}])
        self.release("app", "1.1.0", [{"package": "lib", "range": {
            "introduced": "2.0.0", "fixed": "3.0.0"}}])
        for advisory_id, package, fixed, severity in (
                ("ADV-APP", "app", "1.1.0", 90), ("ADV-LIB", "lib", "2.1.0", 80)):
            self.assertEqual(self.call("POST", "/advisories", "feed", {
                "advisory_id": advisory_id, "ecosystem": "plain", "package": package,
                "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
                "severity": severity, "likelihood": 120, "day": 0,
            })[0], 201)
        self.scan([("plain", "app", "1.0.0"), ("plain", "lib", "1.0.0")], day=1)

        starting = starting_plan(self.state, 1, 2)
        self.assertEqual({(row["package"], row["version"]) for row in starting},
                         {("app", "1.1.0"), ("lib", "2.0.0")})
        optimized = make_plan(self.state, 1, 2)
        self.assertEqual({(row["package"], row["version"]) for row in optimized},
                         {("app", "1.1.0"), ("lib", "2.1.0")})
    def test_optimized_coordinates_preferred_targets_before_oldest_fit_fallback(self):
        self.assertEqual(self.call("POST", "/_test/reset", body={
            **self.reset,
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 4,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t1", "criticality": 2,
                 "windows": list(range(7))},
            ],
        })[0], 204)
        for package, dependency in (("lib", None), ("base", None),
                                    ("app", "lib"), ("tool", "base")):
            values = ("1.0.0", "2.0.0") if dependency is None else ("1.0.0", "1.1.0", "1.2.0")
            for value in values:
                requires = None
                if dependency is not None:
                    introduced = "2.0.0" if value == "1.2.0" else "1.0.0"
                    fixed = "3.0.0" if value == "1.2.0" else "2.0.0"
                    requires = [{"package": dependency, "range": {
                        "introduced": introduced, "fixed": fixed}}]
                self.release(package, value, requires)
        for advisory_id, package, fixed, severity in (
                ("APP1", "app", "1.1.0", 80), ("APP2", "app", "1.2.0", 40),
                ("TOOL1", "tool", "1.1.0", 70), ("TOOL2", "tool", "1.2.0", 30),
                ("LIB1", "lib", "2.0.0", 20), ("BASE1", "base", "2.0.0", 10)):
            self.assertEqual(self.call("POST", "/advisories", "feed", {
                "advisory_id": advisory_id, "ecosystem": "plain", "package": package,
                "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
                "severity": severity, "likelihood": 120, "day": 0,
            })[0], 201)
        for deployment_id, packages in (("d1", ("app", "lib")), ("d2", ("tool", "base"))):
            self.scan([("plain", package, "1.0.0") for package in packages],
                      deployment_id=deployment_id)

        starting = starting_plan(self.state, 1, 4)
        self.assertEqual({(row["package"], row["version"]) for row in starting},
                         {("app", "1.1.0"), ("tool", "1.1.0")})
        optimized = make_plan(self.state, 1, 4)
        self.assertEqual({(row["package"], row["version"]) for row in optimized},
                         {("app", "1.2.0"), ("lib", "2.0.0"),
                          ("tool", "1.2.0"), ("base", "2.0.0")})


if __name__ == "__main__":
    unittest.main()
