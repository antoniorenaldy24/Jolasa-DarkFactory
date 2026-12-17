import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def ikey():
    return {"Idempotency-Key": "k-" + uuid.uuid4().hex}


def post(http, base_url, path, token, body):
    headers = auth(token)
    headers.update(ikey())
    return http.post(base_url + path, json=body, headers=headers)


def get(http, base_url, path, token):
    return http.get(base_url + path, headers=auth(token))


def vparse(v):
    return tuple(int(x) for x in v.split("."))


def in_range(r, v):
    intro = r["introduced"]
    fixed = r["fixed"]
    if intro is not None and v < vparse(intro):
        return False
    if fixed is not None and v >= vparse(fixed):
        return False
    return True


def outside_all(ranges, v):
    return not any(in_range(r, v) for r in ranges)


def offset_for(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def run_policy(scenario):
    deps = {}
    for d in scenario["deployments"]:
        deps[d["deployment_id"]] = {
            "criticality": d["criticality"],
            "windows": list(d["windows"]),
            "installed": {},
        }
    releases = {}
    advisories = {}
    open_exp = {}
    days = list(scenario["days"])

    def refresh(day):
        for dep_id, dep in deps.items():
            for aid, adv in advisories.items():
                if adv["published_day"] > day:
                    continue
                ver = dep["installed"].get(adv["package"])
                key = (dep_id, aid)
                exposed = ver is not None and any(in_range(r, vparse(ver)) for r in adv["ranges"])
                if exposed and key not in open_exp:
                    open_exp[key] = {
                        "opened_day": day,
                        "fix_by": day + offset_for(adv["severity"]),
                    }
                elif not exposed and key in open_exp:
                    del open_exp[key]

    def weight(dep_id, aid, day):
        dep = deps[dep_id]
        adv = advisories[aid]
        w = dep["criticality"] * adv["severity"]
        if adv["exploited_day"] is not None and adv["exploited_day"] <= day:
            w *= 10
        if day > open_exp[(dep_id, aid)]["fix_by"]:
            w *= 5
        return w

    def slots_for(day):
        s = scenario["slots"]
        if isinstance(s, dict):
            return s[day]
        return s

    total = 0
    for day in days:
        for rel in scenario.get("releases", []):
            if rel.get("day", 0) == day:
                releases.setdefault(rel["package"], []).append(
                    (vparse(rel["version"]), rel["version"], rel.get("day", 0)))
        for adv in scenario.get("advisories", []):
            if adv.get("day", 0) == day:
                advisories[adv["advisory_id"]] = {
                    "package": adv["package"],
                    "ranges": adv["ranges"],
                    "severity": adv["severity"],
                    "published_day": day,
                    "exploited_day": None,
                }
                refresh(day)
        for ev in scenario.get("events", []):
            if ev["day"] != day:
                continue
            kind = ev["kind"]
            if kind == "exploit":
                advisories[ev["advisory_id"]]["exploited_day"] = day
            elif kind == "change":
                if "criticality" in ev:
                    deps[ev["deployment_id"]]["criticality"] = ev["criticality"]
                if "windows" in ev:
                    deps[ev["deployment_id"]]["windows"] = list(ev["windows"])
            elif kind == "scan":
                deps[ev["deployment_id"]]["installed"] = {
                    p: v for p, v in ev["packages"]}
                refresh(day)

        candidates = []
        for (dep_id, aid), info in open_exp.items():
            dep = deps[dep_id]
            adv = advisories[aid]
            if day % 7 not in dep["windows"]:
                continue
            installed = dep["installed"].get(adv["package"])
            if installed is None:
                continue
            inst_v = vparse(installed)
            closing = [
                (vt, vs) for (vt, vs, rday) in releases.get(adv["package"], [])
                if rday <= day and vt > inst_v and outside_all(adv["ranges"], vt)
            ]
            if not closing:
                continue
            candidates.append((weight(dep_id, aid, day), dep_id, aid, adv, closing))
        candidates.sort(key=lambda c: (-c[0], c[1], c[2]))

        plan = []
        used = set()
        slots = slots_for(day)
        for w, dep_id, aid, adv, closing in candidates:
            if len(plan) >= slots:
                break
            pkg = adv["package"]
            if (dep_id, pkg) in used:
                continue
            target = min(closing, key=lambda c: c[0])[1]
            plan.append({"deployment_id": dep_id, "package": pkg, "version": target})
            used.add((dep_id, pkg))

        for u in plan:
            deps[u["deployment_id"]]["installed"][u["package"]] = u["version"]
        refresh(day)
        total += sum(weight(dep_id, aid, day) for (dep_id, aid) in open_exp)
    return total


def run_service(http, base_url, scenario):
    teams = scenario.get("teams", [{"team_id": "t1", "token": "team-1"}])
    dep_ids = [d["deployment_id"] for d in scenario["deployments"]]
    dep_team = {}
    used_teams = {t["team_id"] for t in teams}
    for d in scenario["deployments"]:
        if d["team_id"] not in used_teams:
            teams.append({"team_id": d["team_id"], "token": d["team_id"] + "-tok"})
            used_teams.add(d["team_id"])
        dep_team[d["deployment_id"]] = d["team_id"]
    body = {
        "teams": teams,
        "deployments": [
            {"deployment_id": d["deployment_id"], "team_id": d["team_id"],
             "criticality": d["criticality"], "windows": list(d["windows"])}
            for d in scenario["deployments"]
        ],
        "feed_token": "feed-1", "scanner_token": "scan-1", "ops_token": "ops-1",
    }
    r = http.post(base_url + "/_test/reset", json=body, timeout=10)
    assert r.status_code == 204

    deps = {}
    for d in scenario["deployments"]:
        deps[d["deployment_id"]] = {
            "criticality": d["criticality"],
            "windows": list(d["windows"]),
        }
    installed = {dep: {} for dep in dep_ids}
    released = {}
    daily_losses = []

    def slots_for(day):
        s = scenario["slots"]
        if isinstance(s, dict):
            return s[day]
        return s

    for day in list(scenario["days"]):
        for rel in scenario.get("releases", []):
            if rel.get("day", 0) == day:
                r = post(http, base_url, "/releases", "feed-1", {
                    "package": rel["package"], "version": rel["version"], "day": day})
                assert r.status_code == 201
                released.setdefault(rel["package"], set()).add(rel["version"])
        for adv in scenario.get("advisories", []):
            if adv.get("day", 0) == day:
                r = post(http, base_url, "/advisories", "feed-1", {
                    "advisory_id": adv["advisory_id"], "package": adv["package"],
                    "ranges": adv["ranges"], "severity": adv["severity"],
                    "likelihood": 10, "day": day})
                assert r.status_code == 201
        for ev in scenario.get("events", []):
            if ev["day"] != day:
                continue
            kind = ev["kind"]
            if kind == "exploit":
                r = post(http, base_url, f"/advisories/{ev['advisory_id']}/exploited",
                         "feed-1", {"day": day})
                assert r.status_code == 200
            elif kind == "change":
                change = {"day": day}
                if "criticality" in ev:
                    change["criticality"] = ev["criticality"]
                if "windows" in ev:
                    change["windows"] = list(ev["windows"])
                r = post(http, base_url, f"/deployments/{ev['deployment_id']}/changes",
                         "ops-1", change)
                assert r.status_code == 200
                if "criticality" in ev:
                    deps[ev["deployment_id"]]["criticality"] = ev["criticality"]
                if "windows" in ev:
                    deps[ev["deployment_id"]]["windows"] = list(ev["windows"])
            elif kind == "scan":
                r = post(http, base_url, f"/deployments/{ev['deployment_id']}/scans", "scan-1", {
                    "day": day,
                    "packages": [{"package": p, "version": v} for p, v in ev["packages"]]})
                assert r.status_code == 200
                installed[ev["deployment_id"]] = {p: v for p, v in ev["packages"]}

        slots = slots_for(day)
        r = post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots})
        assert r.status_code == 201
        plan = r.json()["plan"]
        assert plan["day"] == day
        assert plan["slots"] == slots
        ups = plan["upgrades"]
        assert len(ups) <= slots
        seen = set()
        for u in ups:
            dep_id = u["deployment_id"]
            pkg = u["package"]
            ver = u["version"]
            assert dep_id in deps
            assert day % 7 in deps[dep_id]["windows"]
            assert pkg in installed[dep_id]
            assert ver in released.get(pkg, set())
            assert vparse(ver) > vparse(installed[dep_id][pkg])
            assert (dep_id, pkg) not in seen
            seen.add((dep_id, pkg))

        by_dep = {}
        for u in ups:
            installed[u["deployment_id"]][u["package"]] = u["version"]
            by_dep.setdefault(u["deployment_id"], []).append(u)
        for dep_id, dep_ups in by_dep.items():
            pkgs = sorted(installed[dep_id].items())
            r = post(http, base_url, f"/deployments/{dep_id}/scans", "scan-1", {
                "day": day,
                "packages": [{"package": p, "version": v} for p, v in pkgs]})
            assert r.status_code == 200

        s = get(http, base_url, "/summary", "ops-1")
        assert s.status_code == 200
        sj = s.json()
        assert sj["day"] == day
        daily_losses.append(sj["risk"])
    return sum(daily_losses), daily_losses


