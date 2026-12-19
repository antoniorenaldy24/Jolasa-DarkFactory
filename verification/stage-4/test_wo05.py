import itertools
import uuid

import pytest


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def ikey():
    return {"Idempotency-Key": "k-" + uuid.uuid4().hex}


def post(http, base_url, path, token, body, key=None, timeout=None):
    headers = {}
    if token is not None:
        headers.update(auth(token))
    headers.update(ikey() if key is None else {"Idempotency-Key": key})
    kwargs = {"json": body, "headers": headers}
    if timeout is not None:
        kwargs["timeout"] = timeout
    return http.post(base_url + path, **kwargs)


def get(http, base_url, path, token, params=None):
    headers = auth(token) if token is not None else {}
    return http.get(base_url + path, headers=headers, params=params)


def reset(http, base_url, body):
    return http.post(base_url + "/_test/reset", json=body, timeout=10)


def release(http, base_url, pkg, version, requires=None, ecosystem="plain"):
    body = {"package": pkg, "version": version, "day": 0, "ecosystem": ecosystem}
    if requires is not None:
        body["requires"] = [{"package": p, "range": rng} for p, rng in requires]
    return post(http, base_url, "/releases", "feed-1", body)


def advisory(http, base_url, aid, pkg, ranges, severity=50, ecosystem="plain"):
    return post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": aid, "ecosystem": ecosystem, "package": pkg,
        "ranges": ranges, "severity": severity, "likelihood": 0, "day": 0,
    })


def scan(http, base_url, dep, day, packages):
    entries = [{"ecosystem": e, "package": p, "version": v} for e, p, v in packages]
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1",
                {"day": day, "packages": entries})


def plan(http, base_url, day, slots):
    return post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots})


def accept(http, base_url, body):
    return post(http, base_url, "/acceptances", "ops-1", body)


def _vt(v):
    return tuple(int(x) for x in v.split("."))


def _inside(v, rng):
    if v is None:
        return False
    intro, fixed = rng.get("introduced"), rng.get("fixed")
    if intro is not None and _vt(v) < _vt(intro):
        return False
    if fixed is not None and _vt(v) >= _vt(fixed):
        return False
    return True


def _covered(v, ranges):
    return any(_inside(v, r) for r in ranges)


def _reset_body(spec):
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [
            {"deployment_id": dep, "team_id": "t1",
             "criticality": d["criticality"], "windows": d["windows"]}
            for dep, d in spec["deployments"].items()
        ],
        "feed_token": "feed-1", "scanner_token": "scan-1", "ops_token": "ops-1",
    }


def _apply_feed(http, base_url, spec):
    statuses = []
    for pkg, versions in spec["releases"].items():
        for v in versions:
            r = release(http, base_url, pkg, v, spec["requires"].get((pkg, v)))
            statuses.append(r.status_code)
    for aid, adv in spec["advisories"].items():
        r = advisory(http, base_url, aid, adv["package"], adv["ranges"],
                     severity=adv["severity"])
        statuses.append(r.status_code)
    return statuses


def _accepted(spec, day, dep, aid):
    return any(a["deployment_id"] == dep and a["advisory_id"] == aid
               and a["from"] <= day <= a["until"] for a in spec.get("acceptances", []))


def _truth_loss(spec, running, day):
    total = 0
    for dep, pkgs in running.items():
        crit = spec["deployments"][dep]["criticality"]
        for aid, adv in spec["advisories"].items():
            v = pkgs.get(adv["package"])
            if v is not None and _covered(v, adv["ranges"]) and \
                    not _accepted(spec, day, dep, aid):
                total += crit * adv["severity"]
    return total


def _rule3_ok(spec, running_by_dep, upgrades):
    by_dep = {}
    for u in upgrades:
        by_dep.setdefault(u["deployment_id"], {})[u["package"]] = u["version"]
    for dep, moved_versions in by_dep.items():
        running = dict(running_by_dep[dep])
        running.update(moved_versions)
        moved = set(moved_versions)
        for pkg, v in running.items():
            for dpkg, rng in spec["requires"].get((pkg, v), []):
                if (pkg in moved or dpkg in moved) and \
                        not _inside(running.get(dpkg), rng):
                    return False
    return True


