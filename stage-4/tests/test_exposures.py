import copy
import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class ExposureTests(unittest.TestCase):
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
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [0, 3]},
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

    def release(self, version="1.0.0", name="libz", day=0):
        return self.call("POST", "/releases", "feed",
                         {"package": name, "version": version, "day": day})

    def advisory(self, advisory_id="A1", severity=75, day=0):
        return self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": severity, "likelihood": 120, "day": day,
        })

    def scan(self, deployment_id="d1", version="1.0.0", day=0, packages=None):
        if packages is None:
            packages = [] if version is None else [{"package": "libz", "version": version}]
        return self.call("POST", f"/deployments/{deployment_id}/scans", "scanner",
                         {"day": day, "packages": packages})

    def exposures(self, role="ops", query=""):
        return self.call("GET", f"/exposures{query}", role)

    def test_deployment_read_authorization_order_and_scan_day(self):
        status, answer = self.call("GET", "/deployments/d1", "team1")
        self.assertEqual((status, answer), (200, {"deployment": {
            "deployment_id": "d1", "team_id": "t1", "criticality": 3,
            "windows": [0], "packages": [], "last_scan_day": None,
        }}))
        for deployment_id in ("d1", "missing"):
            status, answer = self.call("GET", f"/deployments/{deployment_id}", "team2")
            self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))
        self.assertEqual(self.call("GET", "/deployments/d1", "feed")[0], 403)
        self.release("1.0.0")
        self.release("1.0.0", name="liba")
        packages = [{"package": "libz", "version": "1.0.0"},
                    {"package": "liba", "version": "1.0.0"}]
        self.assertEqual(self.scan(day=4, packages=packages)[0], 200)
        answer = self.call("GET", "/deployments/d1", "ops")[1]["deployment"]
        self.assertEqual([row["package"] for row in answer["packages"]], ["liba", "libz"])
        self.assertEqual(answer["last_scan_day"], 4)

    def test_only_scanner_may_report_scans(self):
        body = {"day": 2, "packages": []}
        for role in ("feed", "ops", "team1", "team2"):
            with self.subTest(role=role):
                status, answer = self.call("POST", "/deployments/d1/scans", role, body)
                self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"))
        self.assertEqual(self.state.high_day, 0)
        self.assertIsNone(self.call("GET", "/deployments/d1", "ops")[1]
                          ["deployment"]["last_scan_day"])
        self.assertEqual(self.call("POST", "/deployments/d1/scans", "scanner", body)[0], 200)

    def test_exposure_lifecycle_fields_and_immutable_fix_by(self):
        for value in ("1.0.0", "1.1.0", "1.2.0"):
            self.assertEqual(self.release(value)[0], 201)
        self.assertEqual(self.scan(day=4)[0], 200)
        self.assertEqual(self.exposures()[1], {"exposures": [], "has_more": False})
        self.assertEqual(self.advisory(severity=70, day=5)[0], 201)
        row = self.exposures()[1]["exposures"][0]
        self.assertEqual(row, {"deployment_id": "d1", "advisory_id": "A1",
                               "ecosystem": "plain", "package": "libz", "version": "1.0.0",
                               "via": ["libz"], "opened_day": 5, "fix_by": 35,
                               "exploited": False, "overdue": False,
                               "accepted_until": None})
        self.assertEqual(self.scan(version="1.1.0", day=6)[0], 200)
        self.assertEqual(self.call("POST", "/plans", "ops", {"day": 7, "slots": 1})[0], 201)
        self.assertEqual(self.call("POST", "/deployments/d1/changes", "ops",
                                   {"day": 8, "criticality": 5})[0], 200)
        self.assertEqual(self.call("POST", "/advisories/A1/exploited", "feed", {"day": 9})[0],
                         200)
        row = self.exposures()[1]["exposures"][0]
        self.assertEqual((row["version"], row["opened_day"], row["fix_by"], row["exploited"]),
                         ("1.1.0", 5, 35, True))
        self.assertEqual(self.scan(version="1.1.0", day=35)[0], 200)
        self.assertFalse(self.exposures()[1]["exposures"][0]["overdue"])
        self.assertEqual(self.scan(version="1.1.0", day=36)[0], 200)
        self.assertTrue(self.exposures()[1]["exposures"][0]["overdue"])
        self.assertEqual(self.scan(version="1.2.0", day=37)[0], 200)
        self.assertEqual(self.exposures()[1]["exposures"], [])
        self.assertEqual(self.scan(version="1.1.0", day=38)[0], 200)
        row = self.exposures()[1]["exposures"][0]
        self.assertEqual((row["opened_day"], row["fix_by"], row["overdue"]), (38, 68, False))

    def test_fix_by_severity_boundaries(self):
        self.release()
        self.scan(day=2)
        expected = {90: 7, 100: 7, 70: 30, 89: 30,
                    40: 90, 69: 90, 0: 180, 39: 180}
        for index, severity in enumerate(expected):
            self.assertEqual(self.advisory(f"A{index}", severity=severity, day=3)[0], 201)
        rows = self.exposures()[1]["exposures"]
        self.assertEqual(len(rows), len(expected))
        for row, severity in zip(rows, expected):
            self.assertEqual((row["opened_day"], row["fix_by"]), (3, 3 + expected[severity]))

    def test_exposure_visibility_order_and_cursor_pagination(self):
        self.release()
        self.scan("d1")
        self.scan("d2")
        for advisory_id in ("A3", "A1", "A2"):
            self.assertEqual(self.advisory(advisory_id)[0], 201)
        expected = [(deployment, advisory) for deployment in ("d1", "d2")
                    for advisory in ("A1", "A2", "A3")]
        status, answer = self.exposures(query="?limit=2")
        self.assertEqual(status, 200)
        self.assertEqual([(r["deployment_id"], r["advisory_id"]) for r in answer["exposures"]],
                         expected[:2])
        self.assertTrue(answer["has_more"])
        answer = self.exposures(query="?limit=2&after=d1/A2")[1]
        self.assertEqual([(r["deployment_id"], r["advisory_id"]) for r in answer["exposures"]],
                         expected[2:4])
        self.assertTrue(answer["has_more"])
        answer = self.exposures(query="?after=d2/A3")[1]
        self.assertEqual(answer, {"exposures": [], "has_more": False})
        answer = self.exposures(query="?deployment_id=d1&limit=3")[1]
        self.assertEqual(len(answer["exposures"]), 3)
        self.assertFalse(answer["has_more"])
        answer = self.exposures("team1", "?limit=500")[1]
        self.assertEqual({row["deployment_id"] for row in answer["exposures"]}, {"d1"})
        for role, deployment_id in (("team1", "d2"), ("team2", "d1"), ("ops", "missing")):
            status, answer = self.exposures(role, f"?deployment_id={deployment_id}")
            self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))

    def test_ecosystem_filter_composes_with_visibility_and_pagination(self):
        for ecosystem in ("plain", "wren"):
            status, _ = self.call("POST", "/releases", "feed", {
                "ecosystem": ecosystem, "package": "libz", "version": "1.0.0", "day": 0})
            self.assertEqual(status, 201)
        packages = [{"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
                    {"package": "libz", "version": "1.0.0"}]
        for deployment_id in ("d1", "d2"):
            self.assertEqual(self.scan(deployment_id, packages=packages)[0], 200)
        for advisory_id, ecosystem in (("A-p2", "plain"), ("A-w1", "wren"),
                                       ("A-p1", "plain")):
            status, _ = self.call("POST", "/advisories", "feed", {
                "advisory_id": advisory_id, "ecosystem": ecosystem, "package": "libz",
                "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                "severity": 75, "likelihood": 120, "day": 0})
            self.assertEqual(status, 201)

        status, answer = self.exposures(query="?ecosystem=plain&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual([(row["deployment_id"], row["advisory_id"])
                          for row in answer["exposures"]], [("d1", "A-p1")])
        self.assertTrue(answer["has_more"])
        answer = self.exposures(query="?ecosystem=plain&limit=2&after=d1/A-p1")[1]
        self.assertEqual([(row["deployment_id"], row["advisory_id"])
                          for row in answer["exposures"]], [("d1", "A-p2"), ("d2", "A-p1")])
        self.assertTrue(answer["has_more"])
        answer = self.exposures(
            query="?deployment_id=d1&ecosystem=plain&limit=1&after=d1/A-p1")[1]
        self.assertEqual([(row["deployment_id"], row["advisory_id"], row["ecosystem"])
                          for row in answer["exposures"]], [("d1", "A-p2", "plain")])
        self.assertFalse(answer["has_more"])
        answer = self.exposures("team1", "?ecosystem=plain&limit=1")[1]
        self.assertEqual([(row["deployment_id"], row["advisory_id"])
                          for row in answer["exposures"]], [("d1", "A-p1")])
        self.assertTrue(answer["has_more"])
        answer = self.exposures("team2", "?deployment_id=d2&ecosystem=wren")[1]
        self.assertEqual([(row["deployment_id"], row["advisory_id"], row["ecosystem"])
                          for row in answer["exposures"]], [("d2", "A-w1", "wren")])
        self.assertFalse(answer["has_more"])
        status, answer = self.exposures("team1", "?deployment_id=d2&ecosystem=plain")
        self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))
        for value in ("other", "", "PLAIN"):
            status, answer = self.exposures(query=f"?ecosystem={value}")
            self.assertEqual((status, answer), (422, {"error": {
                "code": "validation_failed", "message": "invalid ecosystem"}}))

    def test_exposure_query_validation(self):
        for query in ("?limit=0", "?limit=501", "?limit=-1", "?limit=abc",
                      "?limit=1.5", "?limit=", "?limit=1&limit=2"):
            with self.subTest(query=query):
                status, answer = self.exposures(query=query)
                self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        for cursor in ("", "d1", "d1/", "/A1", "d1/A1/extra", "bad id/A1"):
            with self.subTest(cursor=cursor):
                status, answer = self.exposures(query=f"?after={cursor}")
                self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))

    def test_reset_boundaries_and_clean_state(self):
        invalid = []
        for criticality in (0, 6, True):
            body = copy.deepcopy(self.reset)
            body["deployments"][0]["criticality"] = criticality
            invalid.append(body)
        for windows in ([], [0, 0], [7], [-1], [True]):
            body = copy.deepcopy(self.reset)
            body["deployments"][0]["windows"] = windows
            invalid.append(body)
        body = copy.deepcopy(self.reset)
        body["deployments"][0]["team_id"] = "absent"
        invalid.append(body)
        body = copy.deepcopy(self.reset)
        body["teams"][1]["token"] = self.tokens["feed"]
        invalid.append(body)
        body = copy.deepcopy(self.reset)
        body["teams"][1]["team_id"] = "t1"
        invalid.append(body)
        for body in invalid:
            with self.subTest(body=body):
                status, answer = self.call("POST", "/_test/reset", body=body)
                self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(self.release()[0], 201)
        self.assertEqual(self.advisory()[0], 201)
        self.assertEqual(self.scan()[0], 200)
        self.assertEqual(self.call("POST", "/plans", "ops", {"day": 0, "slots": 0})[0], 201)
        self.assertEqual(self.call("POST", "/_test/reset", body=self.reset)[0], 204)
        self.assertEqual(self.state.high_day, 0)
        self.assertEqual((self.state.releases, self.state.advisories, self.state.exposures,
                          self.state.plans), ({}, {}, {}, {}))
        deployment = self.call("GET", "/deployments/d1", "ops")[1]["deployment"]
        self.assertEqual((deployment["packages"], deployment["last_scan_day"]), ([], None))


if __name__ == "__main__":
    unittest.main()
