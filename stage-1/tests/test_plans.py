import copy
import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from planner import starting_plan
from state import State
from storage import Store


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops")}
        self.reset = {
            "teams": [], "deployments": [],
            "feed_token": self.tokens["feed"],
            "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        }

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

    def install(self, deployments):
        body = copy.deepcopy(self.reset)
        body["teams"] = [{"team_id": "t1", "token": uuid.uuid4().hex}]
        body["deployments"] = [
            {"deployment_id": deployment_id, "team_id": "t1", "criticality": 3,
             "windows": windows}
            for deployment_id, windows in deployments
        ]
        self.assertEqual(self.call("POST", "/_test/reset", body=body)[0], 204)

    def release(self, name, version, day=0):
        status, _ = self.call("POST", "/releases", "feed",
                              {"package": name, "version": version, "day": day})
        self.assertEqual(status, 201)

    def advisory(self, advisory_id, name, fixed, severity=75, day=0):
        status, _ = self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": name,
            "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
            "severity": severity, "likelihood": 120, "day": day,
        })
        self.assertEqual(status, 201)

    def scan(self, deployment_id, packages, day=0):
        rows = [{"package": name, "version": version} for name, version in packages]
        status, _ = self.call("POST", f"/deployments/{deployment_id}/scans", "scanner",
                              {"day": day, "packages": rows})
        self.assertEqual(status, 200)

    def plan(self, day, slots):
        status, answer = self.call("POST", "/plans", "ops", {"day": day, "slots": slots})
        self.assertEqual(status, 201)
        return answer["plan"]

    def exposures(self):
        status, answer = self.call("GET", "/exposures", "ops")
        self.assertEqual(status, 200)
        return answer["exposures"]

    def deployment(self, deployment_id):
        status, answer = self.call("GET", f"/deployments/{deployment_id}", "ops")
        self.assertEqual(status, 200)
        return answer["deployment"]

    def test_eligibility_slot_fullness_and_one_upgrade_per_package(self):
        self.install([("d1", [0]), ("d2", [1]), ("d3", [0])])
        for name, versions in (("libz", ("1.0.0", "1.1.0", "1.2.0")),
                               ("liba", ("1.0.0", "1.1.0")),
                               ("libx", ("1.0.0", "1.1.0"))):
            for version in versions:
                self.release(name, version)
        self.advisory("A0", "libz", "1.1.0")
        self.advisory("A1", "libz", "1.2.0")
        self.advisory("A2", "liba", "1.1.0")
        self.advisory("A3", "libx", "1.1.0")
        self.scan("d1", (("libz", "1.0.0"), ("liba", "1.0.0")))
        self.scan("d2", (("libz", "1.0.0"),))
        self.scan("d3", (("libz", "1.1.0"),))

        plan = self.plan(7, 2)
        self.assertEqual(plan["upgrades"], [
            {"deployment_id": "d1", "package": "libz", "version": "1.2.0"},
            {"deployment_id": "d1", "package": "liba", "version": "1.1.0"},
        ])
        pairs = [(row["deployment_id"], row["package"]) for row in plan["upgrades"]]
        self.assertEqual(len(pairs), len(set(pairs)))
        self.assertNotIn("d2", {row["deployment_id"] for row in plan["upgrades"]})
        self.assertNotIn("libx", {row["package"] for row in plan["upgrades"]})

        plan = self.plan(8, 10)
        self.assertEqual(plan["upgrades"], [
            {"deployment_id": "d2", "package": "libz", "version": "1.2.0"},
        ])

    def test_same_day_window_upgrade_uses_lowest_equal_cost_target(self):
        self.install([("d1", [0]), ("d2", [1]), ("d3", [0, 2])])
        for version in ("0.9.0", "1.0.0", "1.5.0", "2.0.0", "2.5.0", "3.0.0"):
            self.release("liba", version)
        for version in ("1.0.0", "1.1.0"):
            self.release("libd", version)
        self.advisory("A1", "liba", "2.0.0", severity=50)
        self.advisory("A2", "libd", "2.0.0", severity=50)
        self.scan("d1", (("liba", "1.0.0"),), day=1)
        self.scan("d2", (("liba", "1.0.0"), ("libd", "1.0.0")), day=1)
        self.scan("d3", (("libd", "1.0.0"),), day=1)

        plan = self.plan(7, 10)
        self.assertEqual(plan["upgrades"], [
            {"deployment_id": "d1", "package": "liba", "version": "2.0.0"},
        ])

    def test_idle_slots_do_not_upgrade_packages_without_open_exposures(self):
        self.install([("d1", list(range(7)))])
        for version in ("1.0.0", "1.1.0", "2.0.0"):
            self.release("liba", version)
        for version in ("1.0.0", "1.1.0"):
            self.release("libb", version)
        status, _ = self.call("POST", "/advisories", "feed", {
            "advisory_id": "A1", "package": "liba",
            "ranges": [{"introduced": "2.0.0", "fixed": None}],
            "severity": 75, "likelihood": 120, "day": 0,
        })
        self.assertEqual(status, 201)
        self.scan("d1", (("liba", "1.0.0"), ("libb", "1.0.0")))
        self.assertEqual(self.exposures(), [])

        self.assertEqual(self.plan(0, 2)["upgrades"], [])

    def test_spare_slots_ignore_harmless_packages_after_closing_exposures(self):
        self.install([("d1", list(range(7))), ("d2", list(range(7)))])
        for name in ("libz", "harmless"):
            self.release(name, "1.0.0")
            self.release(name, "2.0.0")
        self.advisory("A1", "libz", "2.0.0")
        self.scan("d1", (("libz", "1.0.0"),))
        self.scan("d2", (("harmless", "1.0.0"),))

        self.assertEqual(self.plan(0, 3)["upgrades"], [
            {"deployment_id": "d1", "package": "libz", "version": "2.0.0"},
        ])

    def test_spare_slots_do_not_use_nonclosing_targets(self):
        self.install([("d1", list(range(7)))])
        for name in ("liba", "libz"):
            self.release(name, "1.0.0")
        self.release("liba", "1.1.0")
        self.advisory("A1", "liba", "2.0.0")
        self.advisory("A2", "libz", "1.1.0")
        self.scan("d1", (("liba", "1.0.0"), ("libz", "1.0.0")))
        self.assertEqual(self.plan(0, 5)["upgrades"], [])

        self.release("liba", "2.0.0", day=1)
        self.assertEqual(self.plan(1, 5)["upgrades"], [
            {"deployment_id": "d1", "package": "liba", "version": "2.0.0"},
        ])

    def test_newer_versions_still_inside_ranges_do_not_consume_slots(self):
        self.install([("d1", [0]), ("d2", [0])])
        for name, versions in (("libz", ("1.0.0", "2.0.0")),
                               ("inside", ("1.0.0", "1.5.0"))):
            for release_version in versions:
                self.release(name, release_version)
        self.advisory("A1", "libz", "2.0.0")
        self.advisory("A2", "inside", "2.0.0")
        self.scan("d1", (("libz", "1.0.0"), ("inside", "1.0.0")))
        self.scan("d2", (("inside", "1.0.0"),))

        self.assertEqual(self.plan(7, 10)["upgrades"], [
            {"deployment_id": "d1", "package": "libz", "version": "2.0.0"},
        ])

    def test_plan_changes_nothing_until_scan_and_closes_only_outside_ranges(self):
        self.install([("d1", [0])])
        for version in ("1.0.0", "1.2.0", "2.0.0"):
            self.release("libz", version)
        self.advisory("A1", "libz", "1.2.0")
        self.advisory("A2", "libz", "2.0.0")
        self.scan("d1", (("libz", "1.0.0"),))
        before_deployment = self.deployment("d1")
        before_exposures = self.exposures()
        self.assertEqual([row["advisory_id"] for row in before_exposures], ["A1", "A2"])

        baseline = starting_plan(self.state, 7, 1)
        self.assertEqual(baseline, [
            {"deployment_id": "d1", "package": "libz", "version": "1.2.0"},
        ])
        plan = self.plan(7, 1)
        self.assertEqual(plan["upgrades"], [
            {"deployment_id": "d1", "package": "libz", "version": "2.0.0"},
        ])
        self.assertEqual(self.deployment("d1"), before_deployment)
        self.assertEqual(self.exposures(), before_exposures)

        self.scan("d1", (("libz", "2.0.0"),), day=8)
        self.assertEqual(self.exposures(), [])

    def test_upgrade_avoids_opening_another_known_exposure(self):
        self.install([("d1", list(range(7)))])
        status, _ = self.call("POST", "/deployments/d1/changes", "ops",
                              {"day": 0, "criticality": 5})
        self.assertEqual(status, 200)
        for release_version in ("1.0.0", "2.0.0", "3.0.0"):
            self.release("libz", release_version)
        for advisory_id, introduced, fixed, severity in (
                ("A1", "1.0.0", "2.0.0", 100),
                ("A2", "2.0.0", "3.0.0", 95)):
            status, _ = self.call("POST", "/advisories", "feed", {
                "advisory_id": advisory_id, "package": "libz",
                "ranges": [{"introduced": introduced, "fixed": fixed}],
                "severity": severity, "likelihood": 120, "day": 0,
            })
            self.assertEqual(status, 201)
        self.scan("d1", (("libz", "1.0.0"),))

        self.assertEqual(starting_plan(self.state, 0, 1), [
            {"deployment_id": "d1", "package": "libz", "version": "2.0.0"},
        ])
        self.assertEqual(self.plan(0, 1)["upgrades"], [
            {"deployment_id": "d1", "package": "libz", "version": "3.0.0"},
        ])
        self.scan("d1", (("libz", "3.0.0"),))
        self.assertEqual(self.exposures(), [])
        self.assertEqual(self.plan(1, 1)["upgrades"], [])
        self.assertEqual(self.plan(2, 1)["upgrades"], [])

    def test_zero_severity_exposure_still_fills_an_available_slot(self):
        self.install([("d1", list(range(7)))])
        self.release("libz", "1.0.0")
        self.release("libz", "2.0.0")
        self.advisory("A0", "libz", "2.0.0", severity=0)
        self.scan("d1", (("libz", "1.0.0"),))
        self.assertEqual(self.plan(0, 1)["upgrades"], [
            {"deployment_id": "d1", "package": "libz", "version": "2.0.0"},
        ])


if __name__ == "__main__":
    unittest.main()
