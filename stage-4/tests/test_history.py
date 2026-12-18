import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class HistoricalReadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = f"{self.temp.name}/service.db"
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in
                       ("feed", "scanner", "ops", "team1", "team2")}
        self.reset = {
            "teams": [{"team_id": "t1", "token": self.tokens["team1"]},
                      {"team_id": "t2", "token": self.tokens["team2"]}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [0]},
            ],
            "feed_token": self.tokens["feed"],
            "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        }
        self.call("POST", "/_test/reset", body=self.reset)

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None, api=None):
        headers = {"Idempotency-Key": uuid.uuid4().hex}
        if role is not None:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return (api or self.api).dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, version="1.0.0", name="libz", day=0, requires=None):
        body = {"package": name, "version": version, "day": day}
        if requires is not None:
            body["requires"] = requires
        return self.call("POST", "/releases", "feed", body)

    def advisory(self, day=0, severity=80):
        return self.call("POST", "/advisories", "feed", {
            "advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": severity, "likelihood": 120, "day": day,
        })

    def scan(self, version="1.0.0", day=0, deployment="d1", packages=None):
        if packages is None:
            packages = [{"package": "libz", "version": version}]
        return self.call("POST", f"/deployments/{deployment}/scans", "scanner",
                         {"day": day, "packages": packages})

    def deployment(self, day, role="ops"):
        return self.call("GET", f"/deployments/d1?as_of={day}", role)

    def exposures(self, day, role="ops", extra="", api=None):
        return self.call("GET", f"/exposures?as_of={day}{extra}", role, api=api)

    def summary(self, day):
        return self.call("GET", f"/summary?as_of={day}", "ops")

    def test_deployment_settings_packages_and_scan_days(self):
        self.release()
        self.release("1.2.0")
        self.scan(day=2)
        self.call("POST", "/deployments/d1/changes", "ops",
                  {"day": 3, "criticality": 5, "windows": [2]})
        self.scan("1.2.0", day=5)

        status, answer = self.deployment(1)
        self.assertEqual(status, 200)
        self.assertEqual(answer["deployment"], {
            "deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0],
            "packages": [], "last_scan_day": None,
        })
        self.assertEqual(self.deployment(2)[1]["deployment"], {
            "deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0],
            "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}],
            "last_scan_day": 2,
        })
        changed = self.deployment(4, "team1")[1]["deployment"]
        self.assertEqual((changed["criticality"], changed["windows"], changed["last_scan_day"]),
                         (5, [2], 2))
        current = self.deployment(5)[1]["deployment"]
        self.assertEqual((current["packages"][0]["version"], current["last_scan_day"]),
                         ("1.2.0", 5))
        self.assertEqual(self.deployment(2, "team2")[0], 404)
        self.assertEqual(self.call("GET", "/deployments/d1?as_of=bad", "team2")[0], 404)
        self.assertEqual(self.call("GET", "/deployments/missing?as_of=bad", "ops")[0], 404)
        for value in ("bad", "-1", "1.5", "", "6"):
            self.assertEqual(self.call("GET", f"/deployments/d1?as_of={value}", "ops")[0], 422)
        self.assertEqual(self.call("GET", "/deployments/d1?as_of=0&as_of=1", "ops")[0], 422)

    def test_exposure_lifecycle_flags_and_historical_risk(self):
        self.release()
        self.release("1.2.0")
        self.scan(day=1)
        self.advisory(day=2)
        self.call("POST", "/deployments/d1/changes", "ops", {"day": 3, "criticality": 5})
        self.call("POST", "/advisories/A1/exploited", "feed", {"day": 4})
        self.scan("1.2.0", day=6)
        self.scan(day=8)
        for day in (33, 39):
            self.call("POST", "/plans", "ops", {"day": day, "slots": 0})

        self.assertEqual(self.summary(1)[1], {
            "day": 1, "open_exposures": 0, "overdue": 0, "exploited_open": 0, "risk": 0,
        })
        row = self.exposures(2)[1]["exposures"][0]
        self.assertEqual(row, {"deployment_id": "d1", "advisory_id": "A1",
                               "ecosystem": "plain", "package": "libz", "version": "1.0.0",
                               "via": ["libz"], "opened_day": 2, "fix_by": 32,
                               "exploited": False, "overdue": False, "accepted_until": None})
        self.assertEqual(self.summary(2)[1]["risk"], 240)
        self.assertEqual(self.summary(3)[1]["risk"], 400)
        self.assertTrue(self.exposures(4)[1]["exposures"][0]["exploited"])
        self.assertEqual(self.summary(4)[1], {
            "day": 4, "open_exposures": 1, "overdue": 0, "exploited_open": 1, "risk": 4000,
        })
        self.assertEqual(self.exposures(6)[1], {"exposures": [], "has_more": False})
        reopened = self.exposures(8)[1]["exposures"][0]
        self.assertEqual((reopened["opened_day"], reopened["fix_by"], reopened["exploited"]),
                         (8, 38, True))
        overdue = self.exposures(39)[1]["exposures"][0]
        self.assertTrue(overdue["overdue"])
        self.assertEqual(self.summary(39)[1], {
            "day": 39, "open_exposures": 1, "overdue": 1, "exploited_open": 1, "risk": 20000,
        })

    def test_historical_via_filters_pagination_and_visibility(self):
        requirement = {"package": "libz",
                       "range": {"introduced": "1.0.0", "fixed": "1.2.0"}}
        self.release()
        self.release(name="api", requires=[requirement])
        packages = [{"package": "api", "version": "1.0.0"},
                    {"package": "libz", "version": "1.0.0"}]
        self.scan(day=1, packages=packages)
        self.scan(day=1, deployment="d2")
        self.advisory(day=2)
        self.scan(day=4)

        first = self.exposures(3, extra="&limit=1")[1]
        self.assertEqual([(row["deployment_id"], row["via"]) for row in first["exposures"]],
                         [("d1", ["api"])])
        self.assertTrue(first["has_more"])
        second = self.exposures(3, extra="&limit=1&after=d1/A1&ecosystem=plain")[1]
        self.assertEqual([(row["deployment_id"], row["via"]) for row in second["exposures"]],
                         [("d2", ["libz"])])
        self.assertFalse(second["has_more"])
        self.assertEqual(len(self.exposures(3, "team1")[1]["exposures"]), 1)
        self.assertEqual(self.exposures(3, "team1", "&deployment_id=d2")[0], 404)
        self.assertEqual(self.exposures(4)[1]["exposures"][0]["via"], ["libz"])

    def test_validation_order_restart_and_transfer_preserve_history(self):
        for query in ("?as_of=bad", "?as_of=-1", "?as_of=1", "?as_of=0&as_of=0"):
            self.assertEqual(self.call("GET", f"/exposures{query}", "ops")[0], 422)
            self.assertEqual(self.call("GET", f"/summary{query}", "ops")[0], 422)
        status, answer = self.call("GET", "/exposures?limit=0&after=bad&as_of=bad", "ops")
        self.assertEqual((status, answer["error"]["message"]),
                         (422, "limit must be an integer from 1 to 500"))
        status, answer = self.call("GET", "/exposures?after=bad&as_of=bad", "ops")
        self.assertEqual((status, answer["error"]["message"]),
                         (422, "after must contain a deployment id and advisory id"))
        self.assertEqual(self.call("GET", "/summary?as_of=bad", "team1")[0], 403)

        self.release()
        self.release("1.1.0")
        self.advisory()
        self.scan(day=1)
        self.scan("1.1.0", day=1)
        self.assertEqual(self.exposures(1)[1]["exposures"][0]["version"], "1.1.0")
        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.assertEqual(self.exposures(1)[1]["exposures"][0]["version"], "1.1.0")

        document = self.call("GET", "/_test/export")[1]
        target = State(Store(f"{self.temp.name}/target.db"))
        try:
            target_api = API(target)
            self.call("POST", "/_test/import", body=document, api=target_api)
            self.assertEqual(self.exposures(1, api=target_api)[1]["exposures"][0]["version"],
                             "1.1.0")
        finally:
            target.close()