def scenario_two_advisories():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 5,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "releases": [
            {"package": "libz", "version": "1.0.0", "day": 0},
            {"package": "libz", "version": "2.0.0", "day": 0},
            {"package": "libz", "version": "3.0.0", "day": 0},
        ],
        "advisories": [
            {"advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
             "severity": 100, "day": 0},
            {"advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
             "severity": 90, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("libz", "1.0.0")]},
        ],
        "days": [0, 1, 2, 3],
        "slots": 1,
    }


def scenario_slots_contention():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 4,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t1", "criticality": 5,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "releases": [
            {"package": "libz", "version": "1.0.0", "day": 0},
            {"package": "libz", "version": "2.0.0", "day": 0},
            {"package": "libz", "version": "3.0.0", "day": 0},
            {"package": "other", "version": "1.0.0", "day": 0},
            {"package": "other", "version": "2.0.0", "day": 0},
        ],
        "advisories": [
            {"advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
             "severity": 100, "day": 0},
            {"advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
             "severity": 90, "day": 0},
            {"advisory_id": "B1", "package": "other",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
             "severity": 100, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("libz", "1.0.0")]},
            {"day": 0, "kind": "scan", "deployment_id": "d2",
             "packages": [("other", "1.0.0")]},
        ],
        "days": [0, 1, 2],
        "slots": 1,
    }


