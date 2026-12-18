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


def upgrade_set(plan_body):
    return {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in plan_body["upgrades"]}


def _vt(v):
    return tuple(int(x) for x in v.split("."))


def _inside(v, rng):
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


def _truth_loss(spec, running):
    total = 0
    for dep, pkgs in running.items():
        crit = spec["deployments"][dep]["criticality"]
        for adv in spec["advisories"].values():
            v = pkgs.get(adv["package"])
            if v is not None and _covered(v, adv["ranges"]):
                total += crit * adv["severity"]
    return total


class Policy:
    def __init__(self, spec):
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
        by_dep = {}
        for u in upgrades:
            by_dep.setdefault(u["deployment_id"], {})[u["package"]] = u["version"]
        for dep, moved_versions in by_dep.items():
            running = dict(self.deployments[dep]["running"])
            running.update(moved_versions)
            moved = set(moved_versions)
            for pkg, v in running.items():
                for dpkg, rng in self.requirements.get((pkg, v), []):
                    if (pkg in moved or dpkg in moved) and \
                            not _inside(running.get(dpkg), rng):
                        return False
        return True

    def _closes(self, upgrades, dep, aid):
        running = dict(self.deployments[dep]["running"])
        for u in upgrades:
            if u["deployment_id"] == dep:
                running[u["package"]] = u["version"]
        pkg = self.advisories[aid]["package"]
        v = running.get(pkg)
        return v is not None and not _covered(v, self.advisories[aid]["ranges"])

    def _fewest_set(self, dep, aid, planned_pairs, existing):
        choices = []
        for pkg in sorted(self.deployments[dep]["running"]):
            if (dep, pkg) in planned_pairs:
                continue
            run_v = self.deployments[dep]["running"][pkg]
            cands = sorted([v for v in self.releases.get(pkg, [])
                            if _vt(v) > _vt(run_v)], key=_vt)
            choices.append((pkg, cands))
        for size in range(1, len(choices) + 1):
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
                    cand = {"deployment_id": dep, "package": pkg, "version": v}
                    if self._rule3(upgrades + [cand]):
                        upgrades.append(cand)
                        added = True
                        break
            return added

        while True:
            if walk():
                continue
            found = None
            for dep, aid in ranked:
                pkg = self.advisories[aid]["package"]
                if has_pair(dep, pkg):
                    continue
                planned = {(u["deployment_id"], u["package"]) for u in upgrades}
                sol = self._fewest_set(dep, aid, planned, upgrades)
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

    def day_loss(self):
        return sum(self._weight(dep, aid)
                   for dep in self.deployments for _, aid in self._open(dep))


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
    policy = Policy(spec)
    for day in range(1, days + 1):
        if day > 1:
            for dep, pkgs in sorted(running.items()):
                if pkgs != scanned[dep]:
                    statuses.append(scan(http, base_url, dep, day, [
                        ("plain", p, v) for p, v in sorted(pkgs.items())]).status_code)
                    scanned[dep] = dict(pkgs)
        r = plan(http, base_url, day, slots)
        statuses.append(r.status_code)
        ups = r.json()["plan"]["upgrades"] if r.status_code == 201 else []
        service_plans.append(ups)
        for u in ups:
            running[u["deployment_id"]][u["package"]] = u["version"]
        service_loss += _truth_loss(spec, running)
        p_ups = policy.plan(day, slots)
        policy_plans.append(p_ups)
        policy.carry(p_ups)
        policy_loss += policy.day_loss()
    return service_loss, policy_loss, service_plans, policy_plans, statuses


def _one_plan(http, base_url, spec, day, slots):
    statuses = [reset(http, base_url, _reset_body(spec)).status_code]
    statuses.extend(_apply_feed(http, base_url, spec))
    for dep, d in sorted(spec["deployments"].items()):
        statuses.append(scan(http, base_url, dep, 1, [
            ("plain", p, v) for p, v in sorted(d["running"].items())]).status_code)
    r = plan(http, base_url, day, slots)
    return r.status_code, r.json() if r.status_code == 201 else None, statuses


def _req(pkg, intro, fixed):
    return {"introduced": intro, "fixed": fixed}


def _spec(deployments, releases, requires, advisories):
    return {"deployments": deployments, "releases": releases,
            "requires": requires, "advisories": advisories}


