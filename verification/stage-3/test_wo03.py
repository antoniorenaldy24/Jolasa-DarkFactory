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
    return http.post(base_url + path, json=body, headers=headers)


def get(http, base_url, path, token, params=None):
    headers = auth(token) if token is not None else {}
    return http.get(base_url + path, headers=headers, params=params)


def reset(http, base_url, body):
    return http.post(base_url + "/_test/reset", json=body, timeout=10)


def base_reset(deployments=None):
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}],
        "deployments": deployments or [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1",
        "scanner_token": "scan-1",
        "ops_token": "ops-1",
    }


def deps(ids, windows=None):
    return [{"deployment_id": did, "team_id": "t1", "criticality": 3,
             "windows": windows or [0, 1, 2, 3, 4, 5, 6]} for did in ids]


def release(http, base_url, pkg, version, day=0, ecosystem=None, requires=None):
    body = {"package": pkg, "version": version, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    if requires is not None:
        body["requires"] = requires
    return post(http, base_url, "/releases", "feed-1", body)


def advisory(http, base_url, aid, pkg, ranges, ecosystem=None, severity=50, day=0):
    body = {"advisory_id": aid, "package": pkg, "ranges": ranges,
            "severity": severity, "likelihood": 10, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/advisories", "feed-1", body)


def scan(http, base_url, dep, day, packages):
    entries = [{"ecosystem": e, "package": p, "version": v} for e, p, v in packages]
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1",
                {"day": day, "packages": entries})


def plan(http, base_url, day, slots):
    return post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots})


def yank(http, base_url, body):
    return post(http, base_url, "/yanks", "feed-1", body)


def freeze(http, base_url, token, body):
    return post(http, base_url, "/freezes", token, body)


def upgrade_set(plan_body):
    return {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in plan_body["upgrades"]}


def slot_groups(plan_body):
    groups = set()
    for u in plan_body["upgrades"]:
        if u["ecosystem"] == "plain":
            groups.add(("plain", u["deployment_id"], u["package"], u["version"]))
        else:
            groups.add((u["ecosystem"], u["package"], u["version"]))
    return groups


def req(pkg, introduced, fixed):
    return {"package": pkg, "range": {"introduced": introduced, "fixed": fixed}}


@pytest.mark.req("REQ-04")
def test_req04_dependency_consistent_plans_example_and_prior_constraints(http, base_url):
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
        ("wren", "libz", "1.0.0"),
        ("wren", "api", "1.0.0"),
        ("wren", "worker", "1.0.0"),
    ]).status_code == 200

    r7 = plan(http, base_url, 7, 3)
    assert r7.status_code == 201
    p7 = r7.json()["plan"]
    assert upgrade_set(p7) == {
        ("d1", "wren", "api", "2.0.0"),
        ("d1", "wren", "worker", "2.0.0"),
        ("d1", "wren", "libz", "1.1.0"),
    }
    assert len(p7["upgrades"]) == 3
    assert not any(u["package"] == "libz" and u["version"] == "2.0.0" for u in p7["upgrades"])

    r14 = plan(http, base_url, 14, 2)
    assert r14.status_code == 201
    assert r14.json()["plan"]["upgrades"] == []

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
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
        ("wren", "libz", "1.0.0"),
        ("wren", "api", "1.0.0"),
        ("wren", "worker", "1.0.0"),
    ]).status_code == 200
    r_only2 = plan(http, base_url, 7, 3)
    assert r_only2.status_code == 201
    assert r_only2.json()["plan"]["upgrades"] == []

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "app", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, None,
                   [req("libz", "1.5.0", "2.0.0")]).status_code == 201
    assert release(http, base_url, "libz", "1.5.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "app", "1.0.0")]).status_code == 200
    r_abs = plan(http, base_url, 7, 1)
    assert r_abs.status_code == 201
    assert r_abs.json()["plan"]["upgrades"] == []
    assert scan(http, base_url, "d1", 8, [
        ("plain", "app", "1.0.0"),
        ("plain", "libz", "1.5.0"),
    ]).status_code == 200
    r_pres = plan(http, base_url, 9, 1)
    assert r_pres.status_code == 201
    assert upgrade_set(r_pres.json()["plan"]) == {("d1", "plain", "app", "2.0.0")}
    assert len(r_pres.json()["plan"]["upgrades"]) == 1

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "app", "1.0.0", 0, None,
                   [req("libz", "1.0.0", "2.0.0")]).status_code == 201
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.5.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("plain", "app", "1.0.0"),
        ("plain", "libz", "1.0.0"),
    ]).status_code == 200
    r_block = plan(http, base_url, 7, 1)
    assert r_block.status_code == 201
    assert r_block.json()["plan"]["upgrades"] == []
    assert release(http, base_url, "libz", "1.5.0", 8).status_code == 201
    r_allow = plan(http, base_url, 9, 1)
    assert r_allow.status_code == 201
    assert upgrade_set(r_allow.json()["plan"]) == {("d1", "plain", "libz", "1.5.0")}

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.5.0", 0).status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, None,
                   [req("libz", "1.0.0", "2.0.0")]).status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, None,
                   [req("libz", "1.5.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("plain", "app", "1.0.0"),
        ("plain", "libz", "1.0.0"),
    ]).status_code == 200
    r_coord = plan(http, base_url, 7, 2)
    assert r_coord.status_code == 201
    assert upgrade_set(r_coord.json()["plan"]) == {
        ("d1", "plain", "app", "2.0.0"),
        ("d1", "plain", "libz", "1.5.0"),
    }
    assert len(r_coord.json()["plan"]["upgrades"]) == 2
    r_one = plan(http, base_url, 8, 1)
    assert r_one.status_code == 201
    assert r_one.json()["plan"]["upgrades"] == []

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


