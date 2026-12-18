import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from planner import starting_plan
from state import State
from storage import Store


class EcosystemApiTests(unittest.TestCase):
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
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
                 "windows": list(range(7))},
            ],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        }
        self.call("POST", "/_test/reset", body=self.reset)

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None, key=None, omit_key=False):
        headers = {}
        if not omit_key:
            headers["Idempotency-Key"] = key or uuid.uuid4().hex
        if role is not None:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return self.api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, ecosystem, version, name="libz", day=0, key=None):
        body = {"package": name, "version": version, "day": day}
        if ecosystem is not None:
            body["ecosystem"] = ecosystem
        return self.call("POST", "/releases", "feed", body, key=key)

    def advisory(self, advisory_id, ecosystem, introduced, fixed, day=0):
        return self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "ecosystem": ecosystem, "package": "libz",
            "ranges": [{"introduced": introduced, "fixed": fixed}],
            "severity": 75, "likelihood": 120, "day": day,
        })

    def restart(self):
        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)

    def test_independent_packages_defaults_order_and_preserved_text(self):
        self.assertEqual(self.release(None, "1.0.0")[0], 201)
        self.assertEqual(self.release("wren", "1.0.0")[0], 201)
        self.assertEqual(self.release("crane", "1.0")[0], 201)
        self.assertEqual(self.release("wren", "1.0.0", name="alpha")[0], 201)
        self.assertEqual(self.release(None, "1.0.0", name="zeta")[0], 201)
        self.assertEqual(self.release("crane", "1.0", name="beta")[0], 201)
        self.assertEqual(self.release("heron", "1.0", name="aardvark")[0], 201)
        status, body = self.release("wren", "1.0.0+other")
        self.assertEqual((status, body["error"]["code"]), (409, "already_released"))
        self.assertEqual(self.advisory("A-w", "wren", "1.0.0", "2.0.0")[0], 201)
        self.assertEqual(self.advisory("A-c", "crane", "1.0", "2.0")[0], 201)
        status, answer = self.call("POST", "/deployments/d1/scans", "scanner", {
            "day": 0, "packages": [
                {"ecosystem": "wren", "package": "libz", "version": "1.0.0+scan"},
                {"package": "zeta", "version": "1.0.0"},
                {"ecosystem": "crane", "package": "libz", "version": "1.0-0"},
                {"ecosystem": "heron", "package": "aardvark", "version": "1.0"},
                {"ecosystem": "wren", "package": "alpha", "version": "1.0.0"},
                {"package": "libz", "version": "1.0.0"},
                {"ecosystem": "crane", "package": "beta", "version": "1.0"},
            ],
        })
        self.assertEqual(status, 200)
        packages = [
            {"ecosystem": "crane", "package": "beta", "version": "1.0"},
            {"ecosystem": "crane", "package": "libz", "version": "1.0-0"},
            {"ecosystem": "heron", "package": "aardvark", "version": "1.0"},
            {"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
            {"ecosystem": "plain", "package": "zeta", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "alpha", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0+scan"},
        ]
        expected = {"deployment": {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                   "windows": list(range(7)), "packages": packages,
                                   "last_scan_day": 0}}
        self.assertEqual(answer, expected)
        for role in ("team1", "ops"):
            status, actual = self.call("GET", "/deployments/d1", role)
            self.assertEqual(status, 200)
            self.assertEqual(set(actual), {"deployment"})
            for name, value in expected["deployment"].items():
                with self.subTest(role=role, field=name):
                    self.assertEqual(actual["deployment"][name], value)
        rows = self.call("GET", "/exposures", "ops")[1]["exposures"]
        self.assertEqual([(row["advisory_id"], row["ecosystem"], row["version"])
                          for row in rows], [("A-c", "crane", "1.0-0"),
                                             ("A-w", "wren", "1.0.0+scan")])
        filtered = self.call("GET", "/exposures?ecosystem=wren", "ops")[1]["exposures"]
        self.assertEqual([row["advisory_id"] for row in filtered], ["A-w"])
        self.assertEqual(self.call("GET", "/exposures?ecosystem=other", "ops"),
                         (422, {"error": {"code": "validation_failed",
                                          "message": "invalid ecosystem"}}))
        for ecosystem in ("plain", "wren", "crane"):
            answer = self.call("GET", "/advisories/A-c" if ecosystem == "crane" else
                               "/advisories/A-w", "ops")
            self.assertIn("ecosystem", answer[1]["advisory"])

    def test_invalid_ecosystem_and_version_in_every_position(self):
        for route, role, body in (
            ("/releases", "feed", {"ecosystem": "bad", "package": "libz",
                                   "version": "1.0.0", "day": 0}),
            ("/advisories", "feed", {"advisory_id": "BAD", "ecosystem": "bad",
                                     "package": "libz", "ranges": [], "severity": 1,
                                     "likelihood": 1, "day": 0}),
            ("/deployments/d1/scans", "scanner", {"day": 0, "packages": [
                {"ecosystem": "bad", "package": "libz", "version": "1.0.0"}]}),
        ):
            status, answer = self.call("POST", route, role, body)
            self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        for ecosystem, bad in (("plain", "1.0"), ("wren", "1.0.0-01"),
                               ("heron", "1.0.post"), ("crane", "a1.0")):
            with self.subTest(ecosystem=ecosystem):
                self.assertEqual(self.release(ecosystem, bad)[0], 422)
                self.assertEqual(self.advisory(f"BAD-{ecosystem}", ecosystem, bad, None)[0], 422)
                status, _ = self.call("POST", "/deployments/d1/scans", "scanner", {
                    "day": 0, "packages": [{"ecosystem": ecosystem, "package": "libz",
                                            "version": bad}]})
                self.assertEqual(status, 422)

    def test_plan_uses_equivalence_and_release_text(self):
        self.release("heron", "1.0")
        self.release("heron", "2.0")
        self.advisory("AH", "heron", "1.0", "2.0")
        self.call("POST", "/deployments/d1/scans", "scanner", {"day": 0, "packages": [
            {"ecosystem": "heron", "package": "libz", "version": "0!1.0.0"}]})
        status, answer = self.call("POST", "/plans", "ops", {"day": 0, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(answer["plan"]["upgrades"], [
            {"deployment_id": "d1", "ecosystem": "heron", "package": "libz", "version": "2.0"}])
        exposure = self.call("GET", "/exposures", "ops")[1]["exposures"][0]
        self.assertEqual(exposure["version"], "0!1.0.0")

    def test_yank_authorization_errors_replay_and_restart(self):
        self.release("heron", "2.0")
        body = {"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 1}
        self.assertEqual(self.call("POST", "/yanks", body=body)[0], 401)
        for role in ("ops", "scanner", "team1"):
            self.assertEqual(self.call("POST", "/yanks", role, body)[0], 403)
        self.assertEqual(self.call("POST", "/yanks", "feed", body, omit_key=True)[0], 422)
        key = uuid.uuid4().hex
        expected = (200, {"yank": {"ecosystem": "heron", "package": "libz",
                                   "version": "2.0", "day": 1}})
        self.assertEqual(self.call("POST", "/yanks", "feed", body, key=key), expected)
        self.assertEqual(self.call("POST", "/yanks", "feed", body, key=key), expected)
        changed = {**body, "version": "0!2.0.0"}
        status, answer = self.call("POST", "/yanks", "feed", changed, key=key)
        self.assertEqual((status, answer["error"]["code"]), (409, "idempotency_key_reuse"))
        status, answer = self.call("POST", "/yanks", "feed", body)
        self.assertEqual((status, answer["error"]["code"]), (409, "already_yanked"))
        status, answer = self.call("POST", "/yanks", "feed", {**body, "version": "3.0"})
        self.assertEqual((status, answer["error"]["code"]), (409, "unknown_release"))
        self.assertEqual(self.release("bad", "2.0")[0], 422)
        self.restart()
        self.assertEqual(self.call("POST", "/yanks", "feed", body, key=key), expected)
        document = self.call("GET", "/_test/export")[1]
        self.assertEqual(self.call("POST", "/_test/import", body=document), (204, None))
        self.assertEqual(self.call("GET", "/_test/export"), (200, document))
        self.assertEqual(self.call("POST", "/yanks", "feed", body)[0], 409)

    def test_freeze_roles_validation_replay_and_restart(self):
        body = {"deployment_id": "d1", "from": 2, "until": 3, "day": 2}
        for role in ("feed", "scanner"):
            self.assertEqual(self.call("POST", "/freezes", role, body)[0], 403)
        self.assertEqual(self.call("POST", "/freezes", "team1", body, omit_key=True)[0], 422)
        key = uuid.uuid4().hex
        expected = (201, {"freeze": body})
        self.assertEqual(self.call("POST", "/freezes", "team1", body, key=key), expected)
        other = {"deployment_id": "d2", "from": 2, "until": 2, "day": 2}
        self.assertEqual(self.call("POST", "/freezes", "ops", other)[0], 201)
        for role, deployment in (("team1", "d2"), ("team2", "d1"), ("ops", "missing")):
            candidate = {**body, "deployment_id": deployment}
            status, answer = self.call("POST", "/freezes", role, candidate)
            self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))
        for candidate in ({**body, "day": 3, "from": 2},
                          {**body, "day": 3, "from": 4, "until": 3},
                          {**body, "from": -1}):
            self.assertEqual(self.call("POST", "/freezes", "ops", candidate)[0], 422)
        status, answer = self.call("POST", "/freezes", "team1", other, key=key)
        self.assertEqual((status, answer["error"]["code"]), (409, "idempotency_key_reuse"))
        self.restart()
        self.assertEqual(self.call("POST", "/freezes", "team1", body, key=key), expected)
        document = self.call("GET", "/_test/export")[1]
        self.assertEqual(len(document["state"]["freezes"]), 2)
        self.assertEqual(self.call("POST", "/_test/import", body=document), (204, None))
        self.assertEqual(self.call("GET", "/_test/export"), (200, document))

    def test_yanks_freezes_and_shared_slots_shape_plans(self):
        for release_version in ("1.0", "2.0", "3.0"):
            self.assertEqual(self.release("heron", release_version)[0], 201)
        self.assertEqual(self.advisory("AH", "heron", "1.0", "2.0")[0], 201)
        for deployment_id in ("d1", "d2"):
            status, _ = self.call("POST", f"/deployments/{deployment_id}/scans", "scanner", {
                "day": 0, "packages": [{"ecosystem": "heron", "package": "libz",
                                        "version": "0!1.0.0"}]})
            self.assertEqual(status, 200)
        expected = [{"deployment_id": deployment_id, "ecosystem": "heron",
                     "package": "libz", "version": "2.0"} for deployment_id in ("d1", "d2")]
        self.assertEqual(starting_plan(self.state, 0, 1), expected)
        status, answer = self.call("POST", "/plans", "ops", {"day": 0, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(answer["plan"]["upgrades"], expected)
        document = self.call("GET", "/_test/export")[1]
        self.assertEqual(self.call("POST", "/_test/import", body=document), (204, None))

        self.assertEqual(self.call("POST", "/yanks", "feed", {
            "ecosystem": "heron", "package": "libz", "version": "0!2.0.0", "day": 1,
        })[0], 200)
        self.assertEqual(self.call("POST", "/freezes", "team1", {
            "deployment_id": "d1", "from": 1, "until": 1, "day": 1,
        })[0], 201)
        status, answer = self.call("POST", "/plans", "ops", {"day": 1, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(answer["plan"]["upgrades"], [
            {"deployment_id": "d2", "ecosystem": "heron", "package": "libz", "version": "3.0"}])
        status, answer = self.call("POST", "/plans", "ops", {"day": 2, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(answer["plan"]["upgrades"], [
            {"deployment_id": deployment_id, "ecosystem": "heron", "package": "libz",
             "version": "3.0"} for deployment_id in ("d1", "d2")])
        status, _ = self.call("POST", "/deployments/d1/scans", "scanner", {
            "day": 3, "packages": [{"ecosystem": "heron", "package": "libz", "version": "2.0"}]})
        self.assertEqual(status, 200)

    def test_reversed_wren_prerelease_range_is_invalid(self):
        status, answer = self.advisory("AR", "wren", "1.0.0-alpha.1", "1.0.0-alpha.beta")
        self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))


if __name__ == "__main__":
    unittest.main()