def scenario_nested_three():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 5,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "releases": [
            {"package": "libz", "version": "1.0.0", "day": 0},
            {"package": "libz", "version": "2.0.0", "day": 0},
            {"package": "libz", "version": "3.0.0", "day": 0},
            {"package": "libz", "version": "4.0.0", "day": 0},
        ],
        "advisories": [
            {"advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
             "severity": 100, "day": 0},
            {"advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
             "severity": 95, "day": 0},
            {"advisory_id": "A3", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "4.0.0"}],
             "severity": 90, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("libz", "1.0.0")]},
        ],
        "days": [0, 1, 2, 3],
        "slots": 1,
    }


def scenario_upgrade_opens_exposure():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 5,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "releases": [
            {"package": "libz", "version": "1.0.0", "day": 0},
            {"package": "libz", "version": "2.0.0", "day": 0},
            {"package": "libz", "version": "3.0.0", "day": 0},
        ],
        "advisories": [
            {"advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
             "severity": 100, "day": 0},
            {"advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "2.0.0", "fixed": "3.0.0"}],
             "severity": 95, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("libz", "1.0.0")]},
        ],
        "days": [0, 1, 2],
        "slots": 1,
    }


@pytest.mark.req("REQ-45")
def test_req45_planner_beats_starting_policy_on_quarter_loss(http, base_url):
    scenarios = [
        ("two_advisories", scenario_two_advisories()),
        ("slots_contention", scenario_slots_contention()),
        ("nested_three", scenario_nested_three()),
        ("upgrade_opens_exposure", scenario_upgrade_opens_exposure()),
    ]
    for name, scenario in scenarios:
        policy_loss = run_policy(scenario)
        service_loss, daily = run_service(http, base_url, scenario)
        assert policy_loss > 0, name
        assert service_loss >= 0, name
        assert sum(daily) == service_loss, name
        assert service_loss < policy_loss, (name, service_loss, policy_loss, daily)