@pytest.mark.req("REQ-05")
def test_req05_dependency_compatible_sets_and_grouped_slot_limits(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.5.0", 0).status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, None,
                   [req("libz", "1.0.0", "2.0.0")]).status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, None,
                   [req("libz", "1.5.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("plain", "app", "1.0.0"),
        ("plain", "libz", "1.0.0"),
    ]).status_code == 200
    r1 = plan(http, base_url, 7, 1)
    assert r1.status_code == 201
    assert r1.json()["plan"]["upgrades"] == []
    r2 = plan(http, base_url, 8, 2)
    assert r2.status_code == 201
    p2 = r2.json()["plan"]
    assert upgrade_set(p2) == {
        ("d1", "plain", "app", "2.0.0"),
        ("d1", "plain", "libz", "1.5.0"),
    }
    assert len(p2["upgrades"]) == 2
    r3 = plan(http, base_url, 9, 3)
    assert r3.status_code == 201
    p3 = r3.json()["plan"]
    assert upgrade_set(p3) == {
        ("d1", "plain", "app", "2.0.0"),
        ("d1", "plain", "libz", "1.5.0"),
    }
    assert len(p3["upgrades"]) == 2
    assert len(slot_groups(p3)) == 2

    assert reset(http, base_url, base_reset(deps(["d1", "d2", "d3"]))).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "1.5.0", 0, "wren").status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, "wren",
                   [req("libz", "1.0.0", "2.0.0")]).status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, "wren",
                   [req("libz", "1.5.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "wren").status_code == 201
    for did in ("d1", "d2", "d3"):
        assert scan(http, base_url, did, 1, [
            ("wren", "app", "1.0.0"),
            ("wren", "libz", "1.0.0"),
        ]).status_code == 200

    g1 = plan(http, base_url, 7, 1)
    assert g1.status_code == 201
    assert g1.json()["plan"]["upgrades"] == []

    all_six = {
        (did, "wren", "app", "2.0.0") for did in ("d1", "d2", "d3")
    } | {
        (did, "wren", "libz", "1.5.0") for did in ("d1", "d2", "d3")
    }
    g2 = plan(http, base_url, 8, 2)
    assert g2.status_code == 201
    pg2 = g2.json()["plan"]
    assert upgrade_set(pg2) == all_six
    assert len(pg2["upgrades"]) == 6
    assert slot_groups(pg2) == {("wren", "app", "2.0.0"), ("wren", "libz", "1.5.0")}
    assert len(slot_groups(pg2)) == 2

    g3 = plan(http, base_url, 9, 3)
    assert g3.status_code == 201
    pg3 = g3.json()["plan"]
    assert upgrade_set(pg3) == all_six
    assert len(pg3["upgrades"]) == 6
    assert len(slot_groups(pg3)) == 2
    assert len(slot_groups(pg3)) < 3


def assert_plan_echo(resp, day, slots):
    assert resp.status_code == 201
    body = resp.json()
    assert "plan" in body
    p = body["plan"]
    assert p["day"] == day
    assert p["slots"] == slots
    assert isinstance(p["upgrades"], list)
    for u in p["upgrades"]:
        for k in ("deployment_id", "ecosystem", "package", "version"):
            assert k in u and isinstance(u[k], str)
    return p


@pytest.mark.req("REQ-04")
def test_req04_multiple_requirements_version_order_and_cross_deployment_independence(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.5.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert release(http, base_url, "util", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "util", "2.0.0", 0).status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "app", "3.0.0", 0, None, [
        req("libz", "1.5.0", "2.0.0"),
        req("util", "2.0.0", None),
    ]).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "3.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("plain", "app", "1.0.0"),
        ("plain", "libz", "1.0.0"),
        ("plain", "util", "1.0.0"),
    ]).status_code == 200
    p_two = assert_plan_echo(plan(http, base_url, 7, 2), 7, 2)
    assert p_two["upgrades"] == []
    p_three = assert_plan_echo(plan(http, base_url, 8, 3), 8, 3)
    assert upgrade_set(p_three) == {
        ("d1", "plain", "app", "3.0.0"),
        ("d1", "plain", "libz", "1.5.0"),
        ("d1", "plain", "util", "2.0.0"),
    }
    assert len(p_three["upgrades"]) == 3

    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ("1.0.0", "1.9.5", "1.10.0"):
        assert release(http, base_url, "libz", v, 0, "wren").status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, "wren",
                   [req("libz", "1.0.0", "1.10.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.9.5"}], "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("wren", "app", "1.0.0"),
        ("wren", "libz", "1.0.0"),
    ]).status_code == 200
    p_ord = assert_plan_echo(plan(http, base_url, 7, 1), 7, 1)
    assert upgrade_set(p_ord) == {("d1", "wren", "libz", "1.9.5")}
    assert not any(u["version"] == "1.10.0" for u in p_ord["upgrades"])

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.5.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, "wren",
                   [req("libz", "1.5.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("wren", "app", "1.0.0"),
        ("wren", "libz", "1.5.0+build.1"),
    ]).status_code == 200
    p_equiv = assert_plan_echo(plan(http, base_url, 7, 1), 7, 1)
    assert upgrade_set(p_equiv) == {("d1", "wren", "app", "2.0.0")}

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, None,
                   [req("libz", "1.0.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("plain", "app", "1.0.0"),
        ("plain", "libz", "1.0.0"),
    ]).status_code == 200
    assert scan(http, base_url, "d2", 1, [
        ("plain", "libz", "1.0.0"),
    ]).status_code == 200
    p_cross = assert_plan_echo(plan(http, base_url, 7, 2), 7, 2)
    ups_cross = p_cross["upgrades"]
    assert ("d2", "plain", "libz", "2.0.0") in upgrade_set(p_cross)
    assert not any(u["deployment_id"] == "d1" and u["package"] == "libz"
                   and u["version"] == "2.0.0" for u in ups_cross)
    assert not any(u["deployment_id"] == "d1" and u["package"] == "app" for u in ups_cross)


