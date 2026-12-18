import copy
import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from planner import exposure_weight
from state import State
from storage import Store


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in
                       ("feed", "scanner", "ops", "team1", "team2")}
        self.reset = {
            "teams": [{"team_id": "t1", "token": self.tokens["team1"]},
                      {"team_id": "t2", "token": self.tokens["team2"]}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 2,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 4,
                 "windows": list(range(7))},
            ],
            "feed_token": self.tokens["feed"],
            "scanner_token": self.tokens["scanner"],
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

    def release(self, version, day=0):
        status, _ = self.call("POST", "/releases", "feed",
                              {"package": "libz", "version": version, "day": day})
        self.assertEqual(status, 201)

    def advisory(self, advisory_id, severity, day=0):
        status, _ = self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": severity, "likelihood": 120, "day": day,
        })
        self.assertEqual(status, 201)

    def scan(self, deployment_id="d1", version="1.0.0", day=0):
        status, _ = self.call("POST", f"/deployments/{deployment_id}/scans", "scanner",
                              {"day": day, "packages": [{"package": "libz",
                                                         "version": version}]})
        self.assertEqual(status, 200)

    def plan(self, day, slots):
        status, answer = self.call("POST", "/plans", "ops", {"day": day, "slots": slots})
        self.assertEqual(status, 201)
        return answer["plan"]

    def summary(self):
        status, answer = self.call("GET", "/summary", "ops")
        self.assertEqual(status, 200)
        return answer

    def test_weight_boundaries_and_summary_at_successive_days(self):
        self.release("1.0.0")
        self.advisory("A1", 80)
        self.advisory("A2", 40)
        self.scan("d1")
        self.scan("d2")
        self.assertEqual(self.summary(), {
            "day": 0, "open_exposures": 4, "overdue": 0, "exploited_open": 0, "risk": 720,
        })

        status, _ = self.call("POST", "/advisories/A1/exploited", "feed", {"day": 5})
        self.assertEqual(status, 200)
        self.assertEqual(self.summary(), {
            "day": 5, "open_exposures": 4, "overdue": 0, "exploited_open": 2, "risk": 5040,
        })
        status, _ = self.call("POST", "/deployments/d1/changes", "ops",
                              {"day": 6, "criticality": 5})
        self.assertEqual(status, 200)
        self.assertEqual(self.summary()["risk"], 7560)
        self.plan(30, 0)
        self.assertEqual(self.summary(), {
            "day": 30, "open_exposures": 4, "overdue": 0, "exploited_open": 2, "risk": 7560,
        })
        self.plan(31, 0)
        self.assertEqual(self.summary(), {
            "day": 31, "open_exposures": 4, "overdue": 2, "exploited_open": 2, "risk": 36360,
        })

        exposure = self.state.exposures[("d1", "A1")]
        expected = {4: 160, 5: 1600, 6: 4000, 30: 4000, 31: 20000}
        for day, weight in expected.items():
            with self.subTest(day=day):
                self.assertEqual(exposure_weight(self.state, exposure, day), weight)
                self.assertIsInstance(exposure_weight(self.state, exposure, day), int)

    def test_summary_counts_only_exposures_strictly_past_fix_by(self):
        replacement = copy.deepcopy(self.reset)
        replacement["deployments"] = [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 2,
             "windows": list(range(7))},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 5,
             "windows": list(range(7))},
            {"deployment_id": "d3", "team_id": "t2", "criticality": 1,
             "windows": list(range(7))},
        ]
        self.assertEqual(self.call("POST", "/_test/reset", body=replacement)[0], 204)
        self.release("1.0.0")
        self.release("2.0.0")
        for advisory_id, severity in (("A1", 100), ("A2", 50)):
            status, _ = self.call("POST", "/advisories", "feed", {
                "advisory_id": advisory_id, "package": "libz",
                "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                "severity": severity, "likelihood": 120, "day": 0,
            })
            self.assertEqual(status, 201)
        self.scan("d1", day=1)
        self.scan("d2", day=1)
        status, _ = self.call("POST", "/advisories/A1/exploited", "feed", {"day": 2})
        self.assertEqual(status, 200)
        for day in (8, 9, 91):
            self.scan("d1", day=day)
        self.assertEqual(self.summary(), {
            "day": 91, "open_exposures": 4, "overdue": 2,
            "exploited_open": 2, "risk": 35350,
        })

    def test_stale_and_duplicate_plans_preserve_state_across_restart(self):
        self.release("1.0.0")
        self.release("1.2.0")
        self.advisory("A1", 100)
        self.scan()
        status, _ = self.call("POST", "/advisories/A1/exploited", "feed", {"day": 2})
        self.assertEqual(status, 200)
        status, answer = self.call("POST", "/plans", "ops", {"day": 0, "slots": 0})
        self.assertEqual((status, answer["error"]["code"]), (409, "stale_time"))
        self.assertNotIn(0, self.state.plans)
        self.state.close()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.assertEqual(self.summary()["day"], 2)
        self.assertEqual(self.plan(2, 0), {"day": 2, "slots": 0, "upgrades": []})
        status, answer = self.call("POST", "/plans", "ops", {"day": 2, "slots": 0})
        self.assertEqual((status, answer["error"]["code"]), (409, "already_planned"))

    def test_multi_day_loss_uses_exposures_after_each_carried_out_plan(self):
        replacement = copy.deepcopy(self.reset)
        replacement["deployments"] = replacement["deployments"][:1]
        self.assertEqual(self.call("POST", "/_test/reset", body=replacement)[0], 204)
        self.release("1.0.0")
        self.release("1.2.0")
        self.advisory("A1", 80)
        self.scan()

        self.plan(0, 0)
        loss = self.summary()["risk"]
        self.assertEqual(loss, 160)
        plan = self.plan(1, 1)
        self.assertEqual(plan["upgrades"], [
            {"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"},
        ])
        self.scan(version="1.2.0", day=1)
        loss += self.summary()["risk"]
        self.assertEqual(loss, 160)
        self.assertEqual(self.summary(), {
            "day": 1, "open_exposures": 0, "overdue": 0, "exploited_open": 0, "risk": 0,
        })


if __name__ == "__main__":
    unittest.main()
