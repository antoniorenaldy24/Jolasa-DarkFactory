import json
import tempfile
import unittest
import uuid

from api import API
from dependency_optimizer import _loss
from errors import ApiError
from planner import exposure_weight, make_plan, starting_plan
from state import State
from storage import Store
from validation import inside


class DependencyOptimizationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 4,
                 "windows": list(range(7))},
                {"deployment_id": "d2", "team_id": "t1", "criticality": 2,
                 "windows": list(range(7))},
            ],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })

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
            body["requires"] = [{"package": dependency, "range": {
                "introduced": low, "fixed": high}} for dependency, low, high in requires]
        self.assertEqual(self.call("POST", "/releases", "feed", body)[0], 201)

    def advisory(self, advisory_id, package, fixed, severity):
        self.assertEqual(self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "package": package,
            "ranges": [{"introduced": "1.0.0", "fixed": fixed}],
            "severity": severity, "likelihood": 120, "day": 0,
        })[0], 201)

    def scan(self, deployment_id, packages, day=1):
        self.assertEqual(self.call("POST", f"/deployments/{deployment_id}/scans", "scanner", {
            "day": day, "packages": [{"package": package, "version": value}
                                     for package, value in packages],
        })[0], 200)

    def loss(self, upgrades, day=1):
        moved = {(row["deployment_id"], row["package"]): row["version"] for row in upgrades}
        total = 0
        for (deployment_id, advisory_id), exposure in self.state.exposures.items():
            advisory = self.state.advisories[advisory_id]
            target = moved.get((deployment_id, advisory["package"]), exposure["version"])
            if inside(target, advisory["ranges"], advisory["ecosystem"]):
                total += exposure_weight(self.state, exposure, day)
        return total

    def test_cascading_sets_close_combined_exposures_across_shared_budget(self):
        for library, clients in (("lib", ("app",)), ("base", ("tool",))):
            self.release(library, "1.0.0")
            self.release(library, "2.0.0")
            for client in clients:
                self.release(client, "1.0.0", [(library, "1.0.0", "2.0.0")])
                self.release(client, "1.1.0", [(library, "1.0.0", "2.0.0")])
                self.release(client, "1.2.0", [(library, "2.0.0", "3.0.0")])
        for row in (("APP1", "app", "1.1.0", 80), ("APP2", "app", "1.2.0", 40),
                    ("TOOL1", "tool", "1.1.0", 70), ("TOOL2", "tool", "1.2.0", 30),
                    ("LIB1", "lib", "2.0.0", 20), ("BASE1", "base", "2.0.0", 10)):
            self.advisory(*row)
        self.scan("d1", (("app", "1.0.0"), ("lib", "1.0.0")))
        self.scan("d2", (("tool", "1.0.0"), ("base", "1.0.0")))

        baseline = starting_plan(self.state, 1, 4)
        optimized = make_plan(self.state, 1, 4)
        self.assertEqual(self.loss(baseline), 320)
        self.assertEqual(self.loss(optimized), 0)
        self.assertEqual({(row["deployment_id"], row["package"], row["version"])
                          for row in optimized}, {
            ("d1", "app", "1.2.0"), ("d1", "lib", "2.0.0"),
            ("d2", "tool", "1.2.0"), ("d2", "base", "2.0.0"),
        })

    def test_coordinated_set_uses_target_closing_both_package_exposures(self):
        for value in ("1.0.0", "2.0.0", "2.1.0"):
            self.release("lib", value)
        self.release("app", "1.0.0", [("lib", "1.0.0", "2.0.0")])
        self.release("app", "1.1.0", [("lib", "2.0.0", "3.0.0")])
        self.advisory("ADV-APP", "app", "1.1.0", 90)
        self.advisory("ADV-LIB", "lib", "2.1.0", 80)
        self.assertEqual(self.call("POST", "/deployments/d1/changes", "ops",
                                   {"day": 0, "criticality": 5})[0], 200)
        self.scan("d1", (("app", "1.0.0"), ("lib", "1.0.0")), day=0)

        baseline = starting_plan(self.state, 0, 2)
        optimized = make_plan(self.state, 0, 2)
        self.assertEqual(self.loss(baseline, 0), 400)
        self.assertEqual(self.loss(optimized, 0), 0)
        self.assertEqual({(row["package"], row["version"]) for row in optimized},
                         {("app", "1.1.0"), ("lib", "2.1.0")})

        # Carry out three daily plans independently, as the quarter-loss benchmark does.
        for policy, first, expected in ((starting_plan, baseline, 400),
                                        (make_plan, optimized, 0)):
            with self.subTest(policy=policy.__name__), tempfile.TemporaryDirectory() as root:
                replay = State(Store(f"{root}/service.db"))
                try:
                    replay.import_snapshot(self.state.export())
                    upgrades = first
                    total = 0
                    for day in range(3):
                        if day:
                            upgrades = policy(replay, day, 2)
                        total += _loss(replay, day, upgrades)
                        if day < 2:
                            running = {(row["ecosystem"], row["package"]): row["version"]
                                       for row in replay.deployments["d1"]["packages"]}
                            running.update({(row["ecosystem"], row["package"]): row["version"]
                                            for row in upgrades})
                            replay.scan("d1", {"day": day + 1, "packages": [
                                {"ecosystem": ecosystem, "package": package, "version": value}
                                for (ecosystem, package), value in sorted(running.items())]})
                    self.assertEqual(total, expected)
                finally:
                    replay.close()

    def test_one_slot_dependency_workload_is_a_valid_three_day_tie(self):
        for value in ("1.0.0", "2.0.0", "2.1.0"):
            self.release("lib", value)
        self.release("app", "1.0.0", [("lib", "1.0.0", "2.0.0")])
        self.release("app", "1.1.0", [("lib", "2.0.0", "3.0.0")])
        self.advisory("ADV-APP", "app", "1.1.0", 90)
        self.advisory("ADV-LIB", "lib", "2.1.0", 80)
        self.assertEqual(self.call("POST", "/deployments/d1/changes", "ops",
                                   {"day": 0, "criticality": 5})[0], 200)
        self.scan("d1", (("app", "1.0.0"), ("lib", "1.0.0")), day=0)

        for policy in (starting_plan, make_plan):
            with self.subTest(policy=policy.__name__):
                total = 0
                for day in range(3):
                    upgrades = policy(self.state, day, 1)
                    self.assertEqual(upgrades, [])
                    total += _loss(self.state, day, upgrades)
                self.assertEqual(total, 2550)

    def test_search_prefers_two_smaller_gains_over_one_crowding_set(self):
        self.assertEqual(self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [
                {"deployment_id": deployment_id, "team_id": "t1", "criticality": 1,
                 "windows": list(range(7))} for deployment_id in ("d1", "d2", "d3")
            ],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })[0], 204)
        for value in ("1.0.0", "2.0.0"):
            self.release("lib", value)
            self.release("b", value)
            self.release("c", value)
        self.release("app", "1.0.0", [("lib", None, "2.0.0")])
        self.release("app", "2.0.0", [("lib", "2.0.0", None)])
        self.advisory("A", "lib", "2.0.0", 100)
        self.advisory("B", "b", "2.0.0", 60)
        self.advisory("C", "c", "2.0.0", 60)
        self.scan("d1", (("app", "1.0.0"), ("lib", "1.0.0")))
        self.scan("d2", (("b", "1.0.0"),))
        self.scan("d3", (("c", "1.0.0"),))

        baseline = starting_plan(self.state, 1, 2)
        optimized = make_plan(self.state, 1, 2)
        from dependency_optimizer import _candidates, _greedy_selection
        from dependency_planner import _entries
        candidates = _candidates(self.state, 2, _entries(self.state, 1))
        greedy = _greedy_selection(self.state, 1, 2, candidates)
        self.assertEqual(self.loss(greedy), 120)
        self.assertEqual(self.loss(baseline), 100)
        self.assertEqual(self.loss(optimized), 100)
        self.assertEqual({(row["deployment_id"], row["package"], row["version"])
                          for row in optimized},
                         {("d2", "b", "2.0.0"), ("d3", "c", "2.0.0")})
    def test_alternative_target_avoids_opening_another_advisory(self):
        for value in ("1.0.0", "2.0.0", "3.0.0"):
            self.release("lib", value)
        self.release("app", "1.0.0", [("dep", "1.0.0", "2.0.0")])
        self.advisory("A", "lib", "2.0.0", 80)
        self.assertEqual(self.call("POST", "/advisories", "feed", {
            "advisory_id": "B", "package": "lib",
            "ranges": [{"introduced": "2.0.0", "fixed": "3.0.0"}],
            "severity": 90, "likelihood": 120, "day": 0,
        })[0], 201)
        self.scan("d1", (("lib", "1.0.0"),))

        from dependency_optimizer import _loss
        baseline = starting_plan(self.state, 1, 1)
        optimized = make_plan(self.state, 1, 1)
        self.assertEqual([row["version"] for row in baseline], ["2.0.0"])
        self.assertEqual(_loss(self.state, 1, baseline), 360)
        self.assertEqual([row["version"] for row in optimized], ["3.0.0"])
        self.assertEqual(_loss(self.state, 1, optimized), 0)


if __name__ == "__main__":
    unittest.main()
