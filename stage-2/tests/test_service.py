import io
import tempfile
import unittest
import uuid
from types import SimpleNamespace

from api import API
from app import BODY_LIMIT, TRANSFER_BODY_LIMIT, Handler, read_body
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
        headers = {"Idempotency-Key": uuid.uuid4().hex}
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
                         [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}])
        status, body = self.call("POST", "/plans", self.ops, {"day": 0, "slots": 1})
        self.assertEqual((status, body["error"]["code"]), (409, "already_planned"))
        status, answer = self.call("POST", "/deployments/d1/changes", self.ops,
                                   {"day": 1, "criticality": 5, "windows": [1]})
        self.assertEqual(status, 200)
        self.assertEqual(answer["deployment"]["criticality"], 5)
        self.assertEqual(answer["deployment"]["windows"], [1])

    def test_summary_permissions_counts_and_risk(self):
        empty = {"day": 0, "open_exposures": 0, "overdue": 0,
                 "exploited_open": 0, "risk": 0}
        self.assertEqual(self.call("GET", "/summary", self.ops), (200, empty))
        for token in (self.feed, self.scanner, self.team):
            status, body = self.call("GET", "/summary", token)
            self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))
        self.assertEqual(self.call("POST", "/releases", self.feed,
                                   {"package": "libz", "version": "1.0.0", "day": 0})[0], 201)
        self.assertEqual(self.call("POST", "/advisories", self.feed, {
            "advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": 0,
        })[0], 201)
        self.assertEqual(self.call("POST", "/deployments/d1/scans", self.scanner,
                                   {"day": 4, "packages": [{"package": "libz",
                                                            "version": "1.0.0"}]})[0], 200)
        self.assertEqual(self.call("GET", "/summary", self.ops)[1],
                         {**empty, "day": 4, "open_exposures": 1, "risk": 225})
        self.assertEqual(self.call("POST", "/advisories/A1/exploited", self.feed,
                                   {"day": 5})[0], 200)
        self.assertEqual(self.call("POST", "/deployments/d1/changes", self.ops,
                                   {"day": 35, "criticality": 5})[0], 200)
        self.assertEqual(self.call("GET", "/summary", self.ops)[1], {
            "day": 35, "open_exposures": 1, "overdue": 1,
            "exploited_open": 1, "risk": 18750,
        })

    def test_reset_replaces_state_and_keeps_listed_tokens_active(self):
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
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        status, body = self.call("POST", "/releases", self.feed,
                                 {"package": "libz", "version": "1.0.0", "day": 0})
        self.assertEqual((status, body["error"]["code"]), (401, "unauthenticated"))

    def test_reset_reactivates_tokens_from_an_earlier_reset(self):
        replacement = {
            "teams": [], "deployments": [],
            "feed_token": uuid.uuid4().hex,
            "scanner_token": uuid.uuid4().hex,
            "ops_token": uuid.uuid4().hex,
        }
        self.assertEqual(self.call("POST", "/_test/reset", body=replacement)[0], 204)
        self.assertEqual(self.call("POST", "/_test/reset", body=self.reset)[0], 204)
        status, _ = self.call("POST", "/releases", self.feed,
                              {"package": "libz", "version": "1.0.0", "day": 0})
        self.assertEqual(status, 201)
        status, _ = self.call("POST", "/deployments/d1/scans", self.scanner,
                              {"day": 0, "packages": []})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", "/deployments/d1", self.ops)[0], 200)
        status, body = self.call("POST", "/tokens", self.team, {})
        self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))

    def test_stale_time_wins_over_repeat_plan_state(self):
        for value, slots in ((7, 12), (8, 0), (9, 1000)):
            status, _ = self.call("POST", "/plans", self.ops, {"day": value, "slots": slots})
            self.assertEqual(status, 201)
        status, body = self.call("POST", "/plans", self.ops, {"day": 7, "slots": 3})
        self.assertEqual((status, body["error"]["code"]), (409, "stale_time"))

    def test_token_rotation_response_does_not_repeat_token(self):
        new = uuid.uuid4().hex
        status, answer = self.call("POST", "/tokens", self.ops,
                                   {"team_id": "t1", "token": new, "day": 12})
        self.assertEqual(status, 200)
        self.assertEqual(answer, {"token": {"team_id": "t1", "day": 12}})
        self.assertEqual(self.call("GET", "/deployments/d1", self.team)[0], 401)
        self.assertEqual(self.call("GET", "/deployments/d1", new)[0], 200)


class HTTPTests(unittest.TestCase):
    def handler(self, result, length=None):
        handler = object.__new__(Handler)
        handler.path = "/releases"
        handler.command = "POST"
        handler.headers = {} if length is None else {"Content-Length": str(length)}
        handler.rfile = io.BytesIO()
        handler.wfile = io.BytesIO()
        handler.connection = SimpleNamespace(settimeout=lambda _value: None)
        handler.server = SimpleNamespace(api=SimpleNamespace(dispatch=lambda *_args: result))
        handler.sent = {"headers": {}}
        handler.send_response = lambda status: handler.sent.update(status=status)
        handler.send_header = lambda name, value: handler.sent["headers"].update({name: value})
        handler.end_headers = lambda: None
        handler.close_connection = False
        return handler

    def test_declared_and_actual_body_limits(self):
        class Unreadable:
            def read(self, _size):
                raise AssertionError("oversized body was read")

        for path, limit in (("/releases", BODY_LIMIT),
                            ("/_test/reset", TRANSFER_BODY_LIMIT),
                            ("/_test/import", TRANSFER_BODY_LIMIT)):
            with self.subTest(path=path):
                with self.assertRaises(ApiError) as caught:
                    read_body({"Content-Length": str(limit + 1)}, Unreadable(), path)
                self.assertEqual(caught.exception.code, "validation_failed")
        large = b" " * (BODY_LIMIT + 1)
        headers = {"Content-Length": str(len(large))}
        self.assertEqual(read_body(headers, io.BytesIO(large), "/_test/import"), large)

        class Overread:
            def read(self, _size):
                return large

        with self.assertRaises(ApiError) as caught:
            read_body({"Content-Length": "1"}, Overread(), "/releases")
        self.assertEqual(caught.exception.code, "validation_failed")
        with self.assertRaises(ApiError) as caught:
            read_body({"Content-Length": "2"}, io.BytesIO(b"{"), "/releases")
        self.assertEqual(caught.exception.code, "validation_failed")

    def test_json_error_and_empty_response_metadata(self):
        cases = ((200, {"status": "ok"}), (204, None))
        for result in cases:
            with self.subTest(status=result[0]):
                handler = self.handler(result)
                handler._handle()
                headers = handler.sent["headers"]
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                expected = "application/json; charset=utf-8" if result[1] is not None else None
                self.assertEqual(headers.get("Content-Type"), expected)
                self.assertEqual(handler.wfile.getvalue(),
                                 b'{"status":"ok"}' if result[1] is not None else b"")
        handler = self.handler((204, None), BODY_LIMIT + 1)
        handler._handle()
        self.assertEqual(handler.sent["status"], 422)
        self.assertEqual(handler.sent["headers"]["Content-Type"],
                         "application/json; charset=utf-8")
        self.assertEqual(handler.sent["headers"]["X-Content-Type-Options"], "nosniff")
        self.assertTrue(handler.close_connection)
        self.assertIn(b'"validation_failed"', handler.wfile.getvalue())


if __name__ == "__main__":
    unittest.main()
