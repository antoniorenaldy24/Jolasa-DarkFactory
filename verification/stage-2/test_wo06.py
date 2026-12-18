import re
import uuid

import pytest


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def post(http, base_url, path, token, body, timeout=None):
    headers = auth(token)
    headers["Idempotency-Key"] = "k-" + uuid.uuid4().hex
    kwargs = {"json": body, "headers": headers}
    if timeout is not None:
        kwargs["timeout"] = timeout
    return http.post(base_url + path, **kwargs)


def get(http, base_url, path, token, params=None):
    return http.get(base_url + path, headers=auth(token), params=params)


_N = r"(?:0|[1-9][0-9]{0,8})"
_WREN = re.compile(rf"({_N})\.({_N})\.({_N})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
                   r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_HERON = re.compile(rf"(?:({_N})!)?({_N}(?:\.{_N}){{0,4}})"
                    r"(?:(a|b|rc)({_N})|\.(post|dev)({_N}))?")
_CRANE = re.compile(rf"(?:({_N}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
_END = ((0,), 0)


def _wren(text):
    found = _WREN.fullmatch(text)
    if not found:
        raise ValueError(f"not a wren version: {text!r}")
    core = tuple(int(n) for n in found.groups()[:3])
    if found[4] is None:
        return core, 1, ()
    ids = []
    for ident in found[4].split("."):
        if ident.isdigit():
            ids.append((1, int(ident)))
        else:
            ids.append((0, ident))
    return core, 0, tuple(ids)


def _heron(text):
    found = _HERON.fullmatch(text)
    if not found:
        raise ValueError(f"not a heron version: {text!r}")
    epoch, release, pre, pre_n, other, other_n = found.groups()
    numbers = [int(n) for n in release.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    kind, n = (pre, pre_n) if pre else (other, other_n)
    return int(epoch or 0), tuple(numbers), _RANK[kind], int(n or 0)


def _weight(char):
    return {"~": -1, ".": 300, "+": 301}.get(char, ord(char))


def _part(text):
    runs = [((*map(_weight, letters), 0), int(digits or 0))
            for letters, digits in re.findall(r"([^0-9]*)([0-9]*)", text) if letters or digits]
    return (*runs, _END)


def _crane(text):
    found = _CRANE.fullmatch(text)
    if not found:
        raise ValueError(f"not a crane version: {text!r}")
    epoch, upstream, revision = found.groups()
    return int(epoch or 0), _part(upstream), _part(revision or "0")


def order(ecosystem, text):
    if ecosystem == "plain":
        return tuple(int(x) for x in text.split("."))
    if ecosystem == "wren":
        return _wren(text)
    if ecosystem == "heron":
        return _heron(text)
    if ecosystem == "crane":
        return _crane(text)
    raise ValueError(f"unknown ecosystem: {ecosystem!r}")


def same(ecosystem, a, b):
    return order(ecosystem, a) == order(ecosystem, b)


def inside(ecosystem, v, ranges):
    at = order(ecosystem, v)
    return any((r["introduced"] is None or at >= order(ecosystem, r["introduced"]))
               and (r["fixed"] is None or at < order(ecosystem, r["fixed"])) for r in ranges)


def offset_for(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def cost_of(upgrades):
    grouped = {(u["ecosystem"], u["package"], order(u["ecosystem"], u["version"]))
               for u in upgrades if u["ecosystem"] != "plain"}
    return len(grouped) + sum(1 for u in upgrades if u["ecosystem"] == "plain")


def run_policy(scenario):
    deps = {}
    for d in scenario["deployments"]:
        deps[d["deployment_id"]] = {
            "criticality": d["criticality"],
            "windows": list(d["windows"]),
            "installed": {},
            "frozen": [],
        }
    releases = {}
    advisories = {}
    yanked = {}
    open_exp = {}
    plans = []
    daily_losses = []

    def refresh(day):
        for dep_id, dep in deps.items():
            for aid, adv in advisories.items():
                if adv["published_day"] > day:
                    continue
                key = (adv["ecosystem"], adv["package"])
                ver = dep["installed"].get(key)
                exp_key = (dep_id, aid)
                exposed = ver is not None and inside(adv["ecosystem"], ver, adv["ranges"])
                if exposed and exp_key not in open_exp:
                    open_exp[exp_key] = {
                        "opened_day": day,
                        "fix_by": day + offset_for(adv["severity"]),
                    }
                elif not exposed and exp_key in open_exp:
                    del open_exp[exp_key]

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
        return s[day] if isinstance(s, dict) else s

    for day in list(scenario["days"]):
        for rel in scenario.get("releases", []):
            if rel.get("day", 0) == day:
                key = (rel.get("ecosystem", "plain"), rel["package"])
                releases.setdefault(key, []).append((rel["version"], day))
        for adv in scenario.get("advisories", []):
            if adv.get("day", 0) == day:
                advisories[adv["advisory_id"]] = {
                    "ecosystem": adv.get("ecosystem", "plain"),
                    "package": adv["package"],
                    "ranges": adv["ranges"],
                    "severity": adv["severity"],
                    "published_day": day,
                    "exploited_day": None,
                }
        for ev in scenario.get("events", []):
            if ev["day"] != day:
                continue
            kind = ev["kind"]
            if kind == "yank":
                key = (ev.get("ecosystem", "plain"), ev["package"])
                yanked.setdefault(key, []).append(ev["version"])
            elif kind == "freeze":
                deps[ev["deployment_id"]]["frozen"].append((ev["from"], ev["until"]))
            elif kind == "exploit":
                advisories[ev["advisory_id"]]["exploited_day"] = day
            elif kind == "change":
                if "criticality" in ev:
                    deps[ev["deployment_id"]]["criticality"] = ev["criticality"]
                if "windows" in ev:
                    deps[ev["deployment_id"]]["windows"] = list(ev["windows"])
            elif kind == "scan":
                deps[ev["deployment_id"]]["installed"] = {
                    (eco, pkg): ver for eco, pkg, ver in ev["packages"]}
        refresh(day)

        candidates = []
        for (dep_id, aid), info in open_exp.items():
            dep = deps[dep_id]
            adv = advisories[aid]
            eco = adv["ecosystem"]
            pkg = adv["package"]
            key = (eco, pkg)
            if day % 7 not in dep["windows"]:
                continue
            if any(start <= day <= until for start, until in dep["frozen"]):
                continue
            installed = dep["installed"].get(key)
            if installed is None:
                continue
            inst_v = order(eco, installed)
            closing = []
            for vtext, rday in releases.get(key, []):
                if rday > day:
                    continue
                if any(same(eco, vtext, y) for y in yanked.get(key, [])):
                    continue
                vt = order(eco, vtext)
                if vt > inst_v and not inside(eco, vtext, adv["ranges"]):
                    closing.append((vt, vtext))
            if not closing:
                continue
            candidates.append((weight(dep_id, aid, day), dep_id, aid, adv, closing))
        candidates.sort(key=lambda c: (-c[0], c[1], c[2]))

        plan = []
        used = set()
        slots = slots_for(day)
        for w, dep_id, aid, adv, closing in candidates:
            eco = adv["ecosystem"]
            pkg = adv["package"]
            if (dep_id, eco, pkg) in used:
                continue
            target = min(closing, key=lambda c: c[0])[1]
            upgrade = {"deployment_id": dep_id, "ecosystem": eco, "package": pkg, "version": target}
            if cost_of(plan + [upgrade]) > slots:
                continue
            plan.append(upgrade)
            used.add((dep_id, eco, pkg))
        plans.append((day, plan))

        for u in plan:
            deps[u["deployment_id"]]["installed"][(u["ecosystem"], u["package"])] = u["version"]
        refresh(day)
        daily_losses.append(sum(weight(dep_id, aid, day) for (dep_id, aid) in open_exp))
    return sum(daily_losses), daily_losses, plans


def run_service(http, base_url, scenario):
    teams = list(scenario.get("teams", [{"team_id": "t1", "token": "team-1"}]))
    team_tokens = {t["team_id"]: t["token"] for t in teams}
    for d in scenario["deployments"]:
        if d["team_id"] not in team_tokens:
            tok = d["team_id"] + "-tok"
            teams.append({"team_id": d["team_id"], "token": tok})
            team_tokens[d["team_id"]] = tok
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
            "team_id": d["team_id"],
            "criticality": d["criticality"],
            "windows": list(d["windows"]),
        }
    installed = {d["deployment_id"]: {} for d in scenario["deployments"]}
    released = {}
    yanked = {}
    frozen = {}
    daily_losses = []
    plans = []

    def slots_for(day):
        s = scenario["slots"]
        return s[day] if isinstance(s, dict) else s

    for day in list(scenario["days"]):
        for rel in scenario.get("releases", []):
            if rel.get("day", 0) == day:
                eco = rel.get("ecosystem", "plain")
                r = post(http, base_url, "/releases", "feed-1", {
                    "ecosystem": eco, "package": rel["package"],
                    "version": rel["version"], "day": day})
                assert r.status_code == 201
                released.setdefault((eco, rel["package"]), []).append(rel["version"])
        for adv in scenario.get("advisories", []):
            if adv.get("day", 0) == day:
                r = post(http, base_url, "/advisories", "feed-1", {
                    "ecosystem": adv.get("ecosystem", "plain"),
                    "advisory_id": adv["advisory_id"], "package": adv["package"],
                    "ranges": adv["ranges"], "severity": adv["severity"],
                    "likelihood": 10, "day": day})
                assert r.status_code == 201
        for ev in scenario.get("events", []):
            if ev["day"] != day:
                continue
            kind = ev["kind"]
            if kind == "yank":
                eco = ev.get("ecosystem", "plain")
                r = post(http, base_url, "/yanks", "feed-1", {
                    "ecosystem": eco, "package": ev["package"],
                    "version": ev["version"], "day": day})
                assert r.status_code == 200
                yanked.setdefault((eco, ev["package"]), []).append(ev["version"])
            elif kind == "freeze":
                token = "ops-1" if ev.get("by", "ops") == "ops" else team_tokens[ev["by"]]
                r = post(http, base_url, "/freezes", token, {
                    "deployment_id": ev["deployment_id"], "from": ev["from"],
                    "until": ev["until"], "day": day})
                assert r.status_code == 201
                frozen.setdefault(ev["deployment_id"], []).append((ev["from"], ev["until"]))
            elif kind == "exploit":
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
                pkgs = [{"ecosystem": eco, "package": pkg, "version": ver}
                        for eco, pkg, ver in ev["packages"]]
                r = post(http, base_url, f"/deployments/{ev['deployment_id']}/scans",
                         "scan-1", {"day": day, "packages": pkgs})
                assert r.status_code == 200
                installed[ev["deployment_id"]] = {
                    (eco, pkg): ver for eco, pkg, ver in ev["packages"]}

        slots = slots_for(day)
        r = post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots})
        assert r.status_code == 201
        plan = r.json()["plan"]
        assert plan["day"] == day
        assert plan["slots"] == slots
        ups = plan["upgrades"]
        assert cost_of(ups) <= slots, (day, ups, slots)
        seen = set()
        for u in ups:
            dep_id = u["deployment_id"]
            eco = u["ecosystem"]
            pkg = u["package"]
            ver = u["version"]
            key = (eco, pkg)
            assert dep_id in deps
            assert day % 7 in deps[dep_id]["windows"]
            assert not any(start <= day <= until
                           for start, until in frozen.get(dep_id, [])), (day, dep_id)
            assert key in installed[dep_id], (day, u)
            assert ver in released.get(key, []), (day, u)
            assert not any(same(eco, ver, y) for y in yanked.get(key, [])), (day, u)
            assert order(eco, ver) > order(eco, installed[dep_id][key]), (day, u)
            assert (dep_id, eco, pkg) not in seen, (day, u)
            seen.add((dep_id, eco, pkg))
        plans.append((day, [{k: u[k] for k in ("deployment_id", "ecosystem", "package", "version")}
                            for u in ups]))

        by_dep = {}
        for u in ups:
            installed[u["deployment_id"]][(u["ecosystem"], u["package"])] = u["version"]
            by_dep.setdefault(u["deployment_id"], []).append(u)
        for dep_id in by_dep:
            pkgs = [{"ecosystem": eco, "package": pkg, "version": ver}
                    for (eco, pkg), ver in sorted(installed[dep_id].items())]
            r = post(http, base_url, f"/deployments/{dep_id}/scans", "scan-1",
                     {"day": day, "packages": pkgs})
            assert r.status_code == 200

        s = get(http, base_url, "/summary", "ops-1")
        assert s.status_code == 200
        sj = s.json()
        assert sj["day"] == day
        daily_losses.append(sj["risk"])
    return sum(daily_losses), daily_losses, plans


def all_days_windows():
    return [0, 1, 2, 3, 4, 5, 6]


def scenario_wren_nested():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 5,
                         "windows": all_days_windows()}],
        "releases": [
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0},
            {"ecosystem": "wren", "package": "libz", "version": "2.0.0", "day": 0},
            {"ecosystem": "wren", "package": "libz", "version": "3.0.0", "day": 0},
        ],
        "advisories": [
            {"ecosystem": "wren", "advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 100, "day": 0},
            {"ecosystem": "wren", "advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}], "severity": 90, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("wren", "libz", "1.0.0")]},
        ],
        "days": [0, 1, 2, 3],
        "slots": 1,
    }


def scenario_heron_shared_slot():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [
            {"deployment_id": f"d{i}", "team_id": "t1", "criticality": 3,
             "windows": all_days_windows()} for i in (1, 2, 3)
        ],
        "releases": [
            {"ecosystem": "heron", "package": "libz", "version": "1.0", "day": 0},
            {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0},
            {"ecosystem": "heron", "package": "libz", "version": "3.0", "day": 0},
        ],
        "advisories": [
            {"ecosystem": "heron", "advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0", "fixed": "2.0"}], "severity": 100, "day": 0},
            {"ecosystem": "heron", "advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0", "fixed": "3.0"}], "severity": 80, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": f"d{i}",
             "packages": [("heron", "libz", "1.0")]} for i in (1, 2, 3)
        ],
        "days": [0, 1, 2, 3],
        "slots": 1,
    }


