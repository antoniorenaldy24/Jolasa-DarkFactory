import copy
import hashlib
import json
import tempfile
import unittest
import uuid

from api import API
from dependencies import deployment_requirements, release_requirements, requirement_holds
from errors import ApiError
from state import State
from storage import Store

MISSING = object()


class RequirementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = f"{self.temp.name}/service.db"
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.tokens = {name: uuid.uuid4().hex for name in ("feed", "scanner", "ops", "team")}
        self.call("POST", "/_test/reset", body={
            "teams": [{"team_id": "t1", "token": self.tokens["team"]}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                             "windows": list(range(7))}],
            "feed_token": self.tokens["feed"], "scanner_token": self.tokens["scanner"],
            "ops_token": self.tokens["ops"],
        })

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()

    def call(self, method, path, role=None, body=None, key=None):
        headers = {"Idempotency-Key": key or uuid.uuid4().hex}
        if role is not None:
            headers["Authorization"] = f"Bearer {self.tokens[role]}"
        raw = b"" if body is None else json.dumps(body).encode()
        try:
            return self.api.dispatch(method, path, headers, raw)
        except ApiError as error:
            return error.status, error.body()

    def release(self, package="app", version="1.0.0", ecosystem="wren", requires=MISSING,
                day=0, key=None):
        body = {"ecosystem": ecosystem, "package": package, "version": version, "day": day}
        if requires is not MISSING:
            body["requires"] = requires
        return self.call("POST", "/releases", "feed", body, key=key), body

    def scan(self, packages, day=0):
        return self.call("POST", "/deployments/d1/scans", "scanner",
                         {"day": day, "packages": packages})

    def advisory(self, advisory_id, package):
        return self.call("POST", "/advisories", "feed", {
            "advisory_id": advisory_id, "ecosystem": "wren", "package": package,
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 75, "likelihood": 120, "day": 0,
        })

    def exposure(self, advisory_id):
        status, answer = self.call("GET", "/exposures", "ops")
        self.assertEqual(status, 200)
        return next(row for row in answer["exposures"] if row["advisory_id"] == advisory_id)

    def test_release_shapes_replay_restart_and_transfer(self):
        (status, answer), _ = self.release()
        expected = {"ecosystem": "wren", "package": "app", "version": "1.0.0", "day": 0,
                    "requires": []}
        self.assertEqual((status, answer), (201, {"release": expected}))
        (status, answer), _ = self.release(version="1.1.0", requires=[])
        self.assertEqual((status, answer["release"]["requires"]), (201, []))
        wanted = [{"package": "libz", "range": {"introduced": "1.2.0", "fixed": "2.0.0"}},
                  {"package": "unreleased", "range": {"introduced": None, "fixed": None}}]
        key = uuid.uuid4().hex
        (status, answer), body = self.release(version="2.1.0", requires=wanted, day=3, key=key)
        self.assertEqual(status, 201)
        self.assertEqual(answer["release"], {**body, "requires": wanted})
        self.assertEqual(self.call("POST", "/releases", "feed", body, key=key),
                         (status, answer))
        (duplicate, error), _ = self.release(version="2.1.0+build", requires=wanted, day=3)
        self.assertEqual((duplicate, error["error"]["code"]), (409, "already_released"))

        self.state.close()
        self.state = State(Store(self.path))
        self.api = API(self.state)
        self.assertEqual(self.state.release_for("wren", "app", "2.1.0")["requires"], wanted)
        self.assertEqual(self.call("POST", "/releases", "feed", body, key=key), (status, answer))
        document = self.call("GET", "/_test/export")[1]
        self.assertTrue(all("requires" in row for row in document["state"]["releases"]))
        self.assertEqual(self.call("POST", "/_test/import", body=document), (204, None))
        self.assertEqual(self.call("GET", "/_test/export"), (200, document))

        stage2 = copy.deepcopy(document)
        for row in stage2["state"]["releases"]:
            row.pop("requires")
        encoded = json.dumps(stage2["state"], sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False).encode()
        stage2["digest"] = hashlib.sha256(encoded).hexdigest()
        self.assertEqual(self.call("POST", "/_test/import", body=stage2), (204, None))
        imported = self.call("GET", "/_test/export")[1]
        self.assertTrue(all(row["requires"] == [] for row in imported["state"]["releases"]))
        self.assertEqual(self.call("POST", "/releases", "feed", body, key=key), (status, answer))

    def test_requirement_validation_and_limit(self):
        open_range = {"introduced": None, "fixed": None}
        valid = {"package": "libz", "range": open_range}
        cases = [
            None, {}, "libz", [None],
            [{"package": f"dep{i}", "range": open_range} for i in range(11)],
            [{"package": "app", "range": open_range}],
            [valid, valid],
            [{"ecosystem": "plain", **valid}],
            [{"range": open_range}], [{"package": "libz"}],
            [{"package": "libz", "range": open_range, "extra": True}],
            [{"package": "Libz", "range": open_range}],
            [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "1.0.0"}}],
            [{"package": "libz", "range": {"introduced": "1.0.0+one",
                                            "fixed": "1.0.0+two"}}],
            [{"package": "libz", "range": {"introduced": "1.0", "fixed": None}}],
            [{"package": "libz", "range": {"introduced": None}}],
        ]
        for wanted in cases:
            with self.subTest(requires=wanted):
                (status, answer), _ = self.release(requires=wanted)
                self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        self.assertEqual((self.state.high_day, self.state.releases), (0, {}))
        wanted = [{"package": f"dep{i}", "range": open_range} for i in range(10)]
        (status, answer), _ = self.release(requires=wanted)
        self.assertEqual((status, len(answer["release"]["requires"])), (201, 10))

    def test_ranges_use_the_release_ecosystem_order(self):
        wanted = [{"package": "libz", "range": {"introduced": "1.0.0-alpha.beta",
                                                "fixed": "1.0.0-alpha.1"}}]
        (status, _), _ = self.release(requires=wanted)
        self.assertEqual(status, 201)
        (status, answer), _ = self.release(
            version="2.0.0", requires=[{"package": "libz", "range": {
                "introduced": "1.0.0-alpha.1", "fixed": "1.0.0-alpha.beta"}}])
        self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))
        (status, answer), _ = self.release(
            ecosystem="heron", version="2.0", requires=[{"package": "libz", "range": {
                "introduced": "2.0rc01", "fixed": None}}])
        self.assertEqual((status, answer["error"]["code"]), (422, "validation_failed"))

    def test_installed_release_determines_whether_requirements_hold(self):
        for version in ("0.9.0", "1.0.0", "1.5.0", "2.0.0", "2.5.0", "3.0.0"):
            (status, _), _ = self.release(package="libz", version=version)
            self.assertEqual(status, 201)
        ranges = {"1.0.0": ("1.0.0", "2.0.0"), "2.0.0": ("2.0.0", "3.0.0")}
        for version, (introduced, fixed) in ranges.items():
            wanted = [{"package": "libz", "range": {"introduced": introduced, "fixed": fixed}}]
            (status, _), _ = self.release(version=version, requires=wanted)
            self.assertEqual(status, 201)
        app = {"ecosystem": "wren", "package": "app", "version": "1.0.0"}
        self.assertEqual(self.scan([app])[0], 200)
        deployment = self.state.deployments["d1"]
        requirement = release_requirements(self.state, app)[0]
        self.assertFalse(requirement_holds(deployment, "wren", requirement))
        for version, expected in (("0.9.0", False), ("1.0.0", True), ("1.5.0", True),
                                  ("2.0.0", False), ("2.5.0", False), ("3.0.0", False)):
            with self.subTest(version=version):
                libz = {"ecosystem": "wren", "package": "libz", "version": version}
                self.assertEqual(self.scan([app, libz])[0], 200)
                rows = deployment_requirements(self.state, self.state.deployments["d1"])
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][2], expected)

        app2 = {**app, "version": "2.0.0"}
        libz = {"ecosystem": "wren", "package": "libz", "version": "2.5.0"}
        self.assertEqual(self.scan([app2, libz])[0], 200)
        changed = release_requirements(self.state, app2)[0]
        self.assertEqual(changed["range"], {"introduced": "2.0.0", "fixed": "3.0.0"})
        self.assertTrue(requirement_holds(self.state.deployments["d1"], "wren", changed))
        self.assertEqual(self.scan([app2, {**libz, "version": "3.0.0"}])[0], 200)
        self.assertFalse(requirement_holds(self.state.deployments["d1"], "wren", changed))

    def test_via_chains_branches_cycles_and_top_level_exposures(self):
        graph = {
            "api": ["middle"], "middle": ["libz"], "worker": ["middle", "libz"],
            "solo": ["libz"], "orphan": [], "libz": [], "alone": [],
            "loop": ["cycle"], "cycle": ["loop"],
        }
        open_range = {"introduced": None, "fixed": None}
        for package, dependencies in graph.items():
            requires = [{"package": name, "range": open_range} for name in dependencies]
            (status, _), _ = self.release(package=package, requires=requires)
            self.assertEqual(status, 201)
        packages = [{"ecosystem": "wren", "package": package, "version": "1.0.0"}
                    for package in graph]
        self.assertEqual(self.scan(packages)[0], 200)
        for advisory_id, package in (("A1", "libz"), ("A2", "alone"), ("A3", "cycle")):
            self.assertEqual(self.advisory(advisory_id, package)[0], 201)

        self.assertEqual(self.exposure("A1"), {
            "deployment_id": "d1", "advisory_id": "A1", "ecosystem": "wren",
            "package": "libz", "version": "1.0.0", "via": ["api", "solo", "worker"],
            "opened_day": 0, "fix_by": 30, "exploited": False, "overdue": False,
            "accepted_until": None,
        })
        self.assertEqual(self.exposure("A2")["via"], ["alone"])
        self.assertEqual(self.exposure("A3")["via"], [])

    def test_via_reachable_cycle_and_installed_release_change(self):
        open_range = {"introduced": None, "fixed": None}
        graph = {"root": ["a"], "a": ["b"], "b": ["a"], "libz": []}
        for package, dependencies in graph.items():
            requires = [{"package": name, "range": open_range} for name in dependencies]
            (status, _), _ = self.release(package=package, requires=requires)
            self.assertEqual(status, 201)
        (status, _), _ = self.release(package="root", version="2.0.0")
        self.assertEqual(status, 201)
        packages = [{"ecosystem": "wren", "package": package, "version": "1.0.0"}
                    for package in graph]
        self.assertEqual(self.scan(packages)[0], 200)
        for advisory_id, package in (("A1", "b"), ("A2", "libz")):
            self.assertEqual(self.advisory(advisory_id, package)[0], 201)
        self.assertEqual(self.exposure("A1")["via"], ["root"])
        self.assertEqual(self.exposure("A2")["via"], ["libz"])

        moved = [{"ecosystem": "wren", "package": "root", "version": "2.0.0"},
                 *packages[1:]]
        self.assertEqual(self.scan(moved, day=1)[0], 200)
        self.assertEqual(self.exposure("A1")["via"], [])
        self.assertEqual(self.exposure("A2")["via"], ["libz"])


if __name__ == "__main__":
    unittest.main()