def _plan_errors(spec, running_by_dep, day, slots, upgrades):
    errors = []
    if len(upgrades) > slots:
        errors.append(f"too many upgrades {len(upgrades)} > {slots}")
    seen = set()
    for u in upgrades:
        dep = u.get("deployment_id")
        pkg = u.get("package")
        ver = u.get("version")
        if dep not in spec["deployments"]:
            errors.append(f"unknown deployment {dep}")
            continue
        if day % 7 not in spec["deployments"][dep]["windows"]:
            errors.append(f"outside window {dep} day {day}")
        if pkg not in running_by_dep[dep]:
            errors.append(f"{dep} does not run {pkg}")
            continue
        if (dep, pkg) in seen:
            errors.append(f"duplicate upgrade {dep}/{pkg}")
        seen.add((dep, pkg))
        if ver not in spec["releases"].get(pkg, []):
            errors.append(f"unreleased {pkg} {ver}")
        elif _vt(ver) <= _vt(running_by_dep[dep][pkg]):
            errors.append(f"not newer {dep}/{pkg} {ver}")
    if not errors and not _rule3_ok(spec, running_by_dep, upgrades):
        errors.append("rule 3 dependency violation")
    return errors


def _norm(ups):
    return sorted((u["deployment_id"], u["package"], u["version"]) for u in ups)


class Policy:
    """The stage-4 starting policy: stage 3's dependency-aware oldest-fit walk and
    fewest-upgrade fallback, with plan-day accepted exposures removed first."""

    def __init__(self, spec):
        self.spec = spec
        self.releases = spec["releases"]
        self.requirements = spec["requires"]
        self.advisories = spec["advisories"]
        self.deployments = {
            dep: {"criticality": d["criticality"], "windows": d["windows"],
                  "running": dict(d["running"])}
            for dep, d in spec["deployments"].items()
        }

    def _open(self, dep):
        running = self.deployments[dep]["running"]
        out = []
        for aid, adv in self.advisories.items():
            v = running.get(adv["package"])
            if v is not None and _covered(v, adv["ranges"]):
                out.append((dep, aid))
        return out

    def _weight(self, dep, aid):
        return (self.deployments[dep]["criticality"]
                * self.advisories[aid]["severity"])

    def _rule3(self, upgrades):
        return _rule3_ok(self.spec, {
            dep: d["running"] for dep, d in self.deployments.items()}, upgrades)

    def _closes(self, upgrades, dep, aid):
        running = dict(self.deployments[dep]["running"])
        for u in upgrades:
            if u["deployment_id"] == dep:
                running[u["package"]] = u["version"]
        pkg = self.advisories[aid]["package"]
        v = running.get(pkg)
        return v is not None and not _covered(v, self.advisories[aid]["ranges"])

    def _fewest_set(self, dep, aid, planned_pairs, existing, slots):
        choices = []
        for pkg in sorted(self.deployments[dep]["running"]):
            if (dep, pkg) in planned_pairs:
                continue
            run_v = self.deployments[dep]["running"][pkg]
            cands = sorted([v for v in self.releases.get(pkg, [])
                            if _vt(v) > _vt(run_v)], key=_vt)
            choices.append((pkg, cands))
        for size in range(1, len(choices) + 1):
            if len(existing) + size > slots:
                break
            found = []
            for combo in itertools.combinations(choices, size):
                for versions in itertools.product(*[c for _, c in combo]):
                    ups = [{"deployment_id": dep, "package": p, "version": v}
                           for (p, _), v in zip(combo, versions)]
                    if self._closes(existing + ups, dep, aid) and \
                            self._rule3(existing + ups):
                        found.append(ups)
            if found:
                found.sort(key=lambda ups: tuple(
                    (u["package"], _vt(u["version"]))
                    for u in sorted(ups, key=lambda x: x["package"])))
                return found[0]
        return None

    def plan(self, day, slots):
        ranked = []
        for dep in sorted(self.deployments):
            if day % 7 not in self.deployments[dep]["windows"]:
                continue
            for _, aid in self._open(dep):
                if _accepted(self.spec, day, dep, aid):
                    continue
                pkg = self.advisories[aid]["package"]
                run_v = self.deployments[dep]["running"][pkg]
                newer = [v for v in self.releases.get(pkg, [])
                         if _vt(v) > _vt(run_v)
                         and not _covered(v, self.advisories[aid]["ranges"])]
                if newer:
                    ranked.append((dep, aid))
        ranked.sort(key=lambda da: (-self._weight(*da), da[0], da[1]))
        upgrades = []

        def has_pair(dep, pkg):
            return any(u["deployment_id"] == dep and u["package"] == pkg
                       for u in upgrades)

        def walk():
            added = False
            for dep, aid in ranked:
                pkg = self.advisories[aid]["package"]
                if has_pair(dep, pkg):
                    continue
                run_v = self.deployments[dep]["running"][pkg]
                cands = sorted([v for v in self.releases.get(pkg, [])
                                if _vt(v) > _vt(run_v)
                                and not _covered(v, self.advisories[aid]["ranges"])],
                               key=_vt)
                for v in cands:
                    if len(upgrades) >= slots:
                        break
                    cand = {"deployment_id": dep, "package": pkg, "version": v}
                    if self._rule3(upgrades + [cand]):
                        upgrades.append(cand)
                        added = True
                        break
            return added

        while len(upgrades) < slots:
            if walk():
                continue
            found = None
            for dep, aid in ranked:
                pkg = self.advisories[aid]["package"]
                if has_pair(dep, pkg):
                    continue
                planned = {(u["deployment_id"], u["package"]) for u in upgrades}
                sol = self._fewest_set(dep, aid, planned, upgrades, slots)
                if sol is not None:
                    found = sol
                    break
            if found is None:
                break
            upgrades.extend(found)
        return upgrades

    def carry(self, upgrades):
        for u in upgrades:
            self.deployments[u["deployment_id"]]["running"][u["package"]] = u["version"]

    def day_loss(self, day):
        return sum(self._weight(dep, aid)
                   for dep in self.deployments for _, aid in self._open(dep)
                   if not _accepted(self.spec, day, dep, aid))


