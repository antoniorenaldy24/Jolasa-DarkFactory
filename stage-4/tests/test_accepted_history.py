import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class AcceptedExposureHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = f"{self.temp.name}/service.db"
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in
                       ("feed", "scanner", "ops", "team1", "team2")}
        self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team1"]},
                      {"team_id": "t2", "token": self.tokens["team2"]}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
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

    def release(self, version="1.0.0"):
        answer = self.call("POST", "/releases", "feed",
                           {"package": "libz", "version": version, "day": 0})
        self.assertEqual(answer[0], 201)

    def advisory(self, advisory_id="A1", severity=75):
        answer = self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": severity, "likelihood": 120, "day": 0,
        })
        self.assertEqual(answer[0], 201)

    def scan(self, version="1.0.0", day=1, deployment="d1"):
        answer = self.call("POST", f"/deployments/{deployment}/scans", "scanner",
                           {"day": day, "packages": [{"package": "libz", "version": version}]})
        self.assertEqual(answer[0], 200)

    def plan(self, day):
        answer = self.call("POST", "/plans", "ops", {"day": day, "slots": 0})
        self.assertEqual(answer[0], 201)

    def accept(self, day, until):
        answer = self.call("POST", "/acceptances", "team1", {
            "deployment_id": "d1", "advisory_id": "A1", "day": day, "until": until,
        })
        self.assertEqual(answer[0], 201)

    def rows(self, query=""):
        answer = self.call("GET", f"/exposures{query}", "ops")
        self.assertEqual(answer[0], 200)
        return answer[1]["exposures"]

    def row(self, day, known=None):
        suffix = f"?as_of={day}" + ("" if known is None else f"&known={known}")
        rows = self.rows(suffix)
        self.assertEqual(len(rows), 1)
        return rows[0]

    def summary(self, day, known=None):
        suffix = f"?as_of={day}" + ("" if known is None else f"&known={known}")
        answer = self.call("GET", f"/summary{suffix}", "ops")
        self.assertEqual(answer[0], 200)
        return answer[1]

    def restart(self):
        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)

    def test_acceptance_boundaries_overlap_and_exact_risk(self):
        self.release()
        self.advisory()
        self.scan(day=1)
        self.plan(5)
        self.accept(5, 9)
        self.accept(5, 12)
        self.plan(31)
        self.accept(31, 32)
        self.plan(32)
        self.plan(33)
        flagged = self.call("POST", "/advisories/A1/exploited", "feed",
                            {"day": 33, "since": 30})
        self.assertEqual(flagged[0], 200)

        for day in (4, 13):
            row = self.row(day)
            self.assertIsNone(row["accepted_until"])
            self.assertFalse(row["overdue"])
        for day in (5, 9, 12):
            self.assertEqual(self.row(day)["accepted_until"], 12)
        self.assertEqual(self.row(31)["accepted_until"], 32)
        self.assertEqual(self.row(33)["accepted_until"], None)

        accepted = self.row(32)
        self.assertTrue(accepted["exploited"])
        self.assertFalse(accepted["overdue"])
        self.assertEqual(self.summary(32), {
            "day": 32, "open_exposures": 1, "overdue": 0, "exploited_open": 1, "risk": 0,
        })
        expired = self.row(33)
        self.assertTrue(expired["overdue"])
        self.assertEqual(self.summary(33), {
            "day": 33, "open_exposures": 1, "overdue": 1, "exploited_open": 1, "risk": 11250,
        })
        self.assertEqual(self.summary(30)["risk"], 2250)
        current = self.rows()
        self.restart()
        self.assertEqual(self.rows(), current)
        self.assertEqual(self.summary(32)["risk"], 0)
        self.assertEqual(self.row(12)["accepted_until"], 12)

    def test_known_cutoff_reconstructs_exposures_and_summary(self):
        self.release()
        self.release("2.0.0")
        self.advisory(severity=90)
        self.scan(day=10)
        amended = self.call("POST", "/advisories/A1/amendments", "feed",
                            {"day": 12, "severity": 40})
        self.assertEqual(amended[0], 200)
        self.accept(12, 15)
        flagged = self.call("POST", "/advisories/A1/exploited", "feed",
                            {"day": 14, "since": 11})
        self.assertEqual(flagged[0], 200)
        self.scan("2.0.0", day=11)
        withdrawn = self.call("POST", "/advisories/A1/withdrawal", "feed", {"day": 16})
        self.assertEqual(withdrawn[0], 200)

        self.assertEqual(self.rows("?as_of=11"), [])
        early = self.row(11, known=12)
        self.assertEqual((early["opened_day"], early["fix_by"], early["accepted_until"]),
                         (10, 17, None))
        self.assertEqual(self.summary(11, known=12), {
            "day": 11, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 270,
        })
        accepted = self.row(12, known=12)
        self.assertEqual((accepted["fix_by"], accepted["accepted_until"]), (100, 15))
        self.assertFalse(accepted["exploited"])
        self.assertEqual(self.summary(12, known=12), {
            "day": 12, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 0,
        })
        self.assertEqual(self.rows("?as_of=12"), [])
        self.assertEqual(self.rows("?as_of=11&known=14"), [])
        self.assertEqual(self.rows("?as_of=14&known=14"), [])
        self.assertEqual(self.row(10, known=15)["fix_by"], 17)
        before = self.rows("?as_of=13&known=13")
        self.restart()
        self.assertEqual(self.rows("?as_of=13&known=13"), before)
        self.assertEqual(self.summary(12, known=12)["risk"], 0)

    def test_known_validation_order_filters_pagination_and_access(self):
        self.release()
        self.advisory("A1")
        self.advisory("A2")
        self.scan(day=1)
        self.scan(day=1, deployment="d2")

        first = self.call("GET", "/exposures?as_of=1&known=1&limit=1", "ops")
        self.assertEqual(first[0], 200)
        self.assertEqual(len(first[1]["exposures"]), 1)
        self.assertTrue(first[1]["has_more"])
        second = self.call("GET", "/exposures?as_of=1&known=1&limit=500&after=d1/A1"
                           "&ecosystem=plain&deployment_id=d1", "ops")
        self.assertEqual([row["advisory_id"] for row in second[1]["exposures"]], ["A2"])
        self.assertFalse(second[1]["has_more"])
        own = self.call("GET", "/exposures?as_of=1&known=1", "team1")
        self.assertEqual({row["deployment_id"] for row in own[1]["exposures"]}, {"d1"})
        self.assertEqual(self.call("GET", "/exposures?as_of=1&known=1&deployment_id=d1",
                                   "team2")[0], 404)
        self.assertEqual(self.call("GET", "/summary?as_of=1&known=1", "team1")[0], 403)

        invalid = ("?known=1", "?as_of=1&known=0", "?as_of=1&known=2",
                   "?as_of=1&known=-1", "?as_of=1&known=1.0", "?as_of=1&known=",
                   "?as_of=1&known=1&known=1")
        for query in invalid:
            for path in ("/exposures", "/summary"):
                with self.subTest(path=path, query=query):
                    answer = self.call("GET", path + query, "ops")
                    self.assertEqual((answer[0], answer[1]["error"]["code"]),
                                     (422, "validation_failed"))
        ordered = self.call("GET", "/exposures?limit=0&after=bad&as_of=bad&known=bad", "ops")
        self.assertTrue(ordered[1]["error"]["message"].startswith("limit "))
        ordered = self.call("GET", "/exposures?after=bad&as_of=bad&known=bad", "ops")
        self.assertTrue(ordered[1]["error"]["message"].startswith("after "))
        for path in ("/exposures", "/summary"):
            ordered = self.call("GET", path + "?as_of=bad&known=bad", "ops")
            self.assertTrue(ordered[1]["error"]["message"].startswith("as_of "))


if __name__ == "__main__":
    unittest.main()
