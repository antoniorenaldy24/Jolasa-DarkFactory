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


class Stage4MutationTests(unittest.TestCase):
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
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        }
        self.call("POST", "/_test/reset", body=self.reset)

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None, key=None, omit_key=False, api=None):
        headers = {} if omit_key else {"Idempotency-Key": key or uuid.uuid4().hex}
        if role is not None:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return (api or self.api).dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, version="1.0.0", day=0):
        return self.call("POST", "/releases", "feed",
                         {"package": "libz", "version": version, "day": day})

    def advisory(self, advisory_id="A1", day=0):
        return self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": day,
        })

    def scan(self, version="1.0.0", day=0, deployment="d1", key=None):
        return self.call("POST", f"/deployments/{deployment}/scans", "scanner",
                         {"day": day, "packages": [{"package": "libz", "version": version}]},
                         key=key)

    def open_exposure(self):
        self.release()
        self.advisory()
        self.scan()

    def restart(self):
        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)

    def test_revision_metadata_validation_authorization_and_replay(self):
        self.open_exposure()
        published = self.call("GET", "/advisories/A1", "ops")[1]["advisory"]
        self.assertIsNone(published["amended_day"])
        self.assertIsNone(published["withdrawn_day"])
        body = {"day": 1, "severity": 85}
        for role in ("scanner", "ops", "team1"):
            self.assertEqual(self.call("POST", "/advisories/A1/amendments", role, body)[0], 403)
        self.assertEqual(self.call("POST", "/advisories/A1/amendments", "feed", body,
                                   omit_key=True)[0], 422)
        for invalid in ({"day": 1}, {"day": 1, "ranges": []},
                        {"day": 1, "severity": 101}, {"day": 1, "severity": 80, "extra": 1}):
            self.assertEqual(self.call("POST", "/advisories/A1/amendments", "feed", invalid)[0],
                             422)
        first = self.call("POST", "/advisories/A1/amendments", "feed", body, key="revision")
        self.assertEqual(first[0], 200)
        self.assertEqual((first[1]["advisory"]["severity"], first[1]["advisory"]["amended_day"]),
                         (85, 1))
        self.assertEqual(first[1]["advisory"]["ranges"], published["ranges"])
        self.assertEqual(self.call("POST", "/advisories/A1/amendments", "feed", body,
                                   key="revision"), first)
        self.assertEqual(self.call("POST", "/advisories/A1/amendments", "feed",
                                   {"day": 1, "severity": 86}, key="revision")[1]["error"]["code"],
                         "idempotency_key_reuse")
        ranges = [{"introduced": "1.0.0", "fixed": "1.1.0"}]
        second = self.call("POST", "/advisories/A1/amendments", "feed",
                           {"day": 2, "ranges": ranges})
        self.assertEqual((second[1]["advisory"]["severity"], second[1]["advisory"]["amended_day"]),
                         (85, 2))
        withdrawn = self.call("POST", "/advisories/A1/withdrawal", "feed", {"day": 3})
        self.assertEqual(withdrawn[0], 200)
        self.assertEqual(withdrawn[1]["advisory"]["withdrawn_day"], 3)
        self.assertEqual(self.call("GET", "/exposures", "ops")[1]["exposures"], [])
        for path, payload in (("/advisories/A1/withdrawal", {"day": 3}),
                              ("/advisories/A1/amendments", {"day": 3, "severity": 90}),
                              ("/advisories/A1/exploited", {"day": 3})):
            answer = self.call("POST", path, "feed", payload)
            self.assertEqual((answer[0], answer[1]["error"]["code"]), (409, "withdrawn"))
        self.restart()
        self.assertEqual(self.call("GET", "/advisories/A1", "ops"), withdrawn)

    def test_backdated_exploitation_and_historical_views(self):
        self.release(day=2)
        self.advisory(day=2)
        self.scan(day=2)
        flagged = self.call("POST", "/advisories/A1/exploited", "feed",
                            {"day": 6, "since": 4})
        self.assertEqual((flagged[0], flagged[1]["advisory"]["exploited_day"]), (200, 4))
        for since in (-1, 1.5, 7, True):
            answer = self.call("POST", "/advisories/A1/exploited", "feed",
                               {"day": 6, "since": since})
            self.assertEqual((answer[0], answer[1]["error"]["code"]), (422, "validation_failed"))
        self.assertFalse(self.call("GET", "/exposures?as_of=3", "ops")[1]
                         ["exposures"][0]["exploited"])
        self.assertTrue(self.call("GET", "/exposures?as_of=4", "ops")[1]
                        ["exposures"][0]["exploited"])
        duplicate = self.call("POST", "/advisories/A1/exploited", "feed", {"day": 6})
        self.assertEqual((duplicate[0], duplicate[1]["error"]["code"]), (409, "already_exploited"))
        self.advisory("A2", day=6)
        early = self.call("POST", "/advisories/A2/exploited", "feed", {"day": 6, "since": 5})
        self.assertEqual((early[0], early[1]["error"]["code"]), (409, "before_publication"))

    def test_late_scan_boundaries_current_history_restart_and_replay(self):
        for version in ("1.0.0", "1.1.0", "1.2.0"):
            self.release(version)
        self.scan("1.0.0", day=20)
        late = self.scan("1.1.0", day=6, key="late-scan")
        self.assertEqual(late[0], 200)
        current = late[1]["deployment"]
        self.assertEqual((current["packages"][0]["version"], current["last_scan_day"]),
                         ("1.0.0", 20))
        historical = self.call("GET", "/deployments/d1?as_of=6", "ops")[1]["deployment"]
        self.assertEqual((historical["packages"][0]["version"], historical["last_scan_day"]),
                         ("1.1.0", 6))
        rejected = self.scan("1.1.0", day=5)
        self.assertEqual((rejected[0], rejected[1]["error"]["code"]), (409, "stale_time"))
        equal = self.scan("1.2.0", day=20)
        self.assertEqual(equal[1]["deployment"]["packages"][0]["version"], "1.2.0")
        self.assertEqual(self.scan("1.1.0", day=6, key="late-scan"), late)
        self.restart()
        self.assertEqual(self.state.high_day, 20)
        self.assertEqual(self.call("GET", "/deployments/d1", "ops"), equal)

    def test_acceptance_roles_validation_conflicts_and_durability(self):
        self.open_exposure()
        body = {"deployment_id": "d1", "advisory_id": "A1", "until": 5, "day": 1}
        for role in ("feed", "scanner"):
            self.assertEqual(self.call("POST", "/acceptances", role, body)[0], 403)
        self.assertEqual(self.call("POST", "/acceptances", "team1", body, omit_key=True)[0], 422)
        self.assertEqual(self.call("POST", "/acceptances", "team1", {**body, "until": 0})[0], 422)
        self.assertEqual(self.call("POST", "/acceptances", "team2", body)[0], 404)
        self.assertEqual(self.call("POST", "/acceptances", "ops",
                                   {**body, "deployment_id": "missing"})[0], 404)
        for advisory_id, deployment_id in (("missing", "d1"), ("A1", "d2")):
            answer = self.call("POST", "/acceptances", "ops",
                               {**body, "advisory_id": advisory_id,
                                "deployment_id": deployment_id})
            self.assertEqual((answer[0], answer[1]["error"]["code"]), (409, "not_exposed"))
        accepted = self.call("POST", "/acceptances", "team1", body, key="accept")
        self.assertEqual(accepted, (201, {"acceptance": {
            "deployment_id": "d1", "advisory_id": "A1", "from": 1, "until": 5}}))
        self.assertEqual(self.call("POST", "/acceptances", "team1", body, key="accept"), accepted)
        second = self.call("POST", "/acceptances", "ops", {**body, "day": 2, "until": 8},
                           key="accept")
        self.assertEqual(second[0], 201)
        self.assertEqual(self.call("POST", "/acceptances", "feed", body, key="accept")[0], 403)
        rotated = uuid.uuid4().hex
        self.assertEqual(self.call("POST", "/tokens", "ops",
                                   {"team_id": "t1", "token": rotated, "day": 9})[0], 200)
        self.tokens["team1"] = rotated
        self.restart()
        self.assertEqual(len(self.state.acceptances), 2)
        self.assertEqual(self.call("POST", "/acceptances", "team1", body, key="accept"), accepted)
        document = self.call("GET", "/_test/export")[1]
        target = State(Store(f"{self.temp.name}/target.db"))
        try:
            target_api = API(target)
            self.assertEqual(self.call("POST", "/_test/import", body=document,
                                       api=target_api), (204, None))
            self.assertEqual(self.call("GET", "/_test/export", api=target_api), (200, document))
        finally:
            target.close()

    def test_permission_precedes_replay_and_scan_stale_precedes_state(self):
        self.open_exposure()
        body = {"day": 1, "severity": 85}
        first = self.call("POST", "/advisories/A1/amendments", "feed", body, key="shared")
        self.assertEqual(first[0], 200)
        acceptance = {"deployment_id": "d1", "advisory_id": "A1", "until": 5, "day": 1}
        for role in ("feed", "scanner"):
            answer = self.call("POST", "/acceptances", role, acceptance, key="shared")
            self.assertEqual((answer[0], answer[1]["error"]["code"]), (403, "forbidden"))
        self.assertEqual(self.call("POST", "/advisories/A1/amendments", "feed", body,
                                   key="shared"), first)

        self.assertEqual(self.release("2.0.0", day=20)[0], 201)
        unknown = {"day": 6, "packages": [{"package": "libz", "version": "9.0.0"}]}
        answer = self.call("POST", "/deployments/d1/scans", "scanner", unknown)
        self.assertEqual((answer[0], answer[1]["error"]["code"]), (409, "unknown_release"))
        unknown["day"] = 5
        answer = self.call("POST", "/deployments/d1/scans", "scanner", unknown)
        self.assertEqual((answer[0], answer[1]["error"]["code"]), (409, "stale_time"))

    def test_stage3_import_has_a_separate_scan_floor(self):
        self.release()
        self.scan(day=20)
        document = self.call("GET", "/_test/export")[1]
        state = copy.deepcopy(document["state"])
        state.pop("scan_floor")
        state.pop("acceptances")
        for row in state["advisories"]:
            row.pop("amended_day")
            row.pop("withdrawn_day")
        encoded = json.dumps(state, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode()
        document = {"format": document["format"], "state": state,
                    "digest": hashlib.sha256(encoded).hexdigest()}
        target = State(Store(f"{self.temp.name}/stage3.db"))
        try:
            api = API(target)
            self.assertEqual(self.call("POST", "/_test/import", body=document, api=api),
                             (204, None))
            answer = self.call("POST", "/deployments/d1/scans", "scanner",
                               {"day": 19, "packages": []}, api=api)
            self.assertEqual((answer[0], answer[1]["error"]["code"]), (409, "stale_time"))
            self.assertEqual(self.call("POST", "/deployments/d1/scans", "scanner",
                                       {"day": 20, "packages": []}, api=api)[0], 200)
        finally:
            target.close()


if __name__ == "__main__":
    unittest.main()