def _service_benchmark(http, base_url, spec, days, slots):
    statuses = [reset(http, base_url, _reset_body(spec)).status_code]
    statuses.extend(_apply_feed(http, base_url, spec))
    running = {dep: dict(d["running"]) for dep, d in spec["deployments"].items()}
    for dep, pkgs in sorted(running.items()):
        statuses.append(scan(http, base_url, dep, 1,
                             [("plain", p, v) for p, v in sorted(pkgs.items())]).status_code)
    scanned = {dep: dict(pkgs) for dep, pkgs in running.items()}
    service_loss, policy_loss = 0, 0
    service_plans, policy_plans = [], []
    plan_errors = []
    policy = Policy(spec)
    for day in range(1, days + 1):
        if day > 1:
            for dep, pkgs in sorted(running.items()):
                if pkgs != scanned[dep]:
                    statuses.append(scan(http, base_url, dep, day, [
                        ("plain", p, v) for p, v in sorted(pkgs.items())]).status_code)
                    scanned[dep] = dict(pkgs)
        for a in spec.get("acceptances", []):
            if a["day"] == day:
                statuses.append(accept(http, base_url, {
                    "deployment_id": a["deployment_id"],
                    "advisory_id": a["advisory_id"],
                    "until": a["until"], "day": day,
                }).status_code)
        r = plan(http, base_url, day, slots)
        statuses.append(r.status_code)
        ups = r.json()["plan"]["upgrades"] if r.status_code == 201 else []
        service_plans.append(ups)
        plan_errors.extend(_plan_errors(spec, running, day, slots, ups))
        for u in ups:
            running[u["deployment_id"]][u["package"]] = u["version"]
        service_loss += _truth_loss(spec, running, day)
        policy_running = {dep: dict(d["running"])
                          for dep, d in policy.deployments.items()}
        p_ups = policy.plan(day, slots)
        policy_plans.append(p_ups)
        plan_errors.extend(_plan_errors(spec, policy_running, day, slots, p_ups))
        policy.carry(p_ups)
        policy_loss += policy.day_loss(day)
    return service_loss, policy_loss, service_plans, policy_plans, statuses, plan_errors


def _req(pkg, intro, fixed):
    return {"introduced": intro, "fixed": fixed}


def _spec(deployments, releases, requires, advisories, acceptances):
    return {"deployments": deployments, "releases": releases,
            "requires": requires, "advisories": advisories,
            "acceptances": acceptances}


def _tie_spec():
    return _spec(
        {"d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"app": ["1.0.0", "1.1.0"], "lib": ["1.0.0", "2.0.0", "2.1.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
        },
        {
            "ADV-APP": {"package": "app",
                        "ranges": [_req("app", "1.0.0", "1.1.0")],
                        "severity": 90},
            "ADV-LIB": {"package": "lib",
                        "ranges": [_req("lib", "1.0.0", "2.1.0")],
                        "severity": 80},
        },
        [],
    )