def scenario_freeze_yank():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 5,
                         "windows": all_days_windows()}],
        "releases": [
            {"ecosystem": "heron", "package": "libz", "version": "1.0", "day": 0},
            {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0},
            {"ecosystem": "heron", "package": "libz", "version": "2.1", "day": 0},
            {"ecosystem": "heron", "package": "libz", "version": "3.0", "day": 0},
        ],
        "advisories": [
            {"ecosystem": "heron", "advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0", "fixed": "2.0"}], "severity": 100, "day": 0},
            {"ecosystem": "heron", "advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0", "fixed": "3.0"}], "severity": 90, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "yank", "ecosystem": "heron", "package": "libz",
             "version": "2.0"},
            {"day": 0, "kind": "freeze", "deployment_id": "d1", "from": 0, "until": 0,
             "by": "ops"},
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("heron", "libz", "1.0")]},
        ],
        "days": [0, 1, 2, 3],
        "slots": 1,
    }


def scenario_plain_per_slot():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 4,
             "windows": all_days_windows()},
            {"deployment_id": "d2", "team_id": "t1", "criticality": 4,
             "windows": all_days_windows()},
        ],
        "releases": [
            {"package": "libz", "version": "1.0.0", "day": 0},
            {"package": "libz", "version": "2.0.0", "day": 0},
            {"package": "libz", "version": "3.0.0", "day": 0},
        ],
        "advisories": [
            {"advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 100, "day": 0},
            {"advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}], "severity": 90, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("plain", "libz", "1.0.0")]},
            {"day": 0, "kind": "scan", "deployment_id": "d2",
             "packages": [("plain", "libz", "1.0.0")]},
        ],
        "days": [0, 1, 2, 3],
        "slots": 1,
    }


def scenario_skip_and_continue():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 4,
                         "windows": all_days_windows()}],
        "releases": [
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0},
            {"ecosystem": "wren", "package": "libz", "version": "2.0.0", "day": 0},
            {"ecosystem": "wren", "package": "libq", "version": "1.0.0", "day": 0},
            {"ecosystem": "wren", "package": "libq", "version": "2.0.0", "day": 0},
            {"ecosystem": "wren", "package": "libq", "version": "3.0.0", "day": 0},
        ],
        "advisories": [
            {"ecosystem": "wren", "advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}], "severity": 100, "day": 0},
            {"ecosystem": "wren", "advisory_id": "B1", "package": "libq",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 90, "day": 0},
            {"ecosystem": "wren", "advisory_id": "B2", "package": "libq",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}], "severity": 80, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("wren", "libz", "1.0.0"), ("wren", "libq", "1.0.0")]},
        ],
        "days": [0, 1],
        "slots": 1,
    }


