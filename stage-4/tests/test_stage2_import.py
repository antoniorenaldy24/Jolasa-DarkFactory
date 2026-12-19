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


class Stage2ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.source = State(Store(f"{self.temp.name}/source.db"))
        self.source_api = API(self.source)
        self.targets = []
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.call(self.source_api, "POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1",
                             "criticality": 3, "windows": [0]}],
            "feed_token": self.tokens["feed"],
            "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })

    def tearDown(self):
        for target in self.targets:
            target.close()
        self.source.close()
        self.temp.cleanup()

    def call(self, api, method, path, token=None, body=None, key=None):
        headers = {"Idempotency-Key": key or uuid.uuid4().hex}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def target(self, name="target.db"):
        state = State(Store(f"{self.temp.name}/{name}"))
        self.targets.append(state)
        return state, API(state)

    def populate(self):
        self.release_body = {"package": "libz", "version": "1.0.0", "day": 0}
        self.release_key = uuid.uuid4().hex
        self.assertEqual(self.call(self.source_api, "POST", "/releases", self.tokens["feed"],
                                   self.release_body, self.release_key)[0], 201)
        for body in (
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0},
            {"ecosystem": "heron", "package": "api", "version": "2.0", "day": 1},
        ):
            self.assertEqual(self.call(self.source_api, "POST", "/releases",
                                       self.tokens["feed"], body)[0], 201)
        self.assertEqual(self.call(self.source_api, "POST", "/advisories", self.tokens["feed"], {
            "advisory_id": "A1", "ecosystem": "wren", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": 1,
        })[0], 201)
        packages = [
            {"package": "libz", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
            {"ecosystem": "heron", "package": "api", "version": "2.0"},
        ]
        self.assertEqual(self.call(self.source_api, "POST", "/deployments/d1/scans",
                                   self.tokens["scanner"], {"day": 2, "packages": packages})[0],
                         200)
        self.assertEqual(self.call(self.source_api, "POST", "/deployments/d1/changes",
                                   self.tokens["ops"], {"day": 3, "criticality": 5})[0], 200)
        self.assertEqual(self.call(self.source_api, "POST", "/plans", self.tokens["ops"],
                                   {"day": 4, "slots": 0})[0], 201)
        self.refusal_key = uuid.uuid4().hex
        self.refusal = self.call(self.source_api, "POST", "/releases", self.tokens["feed"],
                                 {**self.release_body, "day": 4}, self.refusal_key)
        self.assertEqual((self.refusal[0], self.refusal[1]["error"]["code"]),
                         (409, "already_released"))

    def documents(self):
        status, native = self.call(self.source_api, "GET", "/_test/export")
        self.assertEqual(status, 200)
        stage2 = copy.deepcopy(native)
        stage2["state"].pop("as_of_floor")
        for release in stage2["state"]["releases"]:
            release.pop("requires")
        for row in stage2["state"]["idempotency"]:
            release = row["response"].get("release")
            if release is not None:
                release.pop("requires", None)
        encoded = json.dumps(stage2["state"], sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode()
        stage2["digest"] = hashlib.sha256(encoded).hexdigest()
        return native, stage2

    def test_stage2_import_replay_continuation_and_historical_floor(self):
        self.populate()
        _native, document = self.documents()
        target, api = self.target()
        self.assertEqual(self.call(api, "POST", "/_test/import", body=document), (204, None))

        status, exported = self.call(api, "GET", "/_test/export")
        self.assertEqual(status, 200)
        self.assertEqual(exported["state"]["as_of_floor"], 4)
        self.assertEqual({row["ecosystem"] for row in exported["state"]["releases"]},
                         {"plain", "wren", "heron"})
        self.assertTrue(all(row["requires"] == [] for row in exported["state"]["releases"]))
        deployment = self.call(api, "GET", "/deployments/d1", self.tokens["ops"])[1]["deployment"]
        self.assertEqual([row["ecosystem"] for row in deployment["packages"]],
                         ["heron", "plain", "wren"])

        original = next(row for row in document["state"]["idempotency"]
                        if row["caller_id"] == "feed" and row["key"] == self.release_key)
        replay = self.call(api, "POST", "/releases", self.tokens["feed"],
                           self.release_body, self.release_key)
        self.assertEqual(replay, (original["status"], original["response"]))
        self.assertNotIn("requires", replay[1]["release"])
        self.assertEqual(self.call(api, "POST", "/releases", self.tokens["feed"],
                                   {**self.release_body, "day": 4}, self.refusal_key),
                         self.refusal)

        for path in ("/exposures?as_of=3", "/summary?as_of=3", "/deployments/d1?as_of=3"):
            status, answer = self.call(api, "GET", path, self.tokens["ops"])
            self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        for path in ("/exposures?as_of=4", "/summary?as_of=4", "/deployments/d1?as_of=4"):
            self.assertEqual(self.call(api, "GET", path, self.tokens["ops"])[0], 200)

        continuation = {"ecosystem": "wren", "package": "libz", "version": "1.2.0", "day": 5}
        self.assertEqual(self.call(api, "POST", "/releases", self.tokens["feed"], continuation)[0],
                         201)
        self.assertEqual(self.call(api, "GET", "/summary?as_of=5", self.tokens["ops"])[0], 200)
        self.assertEqual(self.call(api, "GET", "/summary?as_of=4", self.tokens["ops"])[0], 200)
        self.assertEqual(self.call(api, "GET", "/summary?as_of=3", self.tokens["ops"])[0], 422)

        target.close()
        self.targets.remove(target)
        target, api = self.target()
        self.assertEqual(self.call(api, "GET", "/summary?as_of=3", self.tokens["ops"])[0], 422)
        self.assertEqual(self.call(api, "POST", "/releases", self.tokens["feed"],
                                   self.release_body, self.release_key), replay)

    def stage3_document(self):
        native, _stage2 = self.documents()
        stage3 = copy.deepcopy(native)
        state = stage3["state"]
        state.pop("scan_floor")
        state.pop("acceptances")
        for advisory in state["advisories"]:
            advisory.pop("amended_day")
            advisory.pop("withdrawn_day")
        for row in state["idempotency"]:
            advisory = row["response"].get("advisory")
            if advisory is not None:
                advisory.pop("amended_day", None)
                advisory.pop("withdrawn_day", None)
        encoded = json.dumps(state, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode()
        stage3["digest"] = hashlib.sha256(encoded).hexdigest()
        return stage3

    def test_stage3_import_replay_continuation_and_special_floors(self):
        self.populate()
        self.assertEqual(self.call(self.source_api, "POST", "/plans", self.tokens["ops"],
                                   {"day": 20, "slots": 0})[0], 201)
        document = self.stage3_document()
        self.assertNotIn("scan_floor", document["state"])
        self.assertNotIn("acceptances", document["state"])

        target, api = self.target("stage3.db")
        self.assertEqual(self.call(api, "POST", "/_test/import", body=document), (204, None))
        status, exported = self.call(api, "GET", "/_test/export")
        self.assertEqual(status, 200)
        self.assertEqual(exported["state"]["scan_floor"], 20)
        self.assertEqual(exported["state"]["acceptances"], [])
        self.assertEqual(exported["state"]["as_of_floor"], 0)
        for advisory in exported["state"]["advisories"]:
            self.assertIsNone(advisory["amended_day"])
            self.assertIsNone(advisory["withdrawn_day"])

        status, answer = self.call(api, "GET", "/advisories/A1", self.tokens["ops"])
        self.assertEqual(status, 200)
        self.assertIsNone(answer["advisory"]["amended_day"])
        self.assertIsNone(answer["advisory"]["withdrawn_day"])
        status, answer = self.call(api, "GET", "/exposures", self.tokens["ops"])
        self.assertEqual(status, 200)
        self.assertTrue(answer["exposures"])
        self.assertTrue(all(row["accepted_until"] is None for row in answer["exposures"]))

        caller_tokens = {"feed": self.tokens["feed"], "scanner": self.tokens["scanner"],
                         "ops": self.tokens["ops"], "team:t1": self.tokens["team"]}
        for row in document["state"]["idempotency"]:
            with self.subTest(replay=(row["caller_id"], row["path"], row["key"])):
                actual = self.call(api, "POST", row["path"], caller_tokens[row["caller_id"]],
                                   json.loads(row["body"]), row["key"])
                self.assertEqual(actual, (row["status"], row["response"]))

        scan = next(row for row in document["state"]["idempotency"]
                    if row["path"] == "/deployments/d1/scans")
        scan_body = json.loads(scan["body"])
        for path in ("/exposures?as_of=19&known=19", "/summary?as_of=19&known=19"):
            status, answer = self.call(api, "GET", path, self.tokens["ops"])
            self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        for path in ("/exposures?as_of=19&known=20", "/summary?as_of=19&known=20"):
            self.assertEqual(self.call(api, "GET", path, self.tokens["ops"])[0], 200)

        status, answer = self.call(api, "POST", "/deployments/d1/scans", self.tokens["scanner"],
                                   {**scan_body, "day": 19})
        self.assertEqual((status, answer["error"]["code"]), (409, "stale_time"))
        self.assertEqual(self.call(api, "POST", "/deployments/d1/scans", self.tokens["scanner"],
                                   {**scan_body, "day": 20})[0], 200)
        self.assertEqual(self.call(api, "POST", "/releases", self.tokens["feed"],
                                   {"package": "libz", "version": "1.3.0", "day": 21})[0], 201)
        self.assertEqual(self.call(api, "POST", "/plans", self.tokens["ops"],
                                   {"day": 21, "slots": 1})[0], 201)
        self.assertEqual(self.call(api, "POST", "/deployments/d1/scans", self.tokens["scanner"],
                                   {**scan_body, "day": 21})[0], 200)
        self.assertEqual(self.call(api, "GET", "/summary?as_of=20&known=21",
                                   self.tokens["ops"])[0], 200)

        target.close()
        self.targets.remove(target)
        target, api = self.target("stage3.db")
        status, answer = self.call(api, "POST", "/deployments/d1/scans", self.tokens["scanner"],
                                   {**scan_body, "day": 19})
        self.assertEqual((status, answer["error"]["code"]), (409, "stale_time"))
        status, answer = self.call(api, "GET", "/summary?as_of=19&known=19", self.tokens["ops"])
        self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(self.call(api, "POST", scan["path"], self.tokens["scanner"],
                                   scan_body, scan["key"]), (scan["status"], scan["response"]))

    def test_native_import_keeps_earlier_historical_reads(self):
        self.populate()
        native, _stage2 = self.documents()
        _target, api = self.target("native.db")
        self.assertEqual(self.call(api, "POST", "/_test/import", body=native), (204, None))
        self.assertEqual(self.call(api, "GET", "/_test/export"), (200, native))
        self.assertEqual(self.call(api, "GET", "/summary?as_of=0", self.tokens["ops"])[0], 200)
        self.assertEqual(self.call(api, "GET", "/deployments/d1?as_of=2",
                                   self.tokens["ops"])[0], 200)


if __name__ == "__main__":
    unittest.main()