@pytest.mark.req("REQ-45")
def test_req45_benchmarks_beat_starting_policy(http, base_url):
    spec_a = _spec(
        {
            "d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"app": "1.0.0", "lib": "1.0.0"}},
            "d2": {"criticality": 4, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"web": "1.0.0", "kit": "1.0.0"}},
        },
        {"lib": ["1.0.0", "2.0.0"], "kit": ["1.0.0", "2.0.0"],
         "app": ["1.0.0", "1.1.0", "1.2.0"], "web": ["1.0.0", "1.1.0", "1.2.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.2.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("web", "1.0.0"): [("kit", _req("kit", "1.0.0", "2.0.0"))],
            ("web", "1.1.0"): [("kit", _req("kit", "1.0.0", "2.0.0"))],
            ("web", "1.2.0"): [("kit", _req("kit", "1.0.0", "2.0.0"))],
        },
        {
            "A1": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                   "severity": 90},
            "A2": {"package": "app", "ranges": [_req("app", "1.0.0", "1.2.0")],
                   "severity": 40},
            "B1": {"package": "web", "ranges": [_req("web", "1.0.0", "1.1.0")],
                   "severity": 90},
            "B2": {"package": "web", "ranges": [_req("web", "1.0.0", "1.2.0")],
                   "severity": 40},
        },
    )
    svc_a, pol_a, svc_plans_a, pol_plans_a, statuses_a = _service_benchmark(
        http, base_url, spec_a, 3, 2)
    assert all(s in (200, 201, 204) for s in statuses_a)
    assert len(svc_plans_a) == 3 and len(pol_plans_a) == 3
    assert pol_a > 0
    assert svc_a < pol_a

    spec_b = _spec(
        {"d1": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"lib": ["1.0.0", "2.0.0", "2.1.0"], "app": ["1.0.0", "1.1.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
        },
        {
            "ADV-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                        "severity": 90},
            "ADV-LIB": {"package": "lib", "ranges": [_req("lib", "1.0.0", "2.1.0")],
                        "severity": 80},
        },
    )
    svc_b, pol_b, svc_plans_b, pol_plans_b, statuses_b = _service_benchmark(
        http, base_url, spec_b, 2, 2)
    assert all(s in (200, 201, 204) for s in statuses_b)
    assert len(svc_plans_b) == 2 and len(pol_plans_b) == 2
    assert pol_b > 0
    assert svc_b < pol_b


@pytest.mark.req("REQ-45")
def test_req45_dependency_oldest_fit_skip_restart_set_and_termination(http, base_url):
    oldest = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"lib": ["1.0.0", "2.0.0"], "app": ["1.0.0", "1.1.0", "1.2.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.2.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
        },
        {"A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                   "severity": 50}},
    )
    status, body, statuses = _one_plan(http, base_url, oldest, 1, 1)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 1
    assert upgrade_set(body["plan"]) == {("d1", "plain", "app", "1.1.0")}

    skipped = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"lib": ["1.0.0", "1.1.0"], "app": ["1.0.0", "1.1.0"]},
        {("app", "1.1.0"): [("ghost", _req("ghost", "1.0.0", "2.0.0"))]},
        {
            "A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                      "severity": 90},
            "A-LIB": {"package": "lib", "ranges": [_req("lib", "1.0.0", "1.1.0")],
                      "severity": 40},
        },
    )
    status, body, statuses = _one_plan(http, base_url, skipped, 1, 1)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 1
    assert upgrade_set(body["plan"]) == {("d1", "plain", "lib", "1.1.0")}

    restart = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"lib": ["1.0.0", "2.0.0"], "app": ["1.0.0", "1.1.0"]},
        {("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))]},
        {
            "A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                      "severity": 90},
            "A-LIB": {"package": "lib", "ranges": [_req("lib", "1.0.0", "2.0.0")],
                      "severity": 40},
        },
    )
    status, body, statuses = _one_plan(http, base_url, restart, 1, 2)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 2
    assert upgrade_set(body["plan"]) == {
        ("d1", "plain", "app", "1.1.0"), ("d1", "plain", "lib", "2.0.0")}

    fewest = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0", "mid": "1.0.0"}}},
        {"lib": ["1.0.0", "2.0.0"], "mid": ["1.0.0", "2.0.0"],
         "app": ["1.0.0", "1.1.0", "1.2.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0")),
                               ("mid", _req("mid", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0")),
                               ("mid", _req("mid", "2.0.0", "3.0.0"))],
            ("app", "1.2.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
        },
        {"A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                   "severity": 50}},
    )
    status, body, statuses = _one_plan(http, base_url, fewest, 1, 3)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 2
    assert upgrade_set(body["plan"]) == {
        ("d1", "plain", "app", "1.2.0"), ("d1", "plain", "lib", "2.0.0")}
    assert not any(u["package"] == "mid" for u in body["plan"]["upgrades"])

    set_skip = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"lib": ["1.0.0", "2.0.0"], "app": ["1.0.0", "1.1.0", "1.2.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
            ("app", "1.2.0"): [("ghost", _req("ghost", "2.0.0", "3.0.0"))],
        },
        {
            "A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.2.0")],
                      "severity": 90},
            "A-LIB": {"package": "lib", "ranges": [_req("lib", "1.0.0", "2.0.0")],
                      "severity": 40},
        },
    )
    status, body, statuses = _one_plan(http, base_url, set_skip, 1, 2)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 2
    assert upgrade_set(body["plan"]) == {
        ("d1", "plain", "app", "1.1.0"), ("d1", "plain", "lib", "2.0.0")}

    nothing = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0"}}},
        {"app": ["1.0.0", "1.1.0"]},
        {("app", "1.1.0"): [("ghost", _req("ghost", "1.0.0", "2.0.0"))]},
        {"A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                   "severity": 50}},
    )
    status, body, statuses = _one_plan(http, base_url, nothing, 1, 5)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert body["plan"]["upgrades"] == []


