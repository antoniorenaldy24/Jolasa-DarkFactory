import uuid

import pytest


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def ikey():
    return {"Idempotency-Key": "k-" + uuid.uuid4().hex}


def post(http, base_url, path, token, body, key=None):
    headers = {}
    if token is not None:
        headers.update(auth(token))
    headers.update(ikey() if key is None else {"Idempotency-Key": key})
    if body is None:
        headers["Content-Type"] = "application/json"
        return http.post(base_url + path, data="null", headers=headers)
    return http.post(base_url + path, json=body, headers=headers)


def get(http, base_url, path, token, params=None):
    headers = auth(token) if token is not None else {}
    return http.get(base_url + path, headers=headers, params=params)


def reset(http, base_url, body):
    return http.post(base_url + "/_test/reset", json=body, timeout=10)


def base_reset(deployments=None):
    return {
        "teams": [{"team_id": "t1", "token": "team-1"},
                  {"team_id": "t2", "token": "team-2"}],
        "deployments": deployments or [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1",
        "scanner_token": "scan-1",
        "ops_token": "ops-1",
    }


def release(http, base_url, pkg, version, day=0, ecosystem=None, requires=None, key=None):
    body = {"package": pkg, "version": version, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    if requires is not None:
        body["requires"] = requires
    return post(http, base_url, "/releases", "feed-1", body, key=key)


def advisory(http, base_url, aid, pkg, ranges, ecosystem=None, severity=50, day=0, key=None):
    body = {
        "advisory_id": aid, "package": pkg, "ranges": ranges,
        "severity": severity, "likelihood": 10, "day": day,
    }
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/advisories", "feed-1", body, key=key)


def scan(http, base_url, dep, day, packages, key=None):
    entries = [{"ecosystem": e, "package": p, "version": v} for e, p, v in packages]
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1",
                {"day": day, "packages": entries}, key=key)


def accept(http, base_url, body, token="ops-1", key=None):
    return post(http, base_url, "/acceptances", token, body, key=key)


def plan(http, base_url, day, slots, key=None):
    return post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots}, key=key)


def yank(http, base_url, body, key=None):
    return post(http, base_url, "/yanks", "feed-1", body, key=key)


def freeze(http, base_url, token, body, key=None):
    return post(http, base_url, "/freezes", token, body, key=key)


def upgrade_set(plan_body):
    return {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in plan_body["upgrades"]}


def dep_packages(resp):
    return [(p["ecosystem"], p["package"], p["version"])
            for p in resp.json()["deployment"]["packages"]]


def exposure_map(resp):
    return {(e["deployment_id"], e["advisory_id"]): e for e in resp.json()["exposures"]}


def exposures(http, base_url, token="ops-1"):
    r = get(http, base_url, "/exposures", token, params={"limit": 500})
    assert r.status_code == 200
    return exposure_map(r)


def req(pkg, introduced, fixed):
    return {"package": pkg, "range": {"introduced": introduced, "fixed": fixed}}


