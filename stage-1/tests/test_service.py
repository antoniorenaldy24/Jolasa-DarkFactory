import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.feed = uuid.uuid4().hex
        self.scanner = uuid.uuid4().hex
        self.ops = uuid.uuid4().hex
        self.team = uuid.uuid4().hex
        self.reset = {
            "teams": [{"team_id": "t1", "token": self.team}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1",
                              "criticality": 3, "windows": [0]}],
            "feed_token": self.feed, "scanner_token": self.scanner, "ops_token": self.ops,
        }
        self.call("POST", "/_test/reset", body=self.reset)

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, token=None, body=None):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        raw = b"" if body is None else __import__("json").dumps(body).encode()
        try:
            return self.api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def test_health_and_authentication(self):
        self.assertEqual(self.call("GET", "/health"), (200, {"status": "ok"}))
        status, body = self.call("POST", "/releases", body={})
        self.assertEqual((status, body["error"]["code"]), (401, "unauthenticated"))
        status, body = self.call("POST", "/releases", self.team, {})
        self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))

    def test_reset_validation_is_atomic(self):
        bad = dict(self.reset)
        bad["deployments"] = [{**self.reset["deployments"][0], "criticality": 6}]
        status, body = self.call("POST", "/_test/reset", body=bad)
        self.assertEqual((status, body["error"]["code"]), (422, "validation_failed"))
        status, _ = self.call("POST", "/releases", self.feed,
                              {"package": "libz", "version": "1.0.0", "day": 0})
        self.assertEqual(status, 201)

    def test_day_and_version_rules(self):
        status, _ = self.call("POST", "/releases", self.feed,
                              {"package": "libz", "version": "1.10.0", "day": 4})
        self.assertEqual(status, 201)
        status, body = self.call("POST", "/releases", self.feed,
                                 {"package": "libz", "version": "1.9.0", "day": 3})
        self.assertEqual((status, body["error"]["code"]), (409, "stale_time"))
        status, body = self.call("POST", "/releases", self.feed,
                                 {"package": "libz", "version": "01.0.0", "day": 5})
        self.assertEqual((status, body["error"]["code"]), (422, "validation_failed"))
        status, _ = self.call("POST", "/releases", self.feed,
                              {"package": "libz", "version": "1.9.0", "day": 4})
        self.assertEqual(status, 201)
        status, body = self.call("POST", "/releases", self.feed,
                                 {"package": "libz", "version": "1.9.0", "day": 99})
        self.assertEqual((status, body["error"]["code"]), (409, "already_released"))
        status, _ = self.call("POST", "/releases", self.feed,
                              {"package": "libz", "version": "1.8.0", "day": 5})
        self.assertEqual(status, 201)

    def test_advisory_and_exploited(self):
        body = {"advisory_id": "A1", "package": "unreleased",
                "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                "severity": 75, "likelihood": 120, "day": 3}
        status, answer = self.call("POST", "/advisories", self.feed, body)
        self.assertEqual(status, 201)
        self.assertEqual(answer["advisory"]["published_day"], 3)
        self.assertIsNone(answer["advisory"]["exploited_day"])
        status, answer = self.call("POST", "/advisories/A1/exploited", self.feed, {"day": 9})
        self.assertEqual((status, answer["advisory"]["exploited_day"]), (200, 9))
        status, body = self.call("POST", "/advisories/A1/exploited", self.feed, {"day": 10})
        self.assertEqual((status, body["error"]["code"]), (409, "already_exploited"))
        status, answer = self.call("GET", "/advisories/A1", self.ops)
        self.assertEqual(status, 200)
        self.assertEqual(answer["advisory"]["advisory_id"], "A1")

    def test_scan_replaces_and_validates_releases(self):
        for version in ("1.0.0", "1.2.0"):
            self.assertEqual(self.call("POST", "/releases", self.feed,
                                       {"package": "libz", "version": version, "day": 0})[0], 201)
        status, body = self.call("POST", "/deployments/d1/scans", self.scanner,
                                 {"day": 0, "packages": [{"package": "libz", "version": "9.9.9"}]})
        self.assertEqual((status, body["error"]["code"]), (409, "unknown_release"))
        status, body = self.call("POST", "/deployments/d1/scans", self.scanner,
                                 {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"},
                                                          {"package": "libz", "version": "1.2.0"}]})
        self.assertEqual((status, body["error"]["code"]), (422, "validation_failed"))
        status, answer = self.call("POST", "/deployments/d1/scans", self.scanner,
                                   {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]})
        self.assertEqual(status, 200)
        self.assertEqual(answer["deployment"]["last_scan_day"], 0)
        status, answer = self.call("POST", "/deployments/d1/scans", self.scanner,
                                   {"day": 1, "packages": []})
        self.assertEqual(answer["deployment"]["packages"], [])

    def test_change_and_plan(self):
        for version in ("1.0.0", "1.2.0"):
            self.call("POST", "/releases", self.feed,
                      {"package": "libz", "version": version, "day": 0})
        self.call("POST", "/advisories", self.feed,
                  {"advisory_id": "A1", "package": "libz",
                   "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                   "severity": 75, "likelihood": 120, "day": 0})
        self.call("POST", "/deployments/d1/scans", self.scanner,
                  {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]})
        status, answer = self.call("POST", "/plans", self.ops, {"day": 0, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(answer["plan"]["upgrades"],
                         [{"deployment_id": "d1", "package": "libz", "version": "1.2.0"}])
        status, body = self.call("POST", "/plans", self.ops, {"day": 0, "slots": 1})
        self.assertEqual((status, body["error"]["code"]), (409, "already_planned"))
        status, answer = self.call("POST", "/deployments/d1/changes", self.ops,
                                   {"day": 1, "criticality": 5, "windows": [1]})
        self.assertEqual(status, 200)
        self.assertEqual(answer["deployment"]["criticality"], 5)
        self.assertEqual(answer["deployment"]["windows"], [1])

    def test_reset_retires_previously_held_tokens(self):
        self.call("POST", "/releases", self.feed,
                  {"package": "libz", "version": "1.0.0", "day": 0})
        self.call("POST", "/advisories", self.feed,
                  {"advisory_id": "KEEP1", "package": "libz",
                   "ranges": [{"introduced": "1.0.0", "fixed": None}],
                   "severity": 75, "likelihood": 120, "day": 0})
        replacement = {
            "teams": [{"team_id": "t9", "token": uuid.uuid4().hex}],
            "deployments": [],
            "feed_token": uuid.uuid4().hex,
            "scanner_token": uuid.uuid4().hex,
            "ops_token": self.ops,
        }
        self.assertEqual(self.call("POST", "/_test/reset", body=replacement)[0], 204)
        status, body = self.call("GET", "/advisories/KEEP1", self.ops)
        self.assertEqual((status, body["error"]["code"]), (401, "unauthenticated"))

    def test_repeat_plan_wins_over_stale_time(self):
        for value, slots in ((7, 12), (8, 0), (9, 1000)):
            status, _ = self.call("POST", "/plans", self.ops, {"day": value, "slots": slots})
            self.assertEqual(status, 201)
        status, body = self.call("POST", "/plans", self.ops, {"day": 7, "slots": 3})
        self.assertEqual((status, body["error"]["code"]), (409, "already_planned"))

    def test_token_rotation_response_does_not_repeat_token(self):
        new = uuid.uuid4().hex
        status, answer = self.call("POST", "/tokens", self.ops,
                                   {"team_id": "t1", "token": new, "day": 12})
        self.assertEqual(status, 200)
        self.assertEqual(answer, {"token": {"team_id": "t1", "day": 12}})
        self.assertEqual(self.call("GET", "/deployments/d1", self.team)[0], 401)
        self.assertEqual(self.call("GET", "/deployments/d1", new)[0], 200)


if __name__ == "__main__":
    unittest.main()