@pytest.mark.req("REQ-05")
def test_req05_multi_exposure_grouped_slots_and_set_only_closure(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.5.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, None,
                   [req("libz", "1.0.0", "2.0.0")]).status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, None,
                   [req("libz", "1.5.0", "2.0.0")]).status_code == 201
    assert release(http, base_url, "util", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "util", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert advisory(http, base_url, "A2", "util",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}]).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("plain", "app", "1.0.0"),
        ("plain", "libz", "1.0.0"),
        ("plain", "util", "1.0.0"),
    ]).status_code == 200
    p0 = assert_plan_echo(plan(http, base_url, 7, 0), 7, 0)
    assert p0["upgrades"] == []
    p3 = assert_plan_echo(plan(http, base_url, 8, 3), 8, 3)
    assert upgrade_set(p3) == {
        ("d1", "plain", "app", "2.0.0"),
        ("d1", "plain", "libz", "1.5.0"),
        ("d1", "plain", "util", "2.0.0"),
    }
    assert len(p3["upgrades"]) == 3
    assert len(slot_groups(p3)) == 3

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "1.5.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, "wren",
                   [req("libz", "1.5.0", "2.0.0")]).status_code == 201
    assert advisory(http, base_url, "A1", "app",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("wren", "app", "1.0.0"),
        ("wren", "libz", "1.0.0"),
    ]).status_code == 200
    p_one = assert_plan_echo(plan(http, base_url, 7, 1), 7, 1)
    assert p_one["upgrades"] == []
    p_set = assert_plan_echo(plan(http, base_url, 8, 2), 8, 2)
    assert upgrade_set(p_set) == {
        ("d1", "wren", "app", "2.0.0"),
        ("d1", "wren", "libz", "1.5.0"),
    }
    assert not any(u["version"] == "2.0.0" and u["package"] == "libz"
                   for u in p_set["upgrades"])
    assert len(slot_groups(p_set)) == 2
