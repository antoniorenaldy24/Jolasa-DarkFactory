import json
import tempfile
import unittest
import uuid

from api import API
from dependency_optimizer import _loss
from errors import ApiError
from planner import _horizon_days, make_plan, starting_plan
from state import State
from storage import Store


class Stage4OptimizationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [
                {"deployment_id": deployment_id, "team_id": "t1", "criticality": 3,
                 "windows": list(range(7))} for deployment_id in ("d1", "d2")
            ],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })
        for value in ("1.0.0", "2.0.0", "3.0.0"):
            self.assertEqual(self.call("POST", "/releases", "feed", {
                "package": "lib", "version": value, "day": 0})[0], 201)
        for advisory_id, introduced, fixed, severity in (
                ("A1", "1.0.0", "2.0.0", 80), ("A2", "2.0.0", "3.0.0", 90)):
            self.assertEqual(self.call("POST", "/advisories", "feed", {
                "advisory_id": advisory_id, "package": "lib",
                "ranges": [{"introduced": introduced, "fixed": fixed}],
                "severity": severity, "likelihood": 120, "day": 0})[0], 201)
        for deployment_id in ("d1", "d2"):
            self.scan(deployment_id, "1.0.0", 0)
        self.assertEqual(self.call("POST", "/acceptances", "team", {
            "deployment_id": "d1", "advisory_id": "A1", "day": 0, "until": 10})[0], 201)

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None):
        headers = {"Idempotency-Key": uuid.uuid4().hex}
        if role is not None:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        try:
            return self.api.dispatch(method, path, headers,
                                     b"" if body is None else json.dumps(body).encode())
        except ApiError as error:
            return error.status, error.body()

    def scan(self, deployment_id, value, day):
        self.assertEqual(self.call("POST", f"/deployments/{deployment_id}/scans", "scanner", {
            "day": day, "packages": [{"package": "lib", "version": value}]})[0], 200)

    def test_acceptance_aware_starting_policy_is_beaten_over_two_days(self):
        baseline_first = starting_plan(self.state, 0, 1)
        optimized_first = make_plan(self.state, 0, 1)
        self.assertEqual(baseline_first, [
            {"deployment_id": "d2", "ecosystem": "plain", "package": "lib", "version": "2.0.0"}])
        self.assertEqual(optimized_first, [
            {"deployment_id": "d2", "ecosystem": "plain", "package": "lib", "version": "3.0.0"}])
        baseline_loss = _loss(self.state, 0, baseline_first)
        optimized_loss = _loss(self.state, 0, optimized_first)
        self.assertEqual((baseline_loss, optimized_loss), (270, 0))

        # Carry out each first-day choice in an independent replay, then plan the next day.
        for policy, first, expected in ((starting_plan, baseline_first, 270),
                                        (make_plan, optimized_first, 0)):
            with self.subTest(policy=policy.__name__), tempfile.TemporaryDirectory() as root:
                replay = State(Store(f"{root}/service.db"))
                try:
                    replay.import_snapshot(self.state.export())
                    replay.scan("d2", {"day": 1, "packages": [
                        {"ecosystem": "plain", "package": "lib", "version": first[0]["version"]}]})
                    second = policy(replay, 1, 1)
                    total = expected + _loss(replay, 1, second)
                    self.assertEqual(total, expected)
                finally:
                    replay.close()
        self.assertLess(optimized_loss, baseline_loss)

    def test_horizon_skips_a_known_frozen_window(self):
        self.assertEqual(self.call("POST", "/freezes", "ops", {
            "deployment_id": "d2", "from": 1, "until": 6, "day": 0})[0], 201)
        self.assertEqual(list(_horizon_days(self.state, self.state.deployments["d2"], 0)),
                         list(range(7)))
        self.assertEqual(list(_horizon_days(self.state, self.state.deployments["d1"], 0)), [0])


if __name__ == "__main__":
    unittest.main()