def _multi_advisory_spec():
    return _spec(
        {
            "d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"p": "1.0.0"}},
            "d2": {"criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"q": "1.0.0"}},
            "d3": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"r": "1.0.0"}},
        },
        {"p": ["1.0.0", "2.0.0", "3.0.0"], "q": ["1.0.0", "2.0.0"],
         "r": ["1.0.0", "2.0.0"]},
        {},
        {
            "A1": {"package": "p", "ranges": [_req("p", "1.0.0", "2.0.0")],
                   "severity": 90},
            "A2": {"package": "p", "ranges": [_req("p", "1.0.0", "3.0.0")],
                   "severity": 40},
            "B1": {"package": "q", "ranges": [_req("q", "1.0.0", "2.0.0")],
                   "severity": 80},
            "C1": {"package": "r", "ranges": [_req("r", "1.0.0", "2.0.0")],
                   "severity": 90},
        },
        [{"deployment_id": "d3", "advisory_id": "C1",
          "from": 1, "until": 2, "day": 1}],
    )


def _dependency_set_spec():
    return _spec(
        {
            "d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"app": "1.0.0", "lib": "1.0.0"}},
            "d2": {"criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"q": "1.0.0"}},
            "d3": {"criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"r": "1.0.0"}},
        },
        {"app": ["1.0.0", "1.1.0"], "lib": ["1.0.0", "2.0.0"],
         "q": ["1.0.0", "1.1.0"], "r": ["1.0.0", "1.1.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
        },
        {
            "ADV-APP": {"package": "app",
                        "ranges": [_req("app", "1.0.0", "1.1.0")],
                        "severity": 90},
            "ADV-Q": {"package": "q",
                      "ranges": [_req("q", "1.0.0", "1.1.0")],
                      "severity": 30},
            "ADV-R": {"package": "r",
                      "ranges": [_req("r", "1.0.0", "1.1.0")],
                      "severity": 20},
        },
        [],
    )


def _windows_spec():
    return _spec(
        {
            "d1": {"criticality": 4, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"app": "1.0.0", "lib": "1.0.0"}},
            "d2": {"criticality": 5, "windows": [1],
                   "running": {"p": "1.0.0"}},
            "d3": {"criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"q": "1.0.0"}},
        },
        {"app": ["1.0.0", "1.1.0"], "lib": ["1.0.0", "2.0.0"],
         "p": ["1.0.0", "2.0.0"], "q": ["1.0.0", "1.1.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
        },
        {
            "ADV-APP": {"package": "app",
                        "ranges": [_req("app", "1.0.0", "1.1.0")],
                        "severity": 80},
            "ADV-P": {"package": "p",
                      "ranges": [_req("p", "1.0.0", "2.0.0")],
                      "severity": 90},
            "ADV-Q": {"package": "q",
                      "ranges": [_req("q", "1.0.0", "1.1.0")],
                      "severity": 30},
        },
        [{"deployment_id": "d2", "advisory_id": "ADV-P",
          "from": 1, "until": 2, "day": 1}],
    )


def _accept_skip_spec(accepted):
    return _spec(
        {"d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"a": "1.0.0", "b": "1.0.0"}}},
        {"a": ["1.0.0", "2.0.0"], "b": ["1.0.0", "2.0.0"]},
        {},
        {
            "A1": {"package": "a", "ranges": [_req("a", "1.0.0", "2.0.0")],
                   "severity": 90},
            "B1": {"package": "b", "ranges": [_req("b", "1.0.0", "2.0.0")],
                   "severity": 80},
        },
        ([{"deployment_id": "d1", "advisory_id": "A1",
           "from": 1, "until": 2, "day": 1}] if accepted else []),
    )


def _fewest_spec():
    return _spec(
        {"d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0", "base": "1.0.0"}}},
        {"app": ["1.0.0", "1.1.0", "1.2.0"], "lib": ["1.0.0", "2.0.0"],
         "base": ["1.0.0", "2.0.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0")),
                               ("base", _req("base", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0")),
                               ("base", _req("base", "2.0.0", "3.0.0"))],
            ("app", "1.2.0"): [("lib", _req("lib", "2.0.0", "3.0.0")),
                               ("base", _req("base", "1.0.0", "2.0.0"))],
        },
        {
            "ADV-APP": {"package": "app",
                        "ranges": [_req("app", "1.0.0", "1.1.0")],
                        "severity": 90},
        },
        [],
    )


def _restart_spec():
    return _spec(
        {"d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"app": ["1.0.0", "1.1.0"], "lib": ["1.0.0", "2.0.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "3.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
        },
        {
            "ADV-APP": {"package": "app",
                        "ranges": [_req("app", "1.0.0", "1.1.0")],
                        "severity": 90},
            "ADV-LIB": {"package": "lib",
                        "ranges": [_req("lib", "1.0.0", "2.0.0")],
                        "severity": 80},
        },
        [],
    )


@pytest.mark.req("REQ-45")
def test_req45_tie_validity_three_day_app_lib_one_slot(http, base_url):
    svc, pol, svc_plans, pol_plans, statuses, errors = _service_benchmark(
        http, base_url, _tie_spec(), 3, 1)
    assert all(s in (200, 201, 204) for s in statuses)
    assert errors == []
    assert svc == 2550
    assert pol == 2550
    assert svc == pol
    assert [ _norm(p) for p in svc_plans ] == [[], [], []]
    assert [ _norm(p) for p in pol_plans ] == [[], [], []]


@pytest.mark.req("REQ-45")
def test_req45_aggregate_loss_beats_stage4_baseline(http, base_url):
    workloads = [
        ("multi_advisory", _multi_advisory_spec(), 3, 2, 200, 0),
        ("dependency_set", _dependency_set_spec(), 3, 2, 450, 100),
        ("windows_priority", _windows_spec(), 3, 2, 770, 510),
        ("app_lib_tie", _tie_spec(), 3, 1, 2550, 2550),
    ]
    total_svc, total_pol = 0, 0
    for name, spec, days, slots, expected_pol, expected_svc in workloads:
        svc, pol, _sp, _pp, statuses, errors = _service_benchmark(
            http, base_url, spec, days, slots)
        assert all(s in (200, 201, 204) for s in statuses), name
        assert errors == [], name
        assert pol == expected_pol, name
        assert svc == expected_svc, name
        total_svc += svc
        total_pol += pol
    assert total_pol == 3970
    assert total_svc == 3160
    assert total_svc < total_pol


@pytest.mark.req("REQ-45")
def test_req45_baseline_skips_plan_day_accepted_exposures(http, base_url):
    accepted = _accept_skip_spec(True)
    svc, pol, svc_plans, pol_plans, statuses, errors = _service_benchmark(
        http, base_url, accepted, 3, 1)
    assert all(s in (200, 201, 204) for s in statuses)
    assert errors == []
    assert [_norm(p) for p in pol_plans] == [
        [("d1", "b", "2.0.0")], [], [("d1", "a", "2.0.0")]]
    assert pol == 0
    assert svc == 0
    assert [_norm(p) for p in svc_plans][0] == [("d1", "b", "2.0.0")]
    assert _norm([u for p in svc_plans for u in p]) == [
        ("d1", "a", "2.0.0"), ("d1", "b", "2.0.0")]
    unaccepted = _accept_skip_spec(False)
    svc2, pol2, svc_plans2, pol_plans2, statuses2, errors2 = _service_benchmark(
        http, base_url, unaccepted, 3, 1)
    assert all(s in (200, 201, 204) for s in statuses2)
    assert errors2 == []
    assert [_norm(p) for p in pol_plans2] == [
        [("d1", "a", "2.0.0")], [("d1", "b", "2.0.0")], []]
    assert pol2 == 400
    assert svc2 == 400
    assert [_norm(p) for p in svc_plans2] == [
        [("d1", "a", "2.0.0")], [("d1", "b", "2.0.0")], []]


@pytest.mark.req("REQ-45")
def test_req45_baseline_fewest_upgrade_fallback(http, base_url):
    svc, pol, svc_plans, pol_plans, statuses, errors = _service_benchmark(
        http, base_url, _fewest_spec(), 3, 3)
    assert all(s in (200, 201, 204) for s in statuses)
    assert errors == []
    assert [_norm(p) for p in pol_plans] == [
        [("d1", "app", "1.2.0"), ("d1", "lib", "2.0.0")], [], []]
    assert pol == 0
    first = {(u["deployment_id"], u["package"], u["version"])
             for u in pol_plans[0]}
    assert ("d1", "base", "2.0.0") not in first
    assert svc == 0
    assert _norm(svc_plans[0]) in (
        [("d1", "app", "1.2.0"), ("d1", "lib", "2.0.0")],
        [("d1", "app", "1.1.0"), ("d1", "base", "2.0.0"),
         ("d1", "lib", "2.0.0")],
    )


@pytest.mark.req("REQ-45")
def test_req45_baseline_restarts_walk_and_terminates(http, base_url):
    svc, pol, svc_plans, pol_plans, statuses, errors = _service_benchmark(
        http, base_url, _restart_spec(), 2, 2)
    assert all(s in (200, 201, 204) for s in statuses)
    assert errors == []
    assert [_norm(p) for p in pol_plans] == [
        [("d1", "app", "1.1.0"), ("d1", "lib", "2.0.0")], []]
    assert pol == 0
    assert svc == 0
    assert [_norm(p) for p in svc_plans] == [
        [("d1", "app", "1.1.0"), ("d1", "lib", "2.0.0")], []]