@pytest.mark.req("REQ-05")
def test_req05_rule4_excludes_exposure_accepted_on_plan_day(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "pkg", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "pkg", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "pkg",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "pkg", "1.0.0")]).status_code == 200
    unaccepted = plan(http, base_url, 5, 2)
    assert unaccepted.status_code == 201
    assert upgrade_set(unaccepted.json()["plan"]) == {
        ("d1", "plain", "pkg", "2.0.0"),
    }

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "pkg", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "pkg", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "pkg",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "pkg", "1.0.0")]).status_code == 200
    assert accept(http, base_url, {
        "deployment_id": "d1", "advisory_id": "A1", "until": 10, "day": 5,
    }).status_code == 201
    accepted = plan(http, base_url, 5, 2)
    assert accepted.status_code == 201
    assert accepted.json()["plan"]["upgrades"] == []

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "1.1.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "api", "1.0.0", 0, "wren",
                   [req("libz", None, "1.1.0")]).status_code == 201
    assert release(http, base_url, "api", "2.0.0", 0, "wren",
                   [req("libz", "1.1.0", None)]).status_code == 201
    assert release(http, base_url, "worker", "1.0.0", 0, "wren",
                   [req("libz", None, "1.1.0")]).status_code == 201
    assert release(http, base_url, "worker", "2.0.0", 0, "wren",
                   [req("libz", "1.1.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.1.0"}], "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
        ("wren", "worker", "1.0.0"),
    ]).status_code == 200
    dep_plan = plan(http, base_url, 7, 3)
    assert dep_plan.status_code == 201
    assert upgrade_set(dep_plan.json()["plan"]) == {
        ("d1", "wren", "api", "2.0.0"),
        ("d1", "wren", "worker", "2.0.0"),
        ("d1", "wren", "libz", "1.1.0"),
    }
    assert len(dep_plan.json()["plan"]["upgrades"]) == 3

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "1.1.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "api", "1.0.0", 0, "wren",
                   [req("libz", None, "1.1.0")]).status_code == 201
    assert release(http, base_url, "api", "2.0.0", 0, "wren",
                   [req("libz", "1.1.0", None)]).status_code == 201
    assert release(http, base_url, "worker", "1.0.0", 0, "wren",
                   [req("libz", None, "1.1.0")]).status_code == 201
    assert release(http, base_url, "worker", "2.0.0", 0, "wren",
                   [req("libz", "1.1.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.1.0"}], "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
        ("wren", "worker", "1.0.0"),
    ]).status_code == 200
    assert accept(http, base_url, {
        "deployment_id": "d1", "advisory_id": "A1", "until": 20, "day": 7,
    }).status_code == 201
    dep_accepted = plan(http, base_url, 7, 3)
    assert dep_accepted.status_code == 201
    assert dep_accepted.json()["plan"]["upgrades"] == []

    assert reset(http, base_url, base_reset([
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [1]},
    ])).status_code == 204
    for v in ("1.0", "2.0", "3.0"):
        assert release(http, base_url, "libz", v, 0, "heron").status_code == 201
    assert advisory(http, base_url, "AH", "libz",
                    [{"introduced": "1.0", "fixed": "3.0"}], "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("heron", "libz", "1.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("heron", "libz", "1.0")]).status_code == 200
    assert yank(http, base_url, {"ecosystem": "heron", "package": "libz",
                                 "version": "2.0", "day": 2}).status_code == 200
    r_win = plan(http, base_url, 7, 2)
    assert r_win.status_code == 201
    win_ups = r_win.json()["plan"]["upgrades"]
    assert {u["deployment_id"] for u in win_ups} == {"d1"}
    assert not any(u["version"] == "2.0" for u in win_ups)
    assert any(u["deployment_id"] == "d1" and u["ecosystem"] == "heron"
               and u["package"] == "libz" and u["version"] == "3.0" for u in win_ups)
    assert freeze(http, base_url, "ops-1",
                  {"deployment_id": "d1", "from": 8, "until": 8, "day": 7}).status_code == 201
    r_frz = plan(http, base_url, 8, 2)
    assert r_frz.status_code == 201
    frz_ups = r_frz.json()["plan"]["upgrades"]
    assert {u["deployment_id"] for u in frz_ups} == {"d2"}
    assert not any(u["version"] == "2.0" for u in frz_ups)
    assert any(u["deployment_id"] == "d2" and u["ecosystem"] == "heron"
               and u["package"] == "libz" and u["version"] == "3.0" for u in frz_ups)


