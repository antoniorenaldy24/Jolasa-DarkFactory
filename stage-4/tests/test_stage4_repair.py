import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class Stage4RepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = f"{self.temp.name}/service.db"
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1",
                             "criticality": 3, "windows": list(range(7))}],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None):
        headers = {"Idempotency-Key": uuid.uuid4().hex}
        if role:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return self.api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, version="1.0.0", package="libz"):
        return self.call("POST", "/releases", "feed",
                         {"package": package, "version": version, "day": 0})

    def advisory(self, advisory_id="A1", day=0, severity=90, fixed="2.0.0", package="libz"):
        return self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": package,
            "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
            "severity": severity, "likelihood": 120, "day": day,
        })

    def amend(self, advisory_id, day, severity):
        return self.call("POST", f"/advisories/{advisory_id}/amendments", "feed",
                         {"day": day, "severity": severity})

    def scan(self, version, day):
        packages = [] if version is None else [{"package": "libz", "version": version}]
        return self.call("POST", "/deployments/d1/scans", "scanner",
                         {"day": day, "packages": packages})

    def rows(self, query=""):
        return self.call("GET", f"/exposures{query}", "ops")

    def test_late_same_day_scans_preserve_end_of_day_interval(self):
        for version in ("1.0.0", "2.0.0", "3.0.0"):
            self.assertEqual(self.release(version)[0], 201)
        self.assertEqual(self.advisory("A-plain", fixed="2.5.0")[0], 201)
        for version, day in ((None, 19), ("3.0.0", 10), ("2.0.0", 15),
                             ("2.0.0", 5), ("2.0.0", 10), ("3.0.0", 15)):
            self.assertEqual(self.scan(version, day)[0], 200)
        for read_day in (5, 9, 10, 14):
            row = self.rows(f"?as_of={read_day}")[1]["exposures"][0]
            self.assertEqual(row["opened_day"], 5)

    def test_known_excludes_late_scan_but_uses_as_of_severity(self):
        self.release()
        self.release("2.0.0")
        self.advisory("A90", severity=90)
        self.advisory("A89", severity=89)
        self.scan("1.0.0", 10)
        self.amend("A90", 12, 69)
        self.amend("A89", 14, 69)
        self.scan("2.0.0", 11)
        answer = self.rows("?as_of=11&known=13")[1]["exposures"]
        row = next(row for row in answer if row["advisory_id"] == "A90")
        self.assertEqual((row["opened_day"], row["fix_by"]), (10, 17))
        self.assertNotIn("A90", {row["advisory_id"] for row in self.rows("?as_of=11")[1]["exposures"]})

    def test_deployment_as_of_uses_integer_query_validation(self):
        answer = self.call("GET", "/deployments/d1?as_of=-1", "ops")
        self.assertEqual((answer[0], answer[1]["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(self.release("1.0.0")[0], 201)
        self.assertEqual(self.call("GET", "/deployments/d1?as_of=20", "ops")[0], 422)
        self.call("POST", "/plans", "ops", {"day": 20, "slots": 0})
        self.assertEqual(self.call("GET", "/deployments/d1?as_of=20", "ops")[0], 200)

    def test_late_scan_is_bounded_by_the_next_later_scan(self):
        self.release()
        self.release("2.0.0")
        self.advisory("A3", day=15)
        for version in ("1.0.0", "2.0.0", "1.0.0"):
            self.assertEqual(self.scan(version, 15)[0], 200)
        self.call("POST", "/advisories/A3/withdrawal", "feed", {"day": 17})
        self.scan("2.0.0", 10)
        for day in (15, 16):
            keys = {(row["deployment_id"], row["advisory_id"])
                    for row in self.rows(f"?as_of={day}")[1]["exposures"]}
            self.assertIn(("d1", "A3"), keys)
        self.assertEqual(self.rows()[1]["exposures"], [])

    def test_acceptance_is_visible_and_removes_risk_and_plan_pressure(self):
        self.release()
        self.release("2.0.0")
        self.advisory()
        self.scan("1.0.0", 5)
        accepted = self.call("POST", "/acceptances", "team", {
            "deployment_id": "d1", "advisory_id": "A1", "until": 9, "day": 5,
        })
        self.assertEqual(accepted[0], 201)
        row = self.rows("?as_of=5")[1]["exposures"][0]
        self.assertEqual((row["accepted_until"], row["overdue"]), (9, False))
        self.assertEqual(self.call("GET", "/summary?as_of=5", "ops")[1]["risk"], 0)
        plan = self.call("POST", "/plans", "ops", {"day": 5, "slots": 1})
        self.assertEqual(plan[1]["plan"]["upgrades"], [])
        self.assertEqual(self.rows("?as_of=4")[1]["exposures"], [])
        for query in ("?known=5", "?as_of=bad&known=5", "?as_of=5&known=4",
                      "?as_of=5&known=6"):
            self.assertEqual(self.rows(query)[0], 422)

    def test_known_view_survives_restart(self):
        self.release()
        self.release("2.0.0")
        self.advisory("A90")
        self.scan("1.0.0", 10)
        self.amend("A90", 12, 69)
        self.scan("2.0.0", 11)
        before = self.rows("?as_of=10&known=10")
        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.assertEqual(self.rows("?as_of=10&known=10"), before)
        self.assertEqual(self.rows("?as_of=10&known=12"), before)


if __name__ == "__main__":
    unittest.main()