def scenario_released_text():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 5,
                         "windows": all_days_windows()}],
        "releases": [
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0},
            {"ecosystem": "wren", "package": "libz", "version": "2.0.0+build.7", "day": 0},
            {"ecosystem": "wren", "package": "libz", "version": "3.0.0+meta", "day": 0},
        ],
        "advisories": [
            {"ecosystem": "wren", "advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 100, "day": 0},
            {"ecosystem": "wren", "advisory_id": "A2", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}], "severity": 90, "day": 0},
        ],
        "events": [
            {"day": 0, "kind": "scan", "deployment_id": "d1",
             "packages": [("wren", "libz", "1.0.0")]},
        ],
        "days": [0, 1, 2],
        "slots": 1,
    }


@pytest.mark.req("REQ-45")
def test_req45_policy_oldest_fit_skip_and_released_text_beat_policy(http, base_url):
    scenarios = [
        ("wren_nested", scenario_wren_nested()),
        ("heron_shared_slot", scenario_heron_shared_slot()),
        ("freeze_yank", scenario_freeze_yank()),
        ("plain_per_slot", scenario_plain_per_slot()),
        ("skip_and_continue", scenario_skip_and_continue()),
        ("released_text", scenario_released_text()),
    ]
    results = {}
    for name, scenario in scenarios:
        policy_loss, policy_daily, policy_plans = run_policy(scenario)
        service_loss, service_daily, service_plans = run_service(http, base_url, scenario)
        results[name] = (policy_loss, service_loss, policy_daily, policy_plans, service_plans)
        assert policy_loss > 0, name
        assert service_loss >= 0, name
        assert sum(service_daily) == service_loss, name
        assert service_loss < policy_loss, (name, service_loss, policy_loss,
                                            policy_daily, service_daily)

    pol_loss, svc_loss, pol_daily, pol_plans, svc_plans = results["wren_nested"]
    assert [(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in pol_plans[0][1]] == [("d1", "wren", "libz", "2.0.0")]
    assert [(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in pol_plans[1][1]] == [("d1", "wren", "libz", "3.0.0")]
    assert pol_daily[0] == 450 and pol_daily[1] == 0

    pol_loss, svc_loss, pol_daily, pol_plans, svc_plans = results["skip_and_continue"]
    assert [(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in pol_plans[0][1]] == [("d1", "wren", "libq", "2.0.0")]
    assert [(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in pol_plans[1][1]] == [("d1", "wren", "libq", "3.0.0")]

    pol_loss, svc_loss, pol_daily, pol_plans, svc_plans = results["released_text"]
    assert [(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in pol_plans[0][1]] == [("d1", "wren", "libz", "2.0.0+build.7")]
    for name, allowed in [("released_text", {"2.0.0+build.7", "3.0.0+meta"}),
                          ("wren_nested", {"2.0.0", "3.0.0"})]:
        _, _, _, _, service_plans = results[name]
        for day, ups in service_plans:
            for u in ups:
                assert u["version"] in allowed, (name, day, u)

    pol_loss, svc_loss, pol_daily, pol_plans, svc_plans = results["freeze_yank"]
    assert pol_plans[0][1] == []
    for day, ups in pol_plans + svc_plans:
        for u in ups:
            assert u["ecosystem"] == "heron" and u["package"] == "libz"
            assert not same("heron", u["version"], "2.0"), (day, u)
            assert order("heron", u["version"]) > order("heron", "1.0")
    for day, ups in svc_plans:
        if day == 0:
            assert ups == []

    pol_loss, svc_loss, pol_daily, pol_plans, svc_plans = results["heron_shared_slot"]
    for day, ups in pol_plans:
        if ups:
            assert cost_of(ups) <= 1
            assert len(ups) == 3
            assert len({u["version"] for u in ups}) == 1

    pol_loss, svc_loss, pol_daily, pol_plans, svc_plans = results["plain_per_slot"]
    assert len(pol_plans[0][1]) == 1
    assert len(pol_plans[1][1]) == 1