def _sla_headers(token):
    return {"Authorization": f"Bearer {token}"}


def _sla_post(http, base_url, path, token, body, key, timeout=5):
    headers = _sla_headers(token)
    headers["Idempotency-Key"] = key
    return http.post(base_url + path, json=body, headers=headers, timeout=timeout)


def _sla_get(http, base_url, path, token, timeout=5):
    return http.get(base_url + path, headers=_sla_headers(token), timeout=timeout)


def _parallel(tasks, workers=50):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(task) for task in tasks]
        return [future.result() for future in futures]


def _run_concurrent_fixture(concurrent, tasks, workers=50):
    if concurrent is not None:
        map_fn = getattr(concurrent, "map", None)
        if callable(map_fn):
            try:
                out = list(map_fn(lambda task: task(), tasks))
                if len(out) == len(tasks):
                    return out
            except AssertionError:
                raise
            except Exception:
                pass
        submit_fn = getattr(concurrent, "submit", None)
        if callable(submit_fn):
            try:
                futures = [submit_fn(task) for task in tasks]
                out = [future.result() for future in futures]
                if len(out) == len(tasks):
                    return out
            except AssertionError:
                raise
            except Exception:
                pass
        if callable(concurrent):
            variants = [
                lambda: concurrent(tasks),
                lambda: concurrent(tasks, workers),
                lambda: concurrent(lambda i=0: tasks[i](), len(tasks)),
                lambda: concurrent(lambda i=0: tasks[i](), workers),
            ]
            for call in variants:
                try:
                    out = call()
                except AssertionError:
                    raise
                except Exception:
                    continue
                try:
                    out = list(out)
                except TypeError:
                    continue
                if len(out) == len(tasks):
                    return out
    return _parallel(tasks, workers)


def _invoke_assert_sla(assert_sla, durations, limit, probe):
    if assert_sla is not None and callable(assert_sla):
        attempts = [
            lambda: assert_sla(durations, limit),
            lambda: assert_sla(durations, limit=limit),
            lambda: assert_sla(durations),
            lambda: assert_sla(probe, limit),
            lambda: assert_sla(probe, limit=limit),
            lambda: assert_sla(probe),
            lambda: assert_sla(),
        ]
        for call in attempts:
            try:
                call()
                break
            except AssertionError:
                raise
            except Exception:
                continue
    assert durations
    assert max(durations) <= limit


