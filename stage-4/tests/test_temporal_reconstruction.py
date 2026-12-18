import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class TemporalReconstructionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = f"{self.temp.name}/service.db"
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops")}
        team = uuid.uuid4().hex
        self.tokens["team"] = team
        self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": team}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1",
                             "criticality": 3, "windows": [0]}],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None, key=None):
        headers = {"Idempotency-Key": key or uuid.uuid4().hex}
        if role is not None:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return self.api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, version="1.0.0", day=0):
        return self.call("POST", "/releases", "feed",
                         {"package": "libz", "version": version, "day": day})

    def advisory(self, day=0, severity=40, fixed="1.2.0"):
        return self.call("POST", "/advisories", "feed", {
            "advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
            "severity": severity, "likelihood": 120, "day": day,
        })

    def scan(self, version, day, key=None):
        return self.call("POST", "/deployments/d1/scans", "scanner",
                         {"day": day, "packages": [{"package": "libz", "version": version}]}, key)

    def amend(self, day, severity=None, introduced="1.0.0", fixed="1.2.0"):
        body = {"day": day, "ranges": [{"introduced": introduced, "fixed": fixed}]}
        if severity is not None:
            body["severity"] = severity
        return self.call("POST", "/advisories/A1/amendments", "feed", body)

    def deployment(self, day=None):
        query = "" if day is None else f"?as_of={day}"
        return self.call("GET", f"/deployments/d1{query}", "ops")[1]["deployment"]

    def exposure(self, day=None):
        query = "" if day is None else f"?as_of={day}"
        rows = self.call("GET", f"/exposures{query}", "ops")[1]["exposures"]
        return rows[0] if rows else None

    def restart(self):
        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)

    def test_late_scans_bound_intervals_and_recurrences(self):
        self.release()
        self.release("1.2.0")
        self.advisory(severity=70)
        self.scan("1.0.0", 20)
        late = self.scan("1.0.0", 10, "late")
        self.assertEqual(late[1]["deployment"]["last_scan_day"], 20)
        self.assertEqual((self.exposure()["opened_day"], self.exposure()["fix_by"]), (10, 40))
        self.assertEqual(self.exposure(9), None)
        self.assertEqual(self.exposure(10)["opened_day"], 10)

        self.scan("1.2.0", 15)
        self.assertEqual((self.exposure()["opened_day"], self.exposure()["fix_by"]), (20, 50))
        self.assertIsNone(self.exposure(15))
        self.assertEqual(self.deployment(14)["packages"][0]["version"], "1.0.0")
        self.assertEqual(self.deployment(15)["packages"][0]["version"], "1.2.0")

        self.scan("1.0.0", 18)
        current = self.exposure()
        self.assertEqual((current["opened_day"], current["fix_by"]), (18, 48))
        self.assertEqual(self.exposure(17), None)
        self.assertEqual(self.exposure(18)["opened_day"], 18)
        self.assertEqual(self.deployment()["last_scan_day"], 20)
        self.restart()
        self.assertEqual(self.exposure(), current)
        self.assertEqual(self.call("POST", "/deployments/d1/scans", "scanner",
                                   {"day": 10, "packages": [{"package": "libz",
                                                             "version": "1.0.0"}]}, "late"), late)

    def test_late_scan_before_publication_and_read_day_severity(self):
        self.release()
        self.advisory(day=10, severity=40, fixed="3.0.0")
        self.amend(12, severity=90, fixed="3.0.0")
        self.release("2.0.0", day=20)
        self.scan("1.0.0", 20)
        self.assertEqual(self.scan("2.0.0", 6)[0], 200)

        self.assertEqual(self.deployment(6)["packages"][0]["version"], "2.0.0")
        self.assertIsNone(self.exposure(6))
        opened = self.exposure(10)
        self.assertEqual((opened["version"], opened["opened_day"], opened["fix_by"]),
                         ("2.0.0", 10, 100))
        self.assertEqual(self.exposure(12)["fix_by"], 17)
        current = self.exposure()
        self.assertEqual((current["version"], current["opened_day"], current["fix_by"]),
                         ("1.0.0", 10, 17))
        self.restart()
        self.assertEqual(self.exposure(10), opened)
        self.assertEqual(self.exposure(), current)

    def test_same_day_order_closes_reopens_and_withdraws(self):
        self.release()
        self.release("1.2.0")
        self.advisory(severity=40)
        self.scan("1.0.0", 4)
        self.scan("1.2.0", 4)
        self.assertIsNone(self.exposure(4))
        self.scan("1.0.0", 4)
        self.assertEqual(self.exposure(4)["version"], "1.0.0")

        self.amend(5, severity=85, introduced="1.1.0")
        self.assertIsNone(self.exposure(5))
        self.amend(5, severity=95)
        reopened = self.exposure(5)
        self.assertEqual((reopened["opened_day"], reopened["fix_by"]), (5, 12))
        self.call("POST", "/advisories/A1/withdrawal", "feed", {"day": 6})
        self.assertIsNone(self.exposure(6))
        self.assertEqual(self.exposure(5), reopened)
        self.restart()
        self.assertEqual(self.exposure(4)["version"], "1.0.0")
        self.assertEqual(self.exposure(5), reopened)
        self.assertIsNone(self.exposure())


if __name__ == "__main__":
    unittest.main()
