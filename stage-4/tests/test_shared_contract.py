import copy
import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class SharedContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = f"{self.temp.name}/service.db"
        self.state = State(Store(self.path))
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

    def call(self, method, path, token=None, body=None, key=None, omit_key=False, raw=None):
        headers = {}
        if not omit_key:
            headers["Idempotency-Key"] = key or uuid.uuid4().hex
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if raw is None:
            raw = b"" if body is None else json.dumps(body).encode()
        try:
            return self.api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, version="1.0.0", day=0, name="libz", key=None):
        return self.call("POST", "/releases", self.feed,
                         {"package": name, "version": version, "day": day}, key=key)

    def advisory(self, advisory_id="A1", ranges=None, day=0, name="libz"):
        if ranges is None:
            ranges = [{"introduced": "1.0.0", "fixed": "1.2.0"}]
        return self.call("POST", "/advisories", self.feed,
                         {"advisory_id": advisory_id, "package": name, "ranges": ranges,
                          "severity": 75, "likelihood": 120, "day": day})

    def scan(self, version="1.0.0", day=0):
        packages = [] if version is None else [{"package": "libz", "version": version}]
        return self.call("POST", "/deployments/d1/scans", self.scanner,
                         {"day": day, "packages": packages})

    def test_name_version_and_range_boundaries(self):
        invalid_names = ["", "Libz", "-libz", "a_b", "a" * 65, "é"]
        for name in invalid_names:
            status, body = self.release(name=name)
            self.assertEqual((status, body["error"]["code"]), (422, "validation_failed"))
        for value in ["1.0", "01.0.0", "1.0.0 ", "1.0.0.0", "1000000000.0.0"]:
            status, body = self.release(version=value)
            self.assertEqual((status, body["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(self.release("999999999.999999999.999999999", name="a" * 64)[0], 201)
        for bounds in [("1.2.0", "1.0.0"), ("1.0.0", "1.0.0")]:
            status, body = self.advisory(ranges=[{"introduced": bounds[0], "fixed": bounds[1]}])
            self.assertEqual((status, body["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(self.advisory(ranges=[{"introduced": None, "fixed": None}])[0], 201)

    def test_latest_scan_and_exposure_invariant(self):
        for value in ("1.0.0", "1.1.0", "1.2.0"):
            self.assertEqual(self.release(value)[0], 201)
        self.assertEqual(self.advisory()[0], 201)
        self.assertEqual(self.scan("1.0.0")[0], 200)
        status, answer = self.call("GET", "/exposures", self.ops)
        self.assertEqual(status, 200)
        self.assertEqual(answer["has_more"], False)
        self.assertEqual(answer["exposures"], [{
            "deployment_id": "d1", "advisory_id": "A1", "ecosystem": "plain",
            "package": "libz", "version": "1.0.0", "via": ["libz"],
            "opened_day": 0, "fix_by": 30,
            "exploited": False, "overdue": False, "accepted_until": None,
        }])
        key = ("d1", "A1")
        opened = self.state.exposures[key]
        self.assertEqual((opened["version"], opened["opened_day"]), ("1.0.0", 0))
        self.assertEqual(self.scan("1.1.0", 1)[0], 200)
        self.assertEqual(self.state.exposures[key]["version"], "1.1.0")
        self.assertEqual(self.state.exposures[key]["opened_day"], 0)
        self.assertEqual(self.scan("1.2.0", 2)[0], 200)
        self.assertNotIn(key, self.state.exposures)
        self.assertEqual(self.call("GET", "/exposures", self.ops)[1],
                         {"exposures": [], "has_more": False})
        self.assertEqual(self.scan("1.0.0", 3)[0], 200)
        self.assertEqual(self.state.exposures[key]["opened_day"], 3)
        reopened = self.call("GET", "/exposures", self.team)[1]["exposures"]
        self.assertEqual([(row["opened_day"], row["fix_by"]) for row in reopened], [(3, 33)])
        status, answer = self.call("POST", "/plans", self.ops, {"day": 7, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(self.call("GET", "/deployments/d1", self.ops)[1]["deployment"]["packages"],
                         [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}])
        self.assertEqual(self.scan(None, 8)[0], 200)
        self.assertEqual(self.state.exposures, {})

    def test_exposure_range_boundaries_and_open_ranges(self):
        cases = [
            ({"introduced": "1.0.0", "fixed": "1.2.0"}, [False, True, True, False]),
            ({"introduced": None, "fixed": "1.2.0"}, [True, True, True, False]),
            ({"introduced": "1.0.0", "fixed": None}, [False, True, True, True]),
        ]
        versions = ["0.9.0", "1.0.0", "1.1.0", "1.2.0"]
        for bounds, expected in cases:
            with self.subTest(bounds=bounds):
                self.assertEqual(self.call("POST", "/_test/reset", body=self.reset)[0], 204)
                for value in versions:
                    self.assertEqual(self.release(value)[0], 201)
                self.assertEqual(self.advisory(ranges=[bounds])[0], 201)
                for day, (value, exposed) in enumerate(zip(versions, expected)):
                    self.assertEqual(self.scan(value, day)[0], 200)
                    status, answer = self.call("GET", "/exposures", self.ops)
                    self.assertEqual(status, 200)
                    self.assertEqual(bool(answer["exposures"]), exposed)

    def test_validation_order_and_exact_error_envelope(self):
        status, body = self.call("POST", "/releases", raw=b"{", omit_key=True)
        self.assertEqual((status, body["error"]["code"]), (401, "unauthenticated"))
        self.assertEqual(set(body), {"error"})
        self.assertEqual(set(body["error"]), {"code", "message"})
        status, body = self.call("POST", "/deployments/missing/scans", self.team, raw=b"{")
        self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))
        status, body = self.call("POST", "/deployments/missing/scans", self.scanner, raw=b"{")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        self.assertEqual(self.release(day=5)[0], 201)
        status, body = self.release(day=4)
        self.assertEqual((status, body["error"]["code"]), (409, "stale_time"))
        status, body = self.release(day=5)
        self.assertEqual((status, body["error"]["code"]), (409, "already_released"))
        status, body = self.call("POST", "/releases", self.feed,
                                 {"package": "other", "version": "1.0.0", "day": 5},
                                 omit_key=True)
        self.assertEqual((status, body["error"]["code"]), (422, "validation_failed"))

    def test_replay_precedes_stale_time_and_retains_caller(self):
        key = uuid.uuid4().hex
        body = {"package": "libz", "version": "1.0.0", "day": 2}
        first = self.call("POST", "/releases", self.feed, body, key=key)
        self.assertEqual(first[0], 201)
        self.assertEqual(self.release("2.0.0", day=3)[0], 201)
        self.assertEqual(self.call("POST", "/releases", self.feed, body, key=key), first)
        changed = {**body, "version": "3.0.0", "day": 0}
        status, answer = self.call("POST", "/releases", self.feed, changed, key=key)
        self.assertEqual((status, answer["error"]["code"]), (409, "idempotency_key_reuse"))
        status, answer = self.call("POST", "/releases", self.feed, raw=b"{", key=key)
        self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        new_feed = uuid.uuid4().hex
        self.assertEqual(self.call("POST", "/tokens", self.ops,
                                   {"role": "feed", "token": new_feed, "day": 4})[0], 200)
        self.assertEqual(self.call("POST", "/releases", self.feed, body, key=key)[0], 401)
        self.assertEqual(self.call("POST", "/releases", new_feed, body, key=key), first)

    def test_token_selection_history_and_rotation(self):
        for selection in [{}, {"role": "ops"}, {"role": "feed", "team_id": "t1"}]:
            body = {"token": uuid.uuid4().hex, "day": 0, **selection}
            status, answer = self.call("POST", "/tokens", self.ops, body)
            self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        status, answer = self.call("POST", "/tokens", self.ops,
                                   {"team_id": "absent", "token": uuid.uuid4().hex, "day": 0})
        self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))
        rotated = uuid.uuid4().hex
        status, answer = self.call("POST", "/tokens", self.ops,
                                   {"team_id": "t1", "token": rotated, "day": 1})
        self.assertEqual((status, answer), (200, {"token": {"team_id": "t1", "day": 1}}))
        self.assertEqual(self.call("GET", "/deployments/d1", self.team)[0], 401)
        self.assertEqual(self.call("GET", "/deployments/d1", rotated)[0], 200)
        status, answer = self.call("POST", "/tokens", self.ops,
                                   {"role": "feed", "token": self.team, "day": 1})
        self.assertEqual((status, answer["error"]["code"]), (409, "token_taken"))

    def test_rotated_team_token_keeps_exposure_ownership_filter(self):
        other = uuid.uuid4().hex
        replacement = {
            "teams": [{"team_id": "t1", "token": self.team},
                      {"team_id": "t2", "token": other}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 3, "windows": [0]},
            ],
            "feed_token": self.feed, "scanner_token": self.scanner, "ops_token": self.ops,
        }
        self.assertEqual(self.call("POST", "/_test/reset", body=replacement)[0], 204)
        self.assertEqual(self.release()[0], 201)
        self.assertEqual(self.advisory()[0], 201)
        for deployment_id in ("d1", "d2"):
            status, _ = self.call("POST", f"/deployments/{deployment_id}/scans", self.scanner,
                                  {"day": 0, "packages": [{"package": "libz",
                                                           "version": "1.0.0"}]})
            self.assertEqual(status, 200)
        rotated = uuid.uuid4().hex
        status, answer = self.call("POST", "/tokens", self.ops,
                                   {"team_id": "t1", "token": rotated, "day": 1})
        self.assertEqual(status, 200)
        self.assertNotIn(rotated, str(answer))
        status, answer = self.call("GET", "/exposures?deployment_id=d1", rotated)
        self.assertEqual(status, 200)
        self.assertEqual([row["deployment_id"] for row in answer["exposures"]], ["d1"])
        status, answer = self.call("GET", "/exposures?deployment_id=d2", rotated)
        self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))
        self.assertEqual(self.call("GET", "/exposures?deployment_id=d1", self.team)[0], 401)

    def test_repeated_rotation_invalidates_every_old_token(self):
        first, second = uuid.uuid4().hex, uuid.uuid4().hex
        for day, value in ((2, first), (3, second)):
            status, _ = self.call("POST", "/tokens", self.ops,
                                  {"role": "feed", "token": value, "day": day})
            self.assertEqual(status, 200)
        release = {"package": "libz", "version": "1.0.0", "day": 4}
        for old in (self.feed, first):
            status, answer = self.call("POST", "/releases", old, release)
            self.assertEqual((status, answer["error"]["code"]), (401, "unauthenticated"))
        self.assertEqual(self.call("POST", "/releases", second, release)[0], 201)

    def test_windows_use_plan_day_modulo_seven(self):
        self.release("1.0.0")
        self.release("1.2.0")
        self.advisory()
        self.scan()
        expected = [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}]
        for day, upgrades in [(0, expected), (1, []), (7, expected)]:
            status, answer = self.call("POST", "/plans", self.ops, {"day": day, "slots": 1})
            self.assertEqual(status, 201)
            self.assertEqual(answer["plan"]["upgrades"], upgrades)

    def test_restart_preserves_exact_days_state_and_replays(self):
        huge = 10 ** 40
        key = uuid.uuid4().hex
        body = {"package": "libz", "version": "1.0.0", "day": huge}
        first = self.call("POST", "/releases", self.feed, body, key=key)
        self.assertEqual(first[0], 201)
        self.assertEqual(self.call("POST", "/plans", self.ops,
                                   {"day": huge, "slots": 0})[0], 201)
        self.assertEqual(self.advisory(day=huge)[0], 201)
        self.assertEqual(self.scan(day=huge)[0], 200)
        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.assertEqual(self.state.high_day, huge)
        self.assertEqual(self.call("POST", "/releases", self.feed, body, key=key), first)
        status, answer = self.call("POST", "/plans", self.ops, {"day": huge, "slots": 0})
        self.assertEqual((status, answer["error"]["code"]), (409, "already_planned"))
        snapshot = self.state.release_for("plain", "libz", "1.0.0")
        self.assertEqual(snapshot["day"], huge)
        status, answer = self.call("GET", "/exposures", self.ops)
        self.assertEqual(status, 200)
        self.assertEqual([(row["opened_day"], row["fix_by"], row["overdue"])
                          for row in answer["exposures"]], [(huge, huge + 30, False)])


if __name__ == "__main__":
    unittest.main()