def _sla_seed(http, base_url):
    teams = [{"team_id": f"t{i:02d}", "token": f"team-{i:02d}"} for i in range(20)]
    deployments = [
        {
            "deployment_id": f"d{i:03d}",
            "team_id": teams[i % len(teams)]["team_id"],
            "criticality": (i % 5) + 1,
            "windows": [0, 1, 2, 3, 4, 5, 6],
        }
        for i in range(300)
    ]
    reset_body = {
        "teams": teams,
        "deployments": deployments,
        "feed_token": "feed-sla",
        "scanner_token": "scan-sla",
        "ops_token": "ops-sla",
    }
    resp = http.post(base_url + "/_test/reset", json=reset_body, timeout=10)
    assert resp.status_code == 204

    release_tasks = []
    for p in range(100):
        package = f"pkg-{p:03d}"
        for v in range(1, 31):
            body = {"package": package, "version": f"1.0.{v}", "day": 0}
            key = f"sla-rel-{p}-{v}"
            release_tasks.append(
                lambda b=body, k=key: _sla_post(
                    http, base_url, "/releases", "feed-sla", b, k
                )
            )
    for result in _parallel(release_tasks):
        assert result.status_code == 201

    advisory_tasks = []
    severities = [100, 90, 80, 60, 30, 10]
    for p in range(100):
        package = f"pkg-{p:03d}"
        for a in range(6):
            body = {
                "advisory_id": f"A{p:03d}-{a}",
                "package": package,
                "ranges": [{"introduced": "1.0.1", "fixed": "1.0.30"}],
                "severity": severities[a],
                "likelihood": 100,
                "day": 0,
            }
            key = f"sla-adv-{p}-{a}"
            advisory_tasks.append(
                lambda b=body, k=key: _sla_post(
                    http, base_url, "/advisories", "feed-sla", b, k
                )
            )
    for result in _parallel(advisory_tasks):
        assert result.status_code == 201

    dep_packages = {}
    scan_tasks = []
    for i in range(300):
        dep_id = f"d{i:03d}"
        version = "1.0.1" if i < 10 else "1.0.30"
        packages = [
            {"package": f"pkg-{(i * 30 + j) % 100:03d}", "version": version}
            for j in range(30)
        ]
        dep_packages[dep_id] = packages
        body = {"day": 0, "packages": packages}
        key = f"sla-scan-{i}"
        scan_tasks.append(
            lambda d=dep_id, b=body, k=key: _sla_post(
                http, base_url, f"/deployments/{d}/scans", "scan-sla", b, k
            )
        )
    for result in _parallel(scan_tasks):
        assert result.status_code == 200

    raise_body = {"day": 180, "packages": dep_packages["d000"]}
    raised = _sla_post(
        http, base_url, "/deployments/d000/scans", "scan-sla", raise_body, "sla-day-180", timeout=10
    )
    assert raised.status_code == 200
    return dep_packages


@pytest.mark.req("REQ-45")
@pytest.mark.sla
def test_sla_spec_scale_concurrent_reads_and_writes(
    http, base_url, request_limit, concurrent
):
    dep_packages = _sla_seed(http, base_url)

    try:
        limit = float(request_limit)
    except (TypeError, ValueError):
        limit = 1.0

    tasks = []
    for i in range(25):
        if i % 2 == 0:
            path = "/exposures?limit=500"
        else:
            path = "/summary"

        def read(path=path):
            start = time.perf_counter()
            resp = _sla_get(http, base_url, path, "ops-sla", timeout=10)
            return (time.perf_counter() - start, resp, "read", path)

        dep_id = f"d{i:03d}"
        body = {"day": 180, "packages": dep_packages[dep_id]}
        key = f"sla-live-scan-{i}"

        def write(dep_id=dep_id, body=body, key=key):
            start = time.perf_counter()
            resp = _sla_post(
                http,
                base_url,
                f"/deployments/{dep_id}/scans",
                "scan-sla",
                body,
                key,
                timeout=10,
            )
            return (time.perf_counter() - start, resp, "write", dep_id)

        tasks.append(read)
        tasks.append(write)

    results = _run_concurrent_fixture(concurrent, tasks, workers=50)
    assert len(results) == 50
    durations = []
    for elapsed, resp, kind, target in results:
        assert resp.status_code == 200, (kind, target, resp.status_code)
        assert elapsed <= limit, (kind, target, elapsed, limit)
        if kind == "read":
            payload = resp.json()
            if target.startswith("/summary"):
                assert payload["day"] == 180
            else:
                assert "exposures" in payload and "has_more" in payload
        durations.append(elapsed)

    def probe():
        start = time.perf_counter()
        resp = _sla_get(http, base_url, "/summary", "ops-sla", timeout=10)
        elapsed = time.perf_counter() - start
        assert resp.status_code == 200
        return elapsed

    _invoke_assert_sla(None, durations, limit, probe)