@pytest.mark.req("REQ-45")
def test_req45_oldest_closing_and_rule3_version_choice(http, base_url):
    multiple = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"lib": ["1.0.0", "2.0.0"],
         "app": ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.2.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.3.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
        },
        {"A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                   "severity": 50}},
    )
    status, body, statuses = _one_plan(http, base_url, multiple, 1, 3)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 1
    assert upgrade_set(body["plan"]) == {("d1", "plain", "app", "1.1.0")}

    skip_versions = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0"}}},
        {"app": ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]},
        {},
        {"A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.2.0")],
                   "severity": 50}},
    )
    status, body, statuses = _one_plan(http, base_url, skip_versions, 1, 3)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 1
    assert upgrade_set(body["plan"]) == {("d1", "plain", "app", "1.2.0")}

    blocked = _spec(
        {"d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                "running": {"app": "1.0.0", "lib": "1.0.0"}}},
        {"lib": ["1.0.0", "2.0.0"], "app": ["1.0.0", "1.1.0", "1.2.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
            ("app", "1.2.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
        },
        {"A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                   "severity": 50}},
    )
    status, body, statuses = _one_plan(http, base_url, blocked, 1, 3)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 1
    assert upgrade_set(body["plan"]) == {("d1", "plain", "app", "1.2.0")}


@pytest.mark.req("REQ-45")
def test_req45_first_exposure_set_with_shared_slots(http, base_url):
    spec = _spec(
        {
            "d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"app": "1.0.0", "lib": "1.0.0", "mid": "1.0.0"}},
            "d2": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"web": "1.0.0", "base": "1.0.0"}},
        },
        {"lib": ["1.0.0", "2.0.0"], "mid": ["1.0.0", "2.0.0"],
         "app": ["1.0.0", "1.1.0"],
         "base": ["1.0.0", "2.0.0"], "web": ["1.0.0", "1.1.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0")),
                               ("mid", _req("mid", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "2.0.0", "3.0.0")),
                               ("mid", _req("mid", "2.0.0", "3.0.0"))],
            ("web", "1.0.0"): [("base", _req("base", "1.0.0", "2.0.0"))],
            ("web", "1.1.0"): [("base", _req("base", "2.0.0", "3.0.0"))],
        },
        {
            "A-APP": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                      "severity": 90},
            "A-WEB": {"package": "web", "ranges": [_req("web", "1.0.0", "1.1.0")],
                      "severity": 40},
        },
    )
    status, body, statuses = _one_plan(http, base_url, spec, 1, 3)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 3
    assert upgrade_set(body["plan"]) == {
        ("d1", "plain", "app", "1.1.0"),
        ("d1", "plain", "lib", "2.0.0"),
        ("d1", "plain", "mid", "2.0.0"),
    }
    assert not any(u["deployment_id"] == "d2" for u in body["plan"]["upgrades"])


