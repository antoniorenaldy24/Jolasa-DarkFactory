import json
import tempfile
import unittest
import uuid

from api import API
from errors import ApiError
from planner import make_plan
from state import State
from storage import Store


class DependencyPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.reset = {
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                             "windows": list(range(7))}],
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

    def release(self, package, version, requires=None, ecosystem="plain"):
        body = {"ecosystem": ecosystem, "package": package, "version": version, "day": 0}
        if requires is not None:
            body["requires"] = requires
        self.assertEqual(self.call("POST", "/releases", "feed", body)[0], 201)

    def advisory(self, package="libz", fixed="3.0.0", ecosystem="plain"):
        self.assertEqual(self.call("POST", "/advisories", "feed", {
            "advisory_id": "A1", "ecosystem": ecosystem, "package": package,
            "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
            "severity": 75, "likelihood": 120, "day": 0,
        })[0], 201)

    def scan(self, packages, day=1):
        rows = [{"ecosystem": ecosystem, "package": package, "version": version}
                for ecosystem, package, version in packages]
        self.assertEqual(self.call("POST", "/deployments/d1/scans", "scanner",
                                   {"day": day, "packages": rows})[0], 200)

    def test_requirement_repair_uses_oldest_version_that_holds(self):
        for value in ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "2.0.0"):
            self.release("libz", value)
        self.release("app", "1.0.0", [{"package": "libz", "range": {
            "introduced": "1.2.0", "fixed": "2.0.0"}}])
        self.advisory()
        self.scan([("plain", "app", "1.0.0"), ("plain", "libz", "1.0.0")])
        status, answer = self.call("POST", "/plans", "ops", {"day": 7, "slots": 1})
        self.assertEqual(status, 201)
        self.assertEqual(answer["plan"]["upgrades"], [{
            "deployment_id": "d1", "ecosystem": "plain", "package": "libz",
            "version": "1.2.0",
        }])

    def test_simultaneous_upgrades_satisfy_requirements_in_both_directions(self):
        for value in ("1.0.0", "1.1.0", "2.0.0"):
            self.release("libz", value, ecosystem="wren")
        self.release("api", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": "1.1.0"}}], ecosystem="wren")
        self.release("worker", "1.0.0", [{"package": "libz", "range": {
            "introduced": None, "fixed": "1.1.0"}}], ecosystem="wren")
        self.release("api", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.1.0", "fixed": None}}], ecosystem="wren")
        self.release("worker", "2.0.0", [{"package": "libz", "range": {
            "introduced": "1.1.0", "fixed": "2.0.0"}}], ecosystem="wren")
        self.advisory(fixed="1.1.0", ecosystem="wren")
        self.scan([("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
                   ("wren", "worker", "1.0.0")], day=0)
        upgrades = make_plan(self.state, 0, 3)
        self.assertEqual({(row["package"], row["version"]) for row in upgrades},
                         {("libz", "1.1.0"), ("api", "2.0.0"), ("worker", "2.0.0")})
        self.assertEqual(make_plan(self.state, 0, 2), [])


if __name__ == "__main__":
    unittest.main()
