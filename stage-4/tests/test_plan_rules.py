import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from planner import _allocate, starting_plan
from state import State
from storage import Store
from validation import version


class PlanRuleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
                {"deployment_id": "d3", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
            ],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })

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

    def release(self, value):
        status, _ = self.call("POST", "/releases", "feed", {
            "ecosystem": "heron", "package": "libz", "version": value, "day": 0})
        self.assertEqual(status, 201)

    def advisory(self, advisory_id, ranges, severity):
        status, _ = self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "ecosystem": "heron", "package": "libz",
            "ranges": [{"introduced": start, "fixed": end} for start, end in ranges],
            "severity": severity, "likelihood": 120, "day": 0,
        })
        self.assertEqual(status, 201)

    def scan(self, deployment_id, value="1.0"):
        status, _ = self.call("POST", f"/deployments/{deployment_id}/scans", "scanner", {
            "day": 0, "packages": [{"ecosystem": "heron", "package": "libz",
                                    "version": value}]})
        self.assertEqual(status, 200)

    def plan(self, day, slots):
        status, answer = self.call("POST", "/plans", "ops", {"day": day, "slots": slots})
        self.assertEqual(status, 201)
        return answer["plan"]["upgrades"]

    def test_fullness_uses_an_existing_shared_slot_for_an_alternative_target(self):
        for value in ("1.0", "1.5", "2.0", "3.0", "4.0"):
            self.release(value)
        self.advisory("A0", [("2.0", "4.0"), ("4.0", None)], 35)
        self.advisory("A1", [("1.5", "2.0"), ("2.0", "4.0")], 25)
        self.advisory("A2", [("1.0", "1.5"), ("1.0", "1.5")], 4)
        self.advisory("A3", [("4.0", None)], 71)
        self.advisory("A4", [("2.0", None), ("1.5", "2.0")], 92)
        self.scan("d1", "1.0")
        self.scan("d2", "1.5")

        upgrades = self.plan(0, 1)
        self.assertEqual([(row["deployment_id"], row["version"]) for row in upgrades],
                         [("d2", "4.0"), ("d1", "4.0")])
        slots = {("heron", row["package"], version(row["version"], "heron"))
                 for row in upgrades}
        self.assertEqual(len(slots), 1)

    def test_shared_slot_uses_greatest_aggregate_gain(self):
        def option(deployment_id, value, target):
            upgrade = {"deployment_id": deployment_id, "ecosystem": "heron",
                       "package": "libz", "version": target}
            return value, 0, version(target, "heron"), upgrade

        candidates = {}
        for deployment_id, first, second in (("d1", 100, 80), ("d2", 10, 60),
                                             ("d3", 10, 60)):
            identity = (deployment_id, "heron", "libz")
            one, two = option(deployment_id, first, "2.0"), option(deployment_id, second, "3.0")
            candidates[identity] = {
                ("shared", "heron", "libz", version("2.0", "heron")): one,
                ("shared", "heron", "libz", version("3.0", "heron")): two,
            }

        upgrades = _allocate(candidates, 1)
        self.assertEqual([(row["deployment_id"], row["version"]) for row in upgrades],
                         [("d1", "3.0"), ("d2", "3.0"), ("d3", "3.0")])

    def test_starting_policy_skips_unavailable_slot_and_keeps_released_text(self):
        for value in ("1.0", "1.5", "0!2.0.0", "3.0"):
            self.release(value)
        self.advisory("A1", [("1.0", "1.5")], 100)
        self.advisory("A2", [("1.5", "3.0")], 90)
        self.scan("d1", "1.0")
        self.scan("d2", "1.5")
        self.scan("d3", "1.0")
        status, _ = self.call("POST", "/deployments/d3/changes", "ops",
                              {"day": 0, "criticality": 1})
        self.assertEqual(status, 200)
        status, _ = self.call("POST", "/yanks", "feed", {
            "ecosystem": "heron", "package": "libz", "version": "1.5", "day": 1})
        self.assertEqual(status, 200)

        upgrades = starting_plan(self.state, 1, 1)
        self.assertEqual(upgrades, [
            {"deployment_id": "d1", "ecosystem": "heron", "package": "libz",
             "version": "0!2.0.0"},
            {"deployment_id": "d3", "ecosystem": "heron", "package": "libz",
             "version": "0!2.0.0"},
        ])

    def test_freezes_are_inclusive_overlapping_and_separate(self):
        for value in ("1.0", "2.0"):
            self.release(value)
        self.advisory("A1", [("1.0", "2.0")], 75)
        self.scan("d1")
        self.scan("d2")
        for start, end in ((2, 4), (4, 5), (7, 7)):
            status, _ = self.call("POST", "/freezes", "ops", {
                "deployment_id": "d1", "from": start, "until": end, "day": 0})
            self.assertEqual(status, 201)

        expected = {1: True, 2: False, 3: False, 4: False,
                    5: False, 6: True, 7: False, 8: True}
        for day, present in expected.items():
            upgrades = self.plan(day, 2)
            self.assertEqual(any(row["deployment_id"] == "d1" for row in upgrades), present)
            self.assertTrue(any(row["deployment_id"] == "d2" for row in upgrades))

    def test_yanked_target_is_not_planned_but_can_be_scanned(self):
        for value in ("1.0", "2.0", "3.0"):
            self.release(value)
        self.advisory("A1", [("1.0", "2.0")], 75)
        self.scan("d1")
        status, _ = self.call("POST", "/yanks", "feed", {
            "ecosystem": "heron", "package": "libz", "version": "0!2.0.0", "day": 1})
        self.assertEqual(status, 200)
        upgrades = self.plan(1, 1)
        self.assertEqual([row["version"] for row in upgrades], ["3.0"])
        status, _ = self.call("POST", "/deployments/d1/scans", "scanner", {
            "day": 2, "packages": [{"ecosystem": "heron", "package": "libz",
                                    "version": "2.0"}]})
        self.assertEqual(status, 200)

    def test_shared_slot_budget_and_second_team_single_day_freeze(self):
        self.tokens["team2"] = uuid.uuid4().hex
        self.assertEqual(self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]},
                      {"team_id": "t2", "token": self.tokens["team2"]}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
                {"deployment_id": "d3", "team_id": "t2", "criticality": 3,
                 "windows": list(range(7))},
            ],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })[0], 204)
        for value in ("1.0", "2.0", "2.1"):
            self.release(value)
        self.advisory("A1", [("1.0", "2.0")], 75)
        for deployment_id in ("d1", "d2", "d3"):
            self.scan(deployment_id)
        upgrades = self.plan(0, 2)
        self.assertEqual(len(upgrades), 3)
        shared = {(row["ecosystem"], row["package"], version(row["version"], "heron"))
                  for row in upgrades}
        self.assertLessEqual(len(shared), 2)
        status, answer = self.call("POST", "/freezes", "team2", {
            "deployment_id": "d3", "from": 11, "until": 11, "day": 11})
        self.assertEqual((status, answer), (201, {"freeze": {
            "deployment_id": "d3", "from": 11, "until": 11, "day": 11}}))


if __name__ == "__main__":
    unittest.main()