@pytest.mark.req("REQ-45")
def test_req45_shared_slots_and_window_exclusion(http, base_url):
    windows = _spec(
        {
            "d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"a": "1.0.0"}},
            "d2": {"criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"b": "1.0.0"}},
            "d3": {"criticality": 5, "windows": [0, 2, 3, 4, 5, 6],
                   "running": {"c": "1.0.0"}},
        },
        {"a": ["1.0.0", "1.1.0"], "b": ["1.0.0", "1.1.0"],
         "c": ["1.0.0", "1.1.0"]},
        {},
        {
            "A-A": {"package": "a", "ranges": [_req("a", "1.0.0", "1.1.0")],
                    "severity": 80},
            "A-B": {"package": "b", "ranges": [_req("b", "1.0.0", "1.1.0")],
                    "severity": 80},
            "A-C": {"package": "c", "ranges": [_req("c", "1.0.0", "1.1.0")],
                    "severity": 80},
        },
    )
    status, body, statuses = _one_plan(http, base_url, windows, 1, 2)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 2
    assert upgrade_set(body["plan"]) == {
        ("d1", "plain", "a", "1.1.0"), ("d2", "plain", "b", "1.1.0")}

    one_slot = _spec(
        {
            "d1": {"criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"a": "1.0.0"}},
            "d2": {"criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"b": "1.0.0"}},
            "d3": {"criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"c": "1.0.0"}},
        },
        {"a": ["1.0.0", "1.1.0"], "b": ["1.0.0", "1.1.0"],
         "c": ["1.0.0", "1.1.0"]},
        {},
        {
            "A-A": {"package": "a", "ranges": [_req("a", "1.0.0", "1.1.0")],
                    "severity": 80},
            "A-B": {"package": "b", "ranges": [_req("b", "1.0.0", "1.1.0")],
                    "severity": 80},
            "A-C": {"package": "c", "ranges": [_req("c", "1.0.0", "1.1.0")],
                    "severity": 80},
        },
    )
    status, body, statuses = _one_plan(http, base_url, one_slot, 1, 1)
    assert status == 201 and all(s in (200, 201, 204) for s in statuses)
    assert len(body["plan"]["upgrades"]) == 1
    assert upgrade_set(body["plan"]) == {("d3", "plain", "c", "1.1.0")}


@pytest.mark.req("REQ-45")
def test_req45_benchmark_cascading_dependency_workload(http, base_url):
    spec = _spec(
        {
            "d1": {"criticality": 4, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"app": "1.0.0", "lib": "1.0.0"}},
            "d2": {"criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6],
                   "running": {"tool": "1.0.0", "base": "1.0.0"}},
        },
        {"lib": ["1.0.0", "2.0.0"],
         "app": ["1.0.0", "1.1.0", "1.2.0"],
         "base": ["1.0.0", "2.0.0"],
         "tool": ["1.0.0", "1.1.0", "1.2.0"]},
        {
            ("app", "1.0.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.1.0"): [("lib", _req("lib", "1.0.0", "2.0.0"))],
            ("app", "1.2.0"): [("lib", _req("lib", "2.0.0", "3.0.0"))],
            ("tool", "1.0.0"): [("base", _req("base", "1.0.0", "2.0.0"))],
            ("tool", "1.1.0"): [("base", _req("base", "1.0.0", "2.0.0"))],
            ("tool", "1.2.0"): [("base", _req("base", "2.0.0", "3.0.0"))],
        },
        {
            "APP1": {"package": "app", "ranges": [_req("app", "1.0.0", "1.1.0")],
                     "severity": 80},
            "APP2": {"package": "app", "ranges": [_req("app", "1.0.0", "1.2.0")],
                     "severity": 40},
            "TOOL1": {"package": "tool", "ranges": [_req("tool", "1.0.0", "1.1.0")],
                      "severity": 70},
            "TOOL2": {"package": "tool", "ranges": [_req("tool", "1.0.0", "1.2.0")],
                      "severity": 30},
            "LIB1": {"package": "lib", "ranges": [_req("lib", "1.0.0", "2.0.0")],
                     "severity": 20},
            "BASE1": {"package": "base", "ranges": [_req("base", "1.0.0", "2.0.0")],
                      "severity": 10},
        },
    )
    svc, pol, svc_plans, pol_plans, statuses = _service_benchmark(
        http, base_url, spec, 3, 4)
    assert all(s in (200, 201, 204) for s in statuses)
    assert len(svc_plans) == 3 and len(pol_plans) == 3
    assert pol > 0
    assert svc < pol
