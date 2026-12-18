import copy
import hashlib
import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from state import State
from storage import Store


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/source.db"))
        self.api = API(self.state)
        self.target = None
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.new_feed = uuid.uuid4().hex
        self.new_team = uuid.uuid4().hex
        self.reset = {
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1",
                             "criticality": 3, "windows": [0]}],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        }
        self.call(self.api, "POST", "/_test/reset", body=self.reset)

    def tearDown(self):
        if self.target is not None:
            self.target.close()
        self.state.close()
        self.temp.cleanup()

    def call(self, api, method, path, token=None, body=None, key=None, raw=None):
        headers = {"Idempotency-Key": key or uuid.uuid4().hex}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if raw is None:
            raw = b"" if body is None else json.dumps(body).encode()
        try:
            return api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def populate(self):
        self.release_body = {"package": "libz", "version": "1.0.0", "day": 0}
        self.release_key = uuid.uuid4().hex
        self.first_release = self.call(self.api, "POST", "/releases", self.tokens["feed"],
                                       self.release_body, key=self.release_key)
        self.assertEqual(self.first_release[0], 201)
        self.assertEqual(self.call(self.api, "POST", "/releases", self.tokens["feed"],
                                   {"package": "libz", "version": "1.2.0", "day": 0})[0], 201)
        self.assertEqual(self.call(self.api, "POST", "/advisories", self.tokens["feed"], {
            "advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": 0,
        })[0], 201)
        self.assertEqual(self.call(self.api, "POST", "/deployments/d1/scans",
                                   self.tokens["scanner"],
                                   {"day": 0, "packages": [{"package": "libz",
                                                            "version": "1.0.0"}]})[0], 200)
        self.assertEqual(self.call(self.api, "POST", "/deployments/d1/changes",
                                   self.tokens["ops"],
                                   {"day": 1, "criticality": 5, "windows": [0, 1]})[0], 200)
        self.assertEqual(self.call(self.api, "POST", "/tokens", self.tokens["ops"],
                                   {"role": "feed", "token": self.new_feed, "day": 2})[0], 200)
        self.assertEqual(self.call(self.api, "POST", "/tokens", self.tokens["ops"],
                                   {"team_id": "t1", "token": self.new_team, "day": 3})[0], 200)
        self.assertEqual(self.call(self.api, "POST", "/plans", self.tokens["ops"],
                                   {"day": 7, "slots": 1})[0], 201)
        self.assertEqual(self.call(self.api, "POST", "/advisories/A1/exploited", self.new_feed,
                                   {"day": 8})[0], 200)
        self.refusal_key = uuid.uuid4().hex
        self.refusal = self.call(self.api, "POST", "/releases", self.new_feed,
                                 {**self.release_body, "day": 8}, key=self.refusal_key)
        self.assertEqual((self.refusal[0], self.refusal[1]["error"]["code"]),
                         (409, "already_released"))
        self.stale_key = uuid.uuid4().hex
        self.stale_refusal = self.call(self.api, "POST", "/releases", self.new_feed,
                                       {**self.release_body, "day": 0}, key=self.stale_key)
        self.assertEqual((self.stale_refusal[0], self.stale_refusal[1]["error"]["code"]),
                         (409, "stale_time"))

    def test_round_trip_preserves_behavior_and_replays_after_restart(self):
        self.populate()
        status, document = self.call(self.api, "GET", "/_test/export")
        self.assertEqual(status, 200)
        self.assertEqual(document["state"]["high_day"], 8)
        self.assertEqual(len(document["state"]["plans"]), 1)
        self.assertEqual(len(document["state"]["exposures"]), 1)

        path = f"{self.temp.name}/target.db"
        self.target = State(Store(path))
        target_api = API(self.target)
        other = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops")}
        self.assertEqual(self.call(target_api, "POST", "/_test/reset", body={
            "teams": [], "deployments": [], "feed_token": other["feed"],
            "scanner_token": other["scanner"], "ops_token": other["ops"],
        })[0], 204)
        self.assertEqual(self.call(target_api, "POST", "/releases", other["feed"],
                                   {"package": "old", "version": "1.0.0", "day": 4})[0], 201)
        self.assertEqual(self.call(target_api, "POST", "/_test/import", body=document),
                         (204, None))
        self.assertEqual(self.call(target_api, "GET", "/_test/export"), (200, document))
        for route in ("/summary", "/exposures", "/advisories/A1"):
            self.assertEqual(self.call(target_api, "GET", route, self.tokens["ops"]),
                             self.call(self.api, "GET", route, self.tokens["ops"]))
        self.assertEqual(self.call(target_api, "GET", "/deployments/d1", self.new_team),
                         self.call(self.api, "GET", "/deployments/d1", self.new_team))
        self.assertEqual(self.call(target_api, "GET", "/deployments/d1",
                                   self.tokens["team"])[0], 401)
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   self.release_body, key=self.release_key), self.first_release)
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   {**self.release_body, "day": 8}, key=self.refusal_key),
                         self.refusal)
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   {**self.release_body, "day": 0}, key=self.stale_key),
                         self.stale_refusal)
        status, answer = self.call(target_api, "POST", "/tokens", self.tokens["ops"],
                                   {"role": "scanner", "token": self.tokens["feed"], "day": 8})
        self.assertEqual((status, answer["error"]["code"]), (409, "token_taken"))
        status, document = self.call(target_api, "GET", "/_test/export")
        self.assertEqual(status, 200)

        self.target.close()
        self.target = State(Store(path))
        target_api = API(self.target)
        self.assertEqual(self.call(target_api, "GET", "/_test/export"), (200, document))
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   self.release_body, key=self.release_key), self.first_release)

    def test_stage_1_export_defaults_to_plain_and_preserves_replays(self):
        self.populate()
        status, native = self.call(self.api, "GET", "/_test/export")
        self.assertEqual(status, 200)

        def without_ecosystem(value):
            if isinstance(value, dict):
                return {key: without_ecosystem(item) for key, item in value.items()
                        if key != "ecosystem"}
            if isinstance(value, list):
                return [without_ecosystem(item) for item in value]
            return value

        legacy_state = without_ecosystem(native["state"])
        legacy_state.pop("yanks")
        legacy_state.pop("freezes")
        encoded = json.dumps(legacy_state, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode()
        legacy = {"format": "exposure-stage-1-transfer", "state": legacy_state,
                  "digest": hashlib.sha256(encoded).hexdigest()}

        path = f"{self.temp.name}/legacy-target.db"
        self.target = State(Store(path))
        target_api = API(self.target)
        self.assertEqual(self.call(target_api, "POST", "/_test/import", body=legacy),
                         (204, None))
        status, imported = self.call(target_api, "GET", "/_test/export")
        self.assertEqual(status, 200)
        self.assertEqual(imported["format"], "exposure-stage-2-transfer")
        self.assertEqual(imported["state"]["high_day"], native["state"]["high_day"])
        for name in ("releases", "advisories", "exposures"):
            for row in imported["state"][name]:
                self.assertEqual(row["ecosystem"], "plain")
        for deployment in imported["state"]["deployments"]:
            for row in deployment["packages"]:
                self.assertEqual(row["ecosystem"], "plain")
        for plan in imported["state"]["plans"]:
            for row in plan["upgrades"]:
                self.assertEqual(row["ecosystem"], "plain")

        for route in ("/summary", "/exposures", "/advisories/A1"):
            self.assertEqual(self.call(target_api, "GET", route, self.tokens["ops"]),
                             self.call(self.api, "GET", route, self.tokens["ops"]))
        self.assertEqual(self.call(target_api, "GET", "/deployments/d1", self.new_team),
                         self.call(self.api, "GET", "/deployments/d1", self.new_team))

        original = next(row["response"] for row in legacy_state["idempotency"]
                        if row["caller_id"] == "feed" and row["key"] == self.release_key)
        self.assertNotIn("ecosystem", original["release"])
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   self.release_body, key=self.release_key),
                         (self.first_release[0], original))
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   {**self.release_body, "day": 8}, key=self.refusal_key),
                         self.refusal)
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   {**self.release_body, "day": 0}, key=self.stale_key),
                         self.stale_refusal)

        continuation = {"package": "libz", "version": "1.3.0", "day": 8}
        continuation_key = uuid.uuid4().hex
        expected = self.call(self.api, "POST", "/releases", self.new_feed,
                             continuation, key=continuation_key)
        actual = self.call(target_api, "POST", "/releases", self.new_feed,
                           continuation, key=continuation_key)
        self.assertEqual(actual, expected)
        self.assertEqual((actual[0], actual[1]["release"]["ecosystem"]), (201, "plain"))
        plan = {"day": 9, "slots": 1}
        plan_key = uuid.uuid4().hex
        expected = self.call(self.api, "POST", "/plans", self.tokens["ops"], plan, key=plan_key)
        actual = self.call(target_api, "POST", "/plans", self.tokens["ops"], plan, key=plan_key)
        self.assertEqual(actual, expected)
        self.assertEqual(actual[0], 201)
        for upgrade in actual[1]["plan"]["upgrades"]:
            self.assertEqual(upgrade["ecosystem"], "plain")

        self.target.close()
        self.target = State(Store(path))
        target_api = API(self.target)
        self.assertEqual(self.call(target_api, "POST", "/releases", self.new_feed,
                                   self.release_body, key=self.release_key),
                         (self.first_release[0], original))

    def test_native_round_trip_sorts_mixed_ecosystem_packages(self):
        for eco, text in (("heron", "1.0"), ("wren", "1.0.0"), ("plain", "1.0.0")):
            status, _answer = self.call(self.api, "POST", "/releases", self.tokens["feed"],
                                        {"ecosystem": eco, "package": "libz", "version": text,
                                         "day": 0})
            self.assertEqual(status, 201)
        packages = [{"ecosystem": eco, "package": "libz", "version": text}
                    for eco, text in (("heron", "1.0"), ("wren", "1.0.0"),
                                      ("plain", "1.0.0"))]
        self.assertEqual(self.call(self.api, "POST", "/deployments/d1/scans",
                                   self.tokens["scanner"], {"day": 0, "packages": packages})[0],
                         200)
        status, document = self.call(self.api, "GET", "/_test/export")
        self.assertEqual(status, 200)

        self.target = State(Store(f"{self.temp.name}/mixed-target.db"))
        target_api = API(self.target)
        self.assertEqual(self.call(target_api, "POST", "/_test/import", body=document),
                         (204, None))
        self.assertEqual(self.call(target_api, "GET", "/_test/export"), (200, document))
        status, answer = self.call(target_api, "GET", "/deployments/d1", self.tokens["ops"])
        self.assertEqual(status, 200)
        self.assertEqual(answer["deployment"]["packages"],
                         sorted(packages, key=lambda row: (row["ecosystem"], row["package"])))

    def test_foreign_or_modified_documents_change_nothing(self):
        self.populate()
        status, document = self.call(self.api, "GET", "/_test/export")
        self.assertEqual(status, 200)
        missing = copy.deepcopy(document)
        del missing["state"]["plans"]
        modified = copy.deepcopy(document)
        modified["state"]["high_day"] = 9
        extra = copy.deepcopy(document)
        extra["unexpected"] = True
        wrong_digest = copy.deepcopy(document)
        wrong_digest["digest"] = "0" * 64
        for candidate in ({}, {"format": "other"}, missing, modified, extra, wrong_digest):
            with self.subTest(candidate=str(candidate)[:100]):
                status, answer = self.call(self.api, "POST", "/_test/import", body=candidate)
                self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
                self.assertEqual(self.call(self.api, "GET", "/_test/export"), (200, document))
        status, answer = self.call(self.api, "POST", "/_test/import", raw=b"{")
        self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(self.call(self.api, "GET", "/_test/export"), (200, document))


if __name__ == "__main__":
    unittest.main()