@pytest.mark.req("REQ-37")
def test_req37_failed_upgrades_scanner_reports_actual_changes_only(http, base_url):
    deps = [
        {"deployment_id": did, "team_id": "t1", "criticality": 3,
         "windows": [0, 1, 2, 3, 4, 5, 6]} for did in ("d1", "d2", "d3")
    ]
    assert reset(http, base_url, base_reset(deps)).status_code == 204
    for pkg in ("alpha", "beta"):
        assert release(http, base_url, pkg, "1.0.0", 0).status_code == 201
        assert release(http, base_url, pkg, "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "alpha",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert advisory(http, base_url, "A2", "beta",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    for did in ("d1", "d2", "d3"):
        assert scan(http, base_url, did, 1, [
            ("plain", "alpha", "1.0.0"), ("plain", "beta", "1.0.0"),
        ]).status_code == 200
    r_plan = plan(http, base_url, 5, 6)
    assert r_plan.status_code == 201
    expected = {(did, "plain", pkg, "2.0.0")
                for did in ("d1", "d2", "d3") for pkg in ("alpha", "beta")}
    assert upgrade_set(r_plan.json()["plan"]) == expected
    assert len(r_plan.json()["plan"]["upgrades"]) == 6

    before = get(http, base_url, "/deployments/d1", "ops-1")
    assert before.status_code == 200
    assert before.json()["deployment"]["last_scan_day"] == 1
    assert dep_packages(before) == [("plain", "alpha", "1.0.0"), ("plain", "beta", "1.0.0")]
    exp0 = exposures(http, base_url)
    assert exp0[("d1", "A1")]["opened_day"] == 1
    assert exp0[("d1", "A2")]["opened_day"] == 1

    assert scan(http, base_url, "d1", 5, [
        ("plain", "alpha", "2.0.0"), ("plain", "beta", "2.0.0"),
    ]).status_code == 200
    d1 = get(http, base_url, "/deployments/d1", "ops-1")
    assert d1.status_code == 200
    assert d1.json()["deployment"]["last_scan_day"] == 5
    assert dep_packages(d1) == [("plain", "alpha", "2.0.0"), ("plain", "beta", "2.0.0")]
    exp1 = exposures(http, base_url)
    assert ("d1", "A1") not in exp1
    assert ("d1", "A2") not in exp1

    d2_before = get(http, base_url, "/deployments/d2", "ops-1")
    assert d2_before.json()["deployment"]["last_scan_day"] == 1
    assert dep_packages(d2_before) == [("plain", "alpha", "1.0.0"), ("plain", "beta", "1.0.0")]
    exp2 = exposures(http, base_url)
    assert exp2[("d2", "A1")]["opened_day"] == 1
    assert exp2[("d2", "A2")]["opened_day"] == 1
    assert scan(http, base_url, "d2", 5, [
        ("plain", "alpha", "1.0.0"), ("plain", "beta", "1.0.0"),
    ]).status_code == 200
    d2 = get(http, base_url, "/deployments/d2", "ops-1")
    assert d2.json()["deployment"]["last_scan_day"] == 5
    assert dep_packages(d2) == [("plain", "alpha", "1.0.0"), ("plain", "beta", "1.0.0")]
    exp3 = exposures(http, base_url)
    assert exp3[("d2", "A1")]["opened_day"] == 1
    assert exp3[("d2", "A2")]["opened_day"] == 1

    assert scan(http, base_url, "d3", 5, [
        ("plain", "alpha", "2.0.0"), ("plain", "beta", "1.0.0"),
    ]).status_code == 200
    d3 = get(http, base_url, "/deployments/d3", "ops-1")
    assert d3.json()["deployment"]["last_scan_day"] == 5
    assert dep_packages(d3) == [("plain", "alpha", "2.0.0"), ("plain", "beta", "1.0.0")]
    exp4 = exposures(http, base_url)
    assert ("d3", "A1") not in exp4
    assert exp4[("d3", "A2")]["opened_day"] == 1
    assert exp4[("d3", "A2")]["version"] == "1.0.0"

    assert reset(http, base_url, base_reset([
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
    ])).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "1.1.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "api", "1.0.0", 0, "wren",
                   [req("libz", None, "1.1.0")]).status_code == 201
    assert release(http, base_url, "api", "2.0.0", 0, "wren",
                   [req("libz", "1.1.0", None)]).status_code == 201
    assert release(http, base_url, "worker", "1.0.0", 0, "wren",
                   [req("libz", None, "1.1.0")]).status_code == 201
    assert release(http, base_url, "worker", "2.0.0", 0, "wren",
                   [req("libz", "1.1.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.1.0"}], "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
        ("wren", "worker", "1.0.0"),
    ]).status_code == 200
    dep_plan = plan(http, base_url, 7, 3)
    assert dep_plan.status_code == 201
    assert upgrade_set(dep_plan.json()["plan"]) == {
        ("d1", "wren", "api", "2.0.0"),
        ("d1", "wren", "worker", "2.0.0"),
        ("d1", "wren", "libz", "1.1.0"),
    }
    assert not any(u["package"] == "libz" and u["version"] == "2.0.0"
                   for u in dep_plan.json()["plan"]["upgrades"])
    assert scan(http, base_url, "d1", 7, [
        ("wren", "libz", "1.1.0"), ("wren", "api", "2.0.0"),
        ("wren", "worker", "2.0.0"),
    ]).status_code == 200
    after = get(http, base_url, "/deployments/d1", "ops-1")
    assert after.status_code == 200
    assert after.json()["deployment"]["last_scan_day"] == 7
    assert dep_packages(after) == [
        ("wren", "api", "2.0.0"), ("wren", "libz", "1.1.0"), ("wren", "worker", "2.0.0"),
    ]
    assert exposures(http, base_url) == {}
