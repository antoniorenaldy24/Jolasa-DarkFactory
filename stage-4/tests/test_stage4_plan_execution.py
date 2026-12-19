import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from planner import make_plan, starting_plan
from state import State
from storage import Store


class Stage4PlanExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in
                       ("feed", "scanner", "ops", "team")}
        self.reset = {
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [
                {"deployment_id": deployment_id, "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))}
                for deployment_id in ("d1", "d2")
            ],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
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

    def release(self, package, value, requires=None):
        body = {"package": package, "version": value, "day": 0}
        if requires is not None:
            body["requires"] = requires
        self.assertEqual(self.call("POST", "/releases", "feed", body)[0], 201)

    def advisory(self, advisory_id, package, fixed="2.0.0"):
        self.assertEqual(self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": package,
            "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
            "severity": 75, "likelihood": 120, "day": 0,
        })[0], 201)

    def scan(self, deployment_id, packages, day=0):
        answer = self.call("POST", f"/deployments/{deployment_id}/scans", "scanner", {
            "day": day,
            "packages": [{"package": package, "version": value}
                         for package, value in packages],
        })
        self.assertEqual(answer[0], 200)
        return answer[1]["deployment"]

    def accept(self, deployment_id, advisory_id):
        answer = self.call("POST", "/acceptances", "team", {
            "deployment_id": deployment_id, "advisory_id": advisory_id,
            "day": 0, "until": 10,
        })
        self.assertEqual(answer[0], 201)

    def exposures(self, query=""):
        answer = self.call("GET", f"/exposures{query}", "ops")
        self.assertEqual(answer[0], 200)
        return answer[1]["exposures"]

    @staticmethod
    def identities(upgrades):
        return {(row["deployment_id"], row["package"], row["version"])
                for row in upgrades}

    def test_accepted_exposure_does_not_compel_rule_four_filling(self):
        for value in ("1.0.0", "2.0.0"):
            self.release("libz", value)
        self.advisory("A1", "libz")
        for deployment_id in ("d1", "d2"):
            self.scan(deployment_id, (("libz", "1.0.0"),))

        expected_all = {(deployment_id, "libz", "2.0.0")
                        for deployment_id in ("d1", "d2")}
        self.assertEqual(self.identities(starting_plan(self.state, 0, 2)), expected_all)
        self.assertEqual(self.identities(make_plan(self.state, 0, 2)), expected_all)

        self.accept("d1", "A1")
        expected_open = {("d2", "libz", "2.0.0")}
        self.assertEqual(self.identities(starting_plan(self.state, 0, 2)), expected_open)
        self.assertEqual(self.identities(make_plan(self.state, 0, 2)), expected_open)
        answer = self.call("POST", "/plans", "ops", {"day": 0, "slots": 2})
        self.assertEqual(answer[0], 201)
        self.assertEqual(self.identities(answer[1]["plan"]["upgrades"]), expected_open)
        rows = {row["deployment_id"]: row for row in self.exposures()}
        self.assertEqual(rows["d1"]["accepted_until"], 10)
        self.assertIsNone(rows["d2"]["accepted_until"])

    def test_acceptance_preserves_dependency_compatible_fullness(self):
        for value in ("1.0.0", "1.1.0"):
            self.release("libz", value)
        self.release("api", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": "1.1.0"}}])
        self.release("api", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.1.0", "fixed": "2.0.0"}}])
        self.advisory("A1", "libz", fixed="1.1.0")
        installed = (("libz", "1.0.0"), ("api", "1.0.0"))
        for deployment_id in ("d1", "d2"):
            self.scan(deployment_id, installed)

        expected_all = {(deployment_id, package, value)
                        for deployment_id in ("d1", "d2")
                        for package, value in (("libz", "1.1.0"), ("api", "2.0.0"))}
        self.assertEqual(self.identities(starting_plan(self.state, 0, 4)), expected_all)
        self.assertEqual(self.identities(make_plan(self.state, 0, 4)), expected_all)
        self.accept("d1", "A1")
        expected_open = {row for row in expected_all if row[0] == "d2"}
        self.assertEqual(self.identities(starting_plan(self.state, 0, 4)), expected_open)
        self.assertEqual(self.identities(make_plan(self.state, 0, 4)), expected_open)

        # A failed client upgrade is not forced into the scan: actual software, even when
        # inconsistent with the planned simultaneous set, is what the service records.
        deployment = self.scan("d2", (("libz", "1.1.0"), ("api", "1.0.0")), day=1)
        self.assertEqual({(row["package"], row["version"])
                          for row in deployment["packages"]},
                         {("libz", "1.1.0"), ("api", "1.0.0")})
        self.assertEqual([(row["deployment_id"], row["advisory_id"], row["accepted_until"])
                          for row in self.exposures()], [("d1", "A1", 10)])

    def test_all_some_and_no_upgrades_leave_only_actual_changes(self):
        for package in ("libz", "util"):
            for value in ("1.0.0", "2.0.0"):
                self.release(package, value)
            self.advisory(f"A-{package}", package)
        installed = (("libz", "1.0.0"), ("util", "1.0.0"))
        for deployment_id in ("d1", "d2"):
            self.scan(deployment_id, installed)
        before = self.exposures()
        answer = self.call("POST", "/plans", "ops", {"day": 0, "slots": 4})
        self.assertEqual(answer[0], 201)
        self.assertEqual(self.identities(answer[1]["plan"]["upgrades"]), {
            (deployment_id, package, "2.0.0")
            for deployment_id in ("d1", "d2") for package in ("libz", "util")
        })
        self.assertEqual(self.exposures(), before)

        # d1 carries out everything; d2 carries out libz but fails util.
        self.scan("d1", (("libz", "2.0.0"), ("util", "2.0.0")), day=1)
        partial = self.scan("d2", (("libz", "2.0.0"), ("util", "1.0.0")), day=1)
        self.assertEqual({(row["package"], row["version"])
                          for row in partial["packages"]},
                         {("libz", "2.0.0"), ("util", "1.0.0")})
        after_partial = self.exposures("?as_of=1")
        self.assertEqual([(row["deployment_id"], row["advisory_id"], row["version"])
                          for row in after_partial], [("d2", "A-util", "1.0.0")])

        # Repeating the identical carried-out result reports no new exposure change.
        unchanged = self.scan("d2", (("libz", "2.0.0"), ("util", "1.0.0")), day=2)
        self.assertEqual(unchanged["packages"], partial["packages"])
        self.assertEqual(self.exposures("?as_of=2"), after_partial)
        self.assertEqual(self.exposures("?as_of=0"), before)


if __name__ == "__main__":
    unittest.main()
