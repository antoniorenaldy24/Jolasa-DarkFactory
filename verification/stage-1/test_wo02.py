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


def post_raw(http, base_url, path, token, data, ctype="application/json"):
    headers = {"Content-Type": ctype}
    if token is not None:
        headers.update(auth(token))
    headers.update(ikey())
    return http.post(base_url + path, data=data, headers=headers)


def get(http, base_url, path, token, params=None):
    headers = auth(token) if token is not None else {}
    return http.get(base_url + path, headers=headers, params=params)


def reset(http, base_url, body):
    return http.post(base_url + "/_test/reset", json=body, timeout=10)


def base_reset():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1",
        "scanner_token": "scan-1",
        "ops_token": "ops-1",
    }


def err_code(resp):
    return resp.json()["error"]["code"]


def setup(http, base_url, body=None):
    resp = reset(http, base_url, body or base_reset())
    assert resp.status_code == 204


def release(http, base_url, pkg, ver, day):
    return post(http, base_url, "/releases", "feed-1", {"package": pkg, "version": ver, "day": day})


def advisory(http, base_url, aid, pkg, ranges, sev, day, lik=10):
    return post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": aid, "package": pkg, "ranges": ranges,
        "severity": sev, "likelihood": lik, "day": day})


def scan(http, base_url, did, day, pkgs):
    return post(http, base_url, f"/deployments/{did}/scans", "scan-1",
                {"day": day, "packages": [{"package": p, "version": v} for p, v in pkgs]})


def open_exposures(http, base_url, token="ops-1", params=None):
    r = get(http, base_url, "/exposures", token, params=params)
    assert r.status_code == 200
    return r.json()


@pytest.mark.req("REQ-01")
def test_req01_http_only_and_no_out_of_scope_side_effects(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0, lik=1000).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200

    adv = get(http, base_url, "/advisories/A1", "ops-1")
    assert adv.status_code == 200
    assert adv.json()["advisory"]["exploited_day"] is None

    for path in ["/fleet", "/scan", "/notify", "/install", "/vulnerabilities", "/exploits"]:
        r = get(http, base_url, path, "ops-1")
        assert r.status_code in (404, 405)
        r2 = post(http, base_url, path, "ops-1", {"day": 1})
        assert r2.status_code in (404, 405)


@pytest.mark.req("REQ-02")
def test_req02_installed_is_latest_scan_only(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "1.1.0", 0)
    release(http, base_url, "other", "1.0.0", 0)
    advisory(http, base_url, "ADV", "libz", [{"introduced": "1.0.0", "fixed": "1.1.0"}], 50, 0)

    r = scan(http, base_url, "d1", 1, [("libz", "1.0.0")])
    assert r.status_code == 200
    sp = r.json()["deployment"]["packages"]
    assert len(sp) == 1
    assert sp[0]["package"] == "libz"
    assert sp[0]["version"] == "1.0.0"
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    assert dep.status_code == 200
    dp = dep.json()["deployment"]["packages"]
    assert len(dp) == 1
    assert dp[0]["package"] == "libz"
    assert dp[0]["version"] == "1.0.0"
    exp = open_exposures(http, base_url)
    assert any(e["deployment_id"] == "d1" and e["advisory_id"] == "ADV"
               and e["version"] == "1.0.0" for e in exp["exposures"])

    plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5})
    assert plan.status_code == 201
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    dp2 = dep.json()["deployment"]["packages"]
    assert len(dp2) == 1
    assert dp2[0]["package"] == "libz"
    assert dp2[0]["version"] == "1.0.0"

    r = scan(http, base_url, "d1", 3, [("libz", "1.1.0"), ("other", "1.0.0")])
    assert r.status_code == 200
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    pkgs = dep.json()["deployment"]["packages"]
    assert {"package": "libz", "version": "1.1.0"} in pkgs
    assert {"package": "other", "version": "1.0.0"} in pkgs
    assert {"package": "libz", "version": "1.0.0"} not in pkgs
    exp = open_exposures(http, base_url)
    assert not any(e["deployment_id"] == "d1" and e["advisory_id"] == "ADV"
                   for e in exp["exposures"])

    r = scan(http, base_url, "d1", 4, [])
    assert r.status_code == 200
    assert get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["packages"] == []
    exp = open_exposures(http, base_url)
    assert not any(e["deployment_id"] == "d1" for e in exp["exposures"])

    r = scan(http, base_url, "d1", 5, [("libz", "1.0.0")])
    assert r.status_code == 200
    rp = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["packages"]
    assert len(rp) == 1
    assert rp[0]["package"] == "libz"
    assert rp[0]["version"] == "1.0.0"
    exp = open_exposures(http, base_url)
    assert any(e["deployment_id"] == "d1" and e["advisory_id"] == "ADV" for e in exp["exposures"])


@pytest.mark.req("REQ-03")
def test_req03_exposure_iff_latest_scan_contains_package_in_range(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": f"d{i}", "team_id": "t1", "criticality": 3, "windows": [0]}
        for i in range(1, 10)
    ]
    setup(http, base_url, body)
    for p in ["p-closed", "p-intro", "p-fix", "p-multi", "p-other"]:
        for v in ["0.9.0", "1.0.0", "1.0.5", "1.1.0", "1.2.0", "2.0.0", "3.0.0"]:
            assert release(http, base_url, p, v, 0).status_code == 201
    advisory(http, base_url, "A-CLOSED", "p-closed", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    advisory(http, base_url, "A-INTRO", "p-intro", [{"introduced": None, "fixed": "1.0.0"}], 50, 0)
    advisory(http, base_url, "A-FIX", "p-fix", [{"introduced": "1.0.0", "fixed": None}], 50, 0)
    advisory(http, base_url, "A-MULTI", "p-multi",
             [{"introduced": "1.0.0", "fixed": "1.1.0"}, {"introduced": "2.0.0", "fixed": None}], 50, 0)

    def pairs_now():
        return {(e["deployment_id"], e["advisory_id"])
                for e in open_exposures(http, base_url)["exposures"]}

    # Day 1: open exposures for deployments whose latest scan holds the package in range.
    scan(http, base_url, "d1", 1, [("p-closed", "1.0.0")])
    scan(http, base_url, "d2", 1, [("p-closed", "2.0.0")])
    scan(http, base_url, "d3", 1, [("p-intro", "0.9.0")])
    scan(http, base_url, "d4", 1, [("p-intro", "1.0.0")])
    scan(http, base_url, "d5", 1, [("p-fix", "1.0.0")])
    scan(http, base_url, "d6", 1, [("p-multi", "1.1.0")])
    scan(http, base_url, "d7", 1, [("p-closed", "1.2.0"), ("p-other", "1.0.0")])
    scan(http, base_url, "d8", 1, [("p-closed", "1.0.0")])
    scan(http, base_url, "d9", 1, [("p-closed", "1.0.0")])

    pairs = pairs_now()
    assert ("d1", "A-CLOSED") in pairs
    assert ("d2", "A-CLOSED") not in pairs
    assert ("d3", "A-INTRO") in pairs
    assert ("d4", "A-INTRO") not in pairs
    assert ("d5", "A-FIX") in pairs
    assert ("d6", "A-MULTI") not in pairs
    assert ("d7", "A-CLOSED") in pairs
    assert ("d8", "A-CLOSED") in pairs
    assert ("d9", "A-CLOSED") in pairs

    # Day 2: a newer scan that keeps other packages but removes the advisory
    # package closes the exposure; so does one moving outside every range.
    scan(http, base_url, "d6", 2, [("p-multi", "1.0.5")])
    scan(http, base_url, "d7", 2, [("p-other", "1.0.0")])
    scan(http, base_url, "d8", 2, [])
    scan(http, base_url, "d9", 2, [("p-closed", "2.0.0")])
    assert ("d6", "A-MULTI") in pairs_now()
    assert ("d7", "A-CLOSED") not in pairs_now()
    assert ("d8", "A-CLOSED") not in pairs_now()
    assert ("d9", "A-CLOSED") not in pairs_now()

    # An earlier in-range scan is stale and must not restore closed exposures.
    stale_d7 = scan(http, base_url, "d7", 1, [("p-closed", "1.2.0"), ("p-other", "1.0.0")])
    assert stale_d7.status_code == 409
    assert err_code(stale_d7) == "stale_time"
    stale_d9 = scan(http, base_url, "d9", 1, [("p-closed", "1.0.0")])
    assert stale_d9.status_code == 409
    assert err_code(stale_d9) == "stale_time"
    assert ("d7", "A-CLOSED") not in pairs_now()
    assert ("d9", "A-CLOSED") not in pairs_now()

    # Multi-range: inside the second range keeps the exposure open.
    scan(http, base_url, "d6", 3, [("p-multi", "2.0.0")])
    assert ("d6", "A-MULTI") in pairs_now()
    scan(http, base_url, "d6", 4, [("p-multi", "3.0.0")])
    assert ("d6", "A-MULTI") in pairs_now()
    scan(http, base_url, "d6", 5, [("p-multi", "0.9.0")])
    assert ("d6", "A-MULTI") not in pairs_now()
    stale_d6 = scan(http, base_url, "d6", 4, [("p-multi", "2.0.0")])
    assert stale_d6.status_code == 409
    assert err_code(stale_d6) == "stale_time"
    assert ("d6", "A-MULTI") not in pairs_now()


@pytest.mark.req("REQ-07")
def test_req07_exact_days_and_existing_references(http, base_url):
    setup(http, base_url)
    big = 2 ** 31
    r = release(http, base_url, "libz", "1.0.0", big)
    assert r.status_code == 201
    assert r.json()["release"]["day"] == big
    lower = release(http, base_url, "libz", "1.1.0", big - 1)
    assert lower.status_code == 409
    assert err_code(lower) == "stale_time"
    higher = release(http, base_url, "libz", "1.1.0", big + 1)
    assert higher.status_code == 201
    assert higher.json()["release"]["day"] == big + 1

    bad = release(http, base_url, "pbad", "1.0.0", 1.0)
    assert bad.status_code == 422
    assert err_code(bad) == "validation_failed"
    bad = release(http, base_url, "pbad", "1.0.0", True)
    assert bad.status_code == 422
    assert err_code(bad) == "validation_failed"

    unknown_scan = scan(http, base_url, "ghost", big + 2, [])
    assert unknown_scan.status_code == 404
    assert err_code(unknown_scan) == "not_found"
    unknown_change = post(http, base_url, "/deployments/ghost/changes", "ops-1",
                          {"day": big + 2, "criticality": 3})
    assert unknown_change.status_code == 404
    assert err_code(unknown_change) == "not_found"
    unknown_team = post(http, base_url, "/tokens", "ops-1",
                        {"team_id": "ghost", "token": "ghost-tok", "day": big + 2})
    assert unknown_team.status_code == 404
    assert err_code(unknown_team) == "not_found"


@pytest.mark.req("REQ-08")
def test_req08_state_survives_abrupt_restart(http, base_url, df_restart):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "1.2.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], 75, 0)
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200
    flag = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 2})
    assert flag.status_code == 200
    plan = post(http, base_url, "/plans", "ops-1", {"day": 3, "slots": 5})
    assert plan.status_code == 201
    assert plan.json()["plan"]["day"] == 3

    df_restart(timeout=75.0)

    dup = release(http, base_url, "libz", "1.0.0", 3)
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"
    adv = get(http, base_url, "/advisories/A1", "ops-1")
    assert adv.status_code == 200
    a = adv.json()["advisory"]
    assert a["published_day"] == 0
    assert a["exploited_day"] == 2
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    assert dep.status_code == 200
    rp = dep.json()["deployment"]["packages"]
    assert len(rp) == 1
    assert rp[0]["package"] == "libz"
    assert rp[0]["version"] == "1.0.0"
    exp = open_exposures(http, base_url)
    row = [e for e in exp["exposures"]
           if e["deployment_id"] == "d1" and e["advisory_id"] == "A1"]
    assert len(row) == 1
    assert row[0]["opened_day"] == 1
    assert row[0]["fix_by"] == 31
    assert row[0]["exploited"] is True

    stale = release(http, base_url, "newpkg", "1.0.0", 2)
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"
    repeat_plan = post(http, base_url, "/plans", "ops-1", {"day": 3, "slots": 1})
    assert repeat_plan.status_code == 409
    assert err_code(repeat_plan) == "already_planned"
    still_ok = release(http, base_url, "newpkg", "1.0.0", 3)
    assert still_ok.status_code == 201


@pytest.mark.req("REQ-10")
def test_req10_windows_mod_seven_in_plans(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [1, 2, 3, 4, 5, 6]},
    ]
    setup(http, base_url, body)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "1.1.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "1.1.0"}], 50, 0)
    assert scan(http, base_url, "d1", 0, [("libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 0, [("libz", "1.0.0")]).status_code == 200

    for day in [1, 2, 3, 4, 5, 6, 7, 10]:
        r = post(http, base_url, "/plans", "ops-1", {"day": day, "slots": 5})
        assert r.status_code == 201
        ups = r.json()["plan"]["upgrades"]
        ids = {u["deployment_id"] for u in ups}
        mod = day % 7
        if mod in (0, 3):
            assert "d1" in ids
            assert all(u["version"] == "1.1.0" for u in ups if u["deployment_id"] == "d1")
        else:
            assert "d1" not in ids
        if mod in (1, 2, 3, 4, 5, 6):
            assert "d2" in ids
        else:
            assert "d2" not in ids


@pytest.mark.req("REQ-12")
def test_req12_range_boundaries_invalid_ranges_and_latest_scan(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d4", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d5", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d6", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d7", "team_id": "t1", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body)
    for p in ["pa", "pb", "pc"]:
        for v in ["0.0.0", "1.0.0", "1.5.0", "2.0.0", "3.0.0", "9.9.9"]:
            assert release(http, base_url, p, v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "pa", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "A2", "pb", [{"introduced": None, "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "A3", "pc", [{"introduced": "1.5.0", "fixed": None}], 50, 0).status_code == 201

    def pairs_now():
        return {(e["deployment_id"], e["advisory_id"])
                for e in open_exposures(http, base_url)["exposures"]}

    scan(http, base_url, "d1", 1, [("pa", "1.0.0")])
    scan(http, base_url, "d2", 1, [("pa", "1.5.0")])
    scan(http, base_url, "d3", 1, [("pa", "2.0.0")])
    scan(http, base_url, "d4", 1, [("pa", "3.0.0")])
    scan(http, base_url, "d5", 1, [("pb", "0.0.0")])
    scan(http, base_url, "d6", 1, [("pb", "2.0.0")])
    scan(http, base_url, "d7", 1, [("pc", "1.5.0")])

    pairs = pairs_now()
    assert ("d1", "A1") in pairs
    assert ("d2", "A1") in pairs
    assert ("d3", "A1") not in pairs
    assert ("d4", "A1") not in pairs
    assert ("d5", "A2") in pairs
    assert ("d6", "A2") not in pairs
    assert ("d7", "A3") in pairs

    # A later scan without the target package closes its former in-range exposure.
    scan(http, base_url, "d1", 2, [("pc", "1.0.0")])
    pairs = pairs_now()
    assert ("d1", "A1") not in pairs
    assert ("d1", "A3") not in pairs

    # 9.9.9 is at/above introduced 1.5.0 with fixed null: still inside the range.
    scan(http, base_url, "d7", 3, [("pc", "9.9.9")])
    assert ("d7", "A3") in pairs_now()
    # A later scan without the target package closes it.
    scan(http, base_url, "d7", 4, [("pa", "0.0.0")])
    assert ("d7", "A3") not in pairs_now()

    bad_ranges = [
        [{"introduced": "2.0.0", "fixed": "2.0.0"}],
        [{"introduced": "2.0.0", "fixed": "1.0.0"}],
        [{"introduced": "1.10.0", "fixed": "1.9.0"}],
        [{"introduced": "1.0.0", "fixed": "1.0"}],
        [{"introduced": "1.0.0"}],
        [{"fixed": "2.0.0"}],
        [{"introduced": "1.0.0", "fixed": "2.0.0", "extra": 1}],
    ]
    for i, ranges in enumerate(bad_ranges):
        r = advisory(http, base_url, f"BAD{i}", "pa", ranges, 50, 5)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"
    ok = advisory(http, base_url, "GOODNUM", "pa",
                  [{"introduced": "1.9.0", "fixed": "1.10.0"}], 50, 5)
    assert ok.status_code == 201


@pytest.mark.req("REQ-13")
def test_req13_name_id_grammars_and_string_ordering(http, base_url):
    setup(http, base_url)
    for good in ["a", "0", "libz", "a-b-c", "a" + "b" * 63]:
        r = release(http, base_url, good, "1.0.0", 0)
        assert r.status_code == 201
    for bad in ["Libz", "-libz", "lib_z", "", "a" + "b" * 64, "lib z", "lib.z", "libz\n", "lib\u00e9"]:
        r = release(http, base_url, bad, "1.0.0", 0)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    long_id = "A" + "b" * 63
    ok = advisory(http, base_url, long_id, "libz",
                  [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    assert ok.status_code == 201
    ok2 = advisory(http, base_url, "a.b_c:d-e", "libz",
                   [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    assert ok2.status_code == 201
    for bad_id in ["", "A" + "b" * 64, "a b", "a/b", "a@b", "a\u00e9", "a\nb"]:
        r = advisory(http, base_url, bad_id, "libz",
                     [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    for bad_team in ["", "t 1", "t/1", "t" * 65, "t\u00e9"]:
        body = base_reset()
        body["teams"] = [{"team_id": bad_team, "token": "ttok"}]
        body["deployments"] = []
        r = reset(http, base_url, body)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"
    for bad_dep in ["", "d 1", "d/1", "d" * 65]:
        body = base_reset()
        body["deployments"] = [{"deployment_id": bad_dep, "team_id": "t1", "criticality": 3, "windows": [0]}]
        r = reset(http, base_url, body)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d10", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "D1", "team_id": "t1", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body)
    for p in ["a0", "a-b", "a1", "lib2", "lib10"]:
        assert release(http, base_url, p, "1.0.0", 0).status_code == 201
    pkgs = [("a0", "1.0.0"), ("a-b", "1.0.0"), ("a1", "1.0.0"), ("lib2", "1.0.0"), ("lib10", "1.0.0")]
    for d in ["d2", "d10", "D1"]:
        scan(http, base_url, d, 1, pkgs)
    dep = get(http, base_url, "/deployments/d10", "ops-1")
    assert [p["package"] for p in dep.json()["deployment"]["packages"]] == [
        "a-b", "a0", "a1", "lib10", "lib2"]

    advisory(http, base_url, "A2", "a-b", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 1)
    advisory(http, base_url, "A10", "a-b", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 1)
    exp = open_exposures(http, base_url)["exposures"]
    keys = [(e["deployment_id"], e["advisory_id"]) for e in exp]
    assert keys == [("D1", "A10"), ("D1", "A2"), ("d10", "A10"), ("d10", "A2"),
                    ("d2", "A10"), ("d2", "A2")]


@pytest.mark.req("REQ-15")
def test_req15_error_envelope_validation_classes_and_unknown_ids(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)

    def check_422(resp):
        assert resp.status_code == 422
        body = resp.json()
        assert set(body.keys()) == {"error"}
        assert set(body["error"].keys()) == {"code", "message"}
        assert body["error"]["code"] == "validation_failed"
        assert isinstance(body["error"]["message"], str)
        assert body["error"]["message"] != ""

    check_422(post_raw(http, base_url, "/releases", "feed-1", "{not json"))
    check_422(post_raw(http, base_url, "/releases", "feed-1", "null"))
    check_422(post_raw(http, base_url, "/releases", "feed-1", "[]"))
    check_422(post(http, base_url, "/releases", "feed-1", {"package": "libz", "day": 0}))
    check_422(post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": "0"}))
    check_422(post(http, base_url, "/releases", "feed-1",
                   {"package": "libz", "version": "1.0.0", "day": 0, "unknown": 1}))
    check_422(post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "X1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0", "extra": 1}],
        "severity": 50, "likelihood": 10, "day": 0}))
    check_422(post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "X2", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0, "extra": 1}))
    check_422(post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 1, "packages": [{"package": "libz", "version": "1.0.0", "extra": 1}]}))
    check_422(post(http, base_url, "/deployments/d1/scans", "scan-1", {"day": 1, "packages": "no"}))
    check_422(post(http, base_url, "/plans", "ops-1", {"day": 1, "slots": 2, "extra": 1}))
    reset_extra = base_reset()
    reset_extra["extra"] = 1
    r = reset(http, base_url, reset_extra)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_failed"

    for method, path, tok, body in [
        ("POST", "/advisories/GHOST/exploited", "feed-1", {"day": 1}),
        ("POST", "/deployments/GHOST/scans", "scan-1", {"day": 1, "packages": []}),
        ("POST", "/deployments/GHOST/changes", "ops-1", {"day": 1, "criticality": 3}),
        ("GET", "/advisories/GHOST", "ops-1", None),
        ("GET", "/deployments/GHOST", "ops-1", None),
    ]:
        if method == "POST":
            r = post(http, base_url, path, tok, body)
        else:
            r = get(http, base_url, path, tok)
        assert r.status_code == 404
        eb = r.json()
        assert set(eb.keys()) == {"error"}
        assert set(eb["error"].keys()) == {"code", "message"}
        assert eb["error"]["code"] == "not_found"
        assert isinstance(eb["error"]["message"], str)
        assert eb["error"]["message"] != ""


@pytest.mark.req("REQ-16")
def test_req16_validation_order_first_failure_wins(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)

    no_tok = post(http, base_url, "/deployments/GHOST/changes", None, {"day": "bad"})
    assert no_tok.status_code == 401
    assert err_code(no_tok) == "unauthenticated"
    unk_tok = post(http, base_url, "/deployments/GHOST/changes", "bogus", {"day": "bad"})
    assert unk_tok.status_code == 401
    assert err_code(unk_tok) == "unauthenticated"

    feed_on_ghost = post(http, base_url, "/deployments/GHOST/changes", "feed-1", {"day": "bad"})
    assert feed_on_ghost.status_code == 403
    assert err_code(feed_on_ghost) == "forbidden"
    team_on_adv = get(http, base_url, "/advisories/GHOST", "team-1")
    assert team_on_adv.status_code == 403
    assert err_code(team_on_adv) == "forbidden"
    scan_on_tokens = post(http, base_url, "/tokens", "scan-1", {"bad": True})
    assert scan_on_tokens.status_code == 403
    assert err_code(scan_on_tokens) == "forbidden"

    ops_ghost_badbody = post(http, base_url, "/deployments/GHOST/changes", "ops-1", {"day": "bad"})
    assert ops_ghost_badbody.status_code == 404
    assert err_code(ops_ghost_badbody) == "not_found"
    feed_ghost_badbody = post(http, base_url, "/advisories/GHOST/exploited", "feed-1", {"day": -1})
    assert feed_ghost_badbody.status_code == 404
    assert err_code(feed_ghost_badbody) == "not_found"
    scan_ghost_malformed = post(http, base_url, "/deployments/GHOST/scans", "scan-1", {})
    assert scan_ghost_malformed.status_code == 404
    assert err_code(scan_ghost_malformed) == "not_found"

    release(http, base_url, "tick", "1.0.0", 10)
    body_vs_stale = post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 5})
    assert body_vs_stale.status_code == 422
    assert err_code(body_vs_stale) == "validation_failed"
    badpkg_vs_stale = post(http, base_url, "/releases", "feed-1",
                           {"package": "BAD NAME", "version": "1.0.0", "day": 5})
    assert badpkg_vs_stale.status_code == 422
    assert err_code(badpkg_vs_stale) == "validation_failed"

    scan_unknown_rel = post(http, base_url, "/deployments/d1/scans", "scan-1",
                            {"day": 10, "packages": [{"package": "libz", "version": "9.9.9"}]})
    assert scan_unknown_rel.status_code == 409
    assert err_code(scan_unknown_rel) == "unknown_release"
    scan_stale_vs_state = post(http, base_url, "/deployments/d1/scans", "scan-1",
                               {"day": 5, "packages": [{"package": "libz", "version": "9.9.9"}]})
    assert scan_stale_vs_state.status_code == 409
    assert err_code(scan_stale_vs_state) == "stale_time"

    dup_adv_stale = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 5})
    assert dup_adv_stale.status_code == 409
    assert err_code(dup_adv_stale) == "stale_time"

    plan_day_10 = post(http, base_url, "/plans", "ops-1", {"day": 10, "slots": 0})
    assert plan_day_10.status_code == 201
    plan_dup_same_day = post(http, base_url, "/plans", "ops-1", {"day": 10, "slots": 1})
    assert plan_dup_same_day.status_code == 409
    assert err_code(plan_dup_same_day) == "already_planned"
    release(http, base_url, "tick2", "1.0.0", 11)
    plan_stale_vs_dup = post(http, base_url, "/plans", "ops-1", {"day": 10, "slots": 1})
    assert plan_stale_vs_dup.status_code == 409
    assert err_code(plan_stale_vs_dup) == "stale_time"


@pytest.mark.req("REQ-23")
def test_req23_token_selection_unknown_team_and_reuse(http, base_url):
    setup(http, base_url)
    ok_feed = post(http, base_url, "/tokens", "ops-1", {"role": "feed", "token": "nf1", "day": 0})
    assert ok_feed.status_code == 200
    ok_scan = post(http, base_url, "/tokens", "ops-1", {"role": "scanner", "token": "ns1", "day": 0})
    assert ok_scan.status_code == 200
    ok_team = post(http, base_url, "/tokens", "ops-1", {"team_id": "t1", "token": "nt1", "day": 0})
    assert ok_team.status_code == 200
    assert ok_team.json()["token"]["team_id"] == "t1"

    bads = [
        {"token": "x1", "day": 0},
        {"role": "feed", "team_id": "t1", "token": "x2", "day": 0},
        {"role": "ops", "token": "x3", "day": 0},
        {"role": "admin", "token": "x4", "day": 0},
        {"role": 1, "token": "x5", "day": 0},
        {"team_id": 1, "token": "x6", "day": 0},
        {"role": "feed", "day": 0},
        {"role": "feed", "token": "", "day": 0},
        {"role": "feed", "token": 5, "day": 0},
        {"role": "feed", "token": "x7", "day": -1},
        {"role": "feed", "token": "x8"},
        {"role": "feed", "token": "x9", "day": 0, "extra": 1},
    ]
    for bad in bads:
        r = post(http, base_url, "/tokens", "ops-1", bad)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    unknown = post(http, base_url, "/tokens", "ops-1",
                   {"team_id": "ghost", "token": "g1", "day": 0})
    assert unknown.status_code == 404
    assert err_code(unknown) == "not_found"

    for taken in ["feed-1", "scan-1", "ops-1", "team-1", "team-2", "nf1", "ns1", "nt1"]:
        r = post(http, base_url, "/tokens", "ops-1", {"team_id": "t2", "token": taken, "day": 0})
        assert r.status_code == 409
        assert err_code(r) == "token_taken"
    cross = post(http, base_url, "/tokens", "ops-1", {"role": "feed", "token": "team-2", "day": 0})
    assert cross.status_code == 409
    assert err_code(cross) == "token_taken"

    rot = post(http, base_url, "/tokens", "ops-1", {"team_id": "t1", "token": "team-1b", "day": 1})
    assert rot.status_code == 200
    old_again = post(http, base_url, "/tokens", "ops-1", {"team_id": "t1", "token": "team-1", "day": 1})
    assert old_again.status_code == 409
    assert err_code(old_again) == "token_taken"
    current_again = post(http, base_url, "/tokens", "ops-1", {"team_id": "t1", "token": "team-1b", "day": 1})
    assert current_again.status_code == 409
    assert err_code(current_again) == "token_taken"
    new_rot = post(http, base_url, "/tokens", "ops-1", {"team_id": "t1", "token": "team-1c", "day": 2})
    assert new_rot.status_code == 200


@pytest.mark.req("REQ-24")
def test_req24_rotation_invalidates_old_and_preserves_caller_and_team_boundary(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0.0")]).status_code == 200
    pairs = {(e["deployment_id"], e["advisory_id"])
             for e in open_exposures(http, base_url)["exposures"]}
    assert {("d1", "A1"), ("d2", "A1")} <= pairs

    rot_feed = post(http, base_url, "/tokens", "ops-1", {"role": "feed", "token": "feed-2", "day": 1})
    assert rot_feed.status_code == 200
    assert rot_feed.json()["token"]["day"] == 1
    assert "feed-2" not in rot_feed.text
    assert "token" not in rot_feed.json()["token"]
    old_feed = post(http, base_url, "/releases", "feed-1",
                    {"package": "p2", "version": "1.0.0", "day": 1})
    assert old_feed.status_code == 401
    assert err_code(old_feed) == "unauthenticated"
    old_feed_wrong_role = post(http, base_url, "/tokens", "feed-1",
                               {"team_id": "t1", "token": "z1", "day": 1})
    assert old_feed_wrong_role.status_code == 401
    assert err_code(old_feed_wrong_role) == "unauthenticated"
    new_feed = post(http, base_url, "/releases", "feed-2",
                    {"package": "p2", "version": "1.0.0", "day": 1})
    assert new_feed.status_code == 201
    new_feed_wrong = post(http, base_url, "/tokens", "feed-2",
                          {"team_id": "t1", "token": "z2", "day": 1})
    assert new_feed_wrong.status_code == 403
    assert err_code(new_feed_wrong) == "forbidden"

    rot_scan = post(http, base_url, "/tokens", "ops-1",
                    {"role": "scanner", "token": "scan-2", "day": 1})
    assert rot_scan.status_code == 200
    assert "scan-2" not in rot_scan.text
    assert "token" not in rot_scan.json()["token"]
    old_scan = post(http, base_url, "/deployments/d1/scans", "scan-1",
                    {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}]})
    assert old_scan.status_code == 401
    assert err_code(old_scan) == "unauthenticated"
    new_scan = post(http, base_url, "/deployments/d1/scans", "scan-2",
                    {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}]})
    assert new_scan.status_code == 200

    rot_team = post(http, base_url, "/tokens", "ops-1",
                    {"team_id": "t1", "token": "team-1b", "day": 1})
    assert rot_team.status_code == 200
    assert rot_team.json()["token"]["team_id"] == "t1"
    assert rot_team.json()["token"]["day"] == 1
    assert "team-1b" not in rot_team.text
    assert "token" not in rot_team.json()["token"]
    old_team = get(http, base_url, "/deployments/d1", "team-1")
    assert old_team.status_code == 401
    assert err_code(old_team) == "unauthenticated"
    new_team = get(http, base_url, "/deployments/d1", "team-1b")
    assert new_team.status_code == 200
    assert new_team.json()["deployment"]["deployment_id"] == "d1"
    own_exps = get(http, base_url, "/exposures", "team-1b", params={"deployment_id": "d1"})
    assert own_exps.status_code == 200
    own_ids = {(e["deployment_id"], e["advisory_id"]) for e in own_exps.json()["exposures"]}
    assert ("d1", "A1") in own_ids
    assert ("d2", "A1") not in own_ids
    new_team_wrong = get(http, base_url, "/exposures", "team-1b", params={"deployment_id": "d2"})
    assert new_team_wrong.status_code == 404
    assert err_code(new_team_wrong) == "not_found"
    new_team_wrong_dep = get(http, base_url, "/deployments/d2", "team-1b")
    assert new_team_wrong_dep.status_code == 404
    assert err_code(new_team_wrong_dep) == "not_found"

    rot_team2 = post(http, base_url, "/tokens", "ops-1",
                     {"team_id": "t2", "token": "team-2b", "day": 1})
    assert rot_team2.status_code == 200
    assert "team-2b" not in rot_team2.text
    assert "token" not in rot_team2.json()["token"]
    old_team2 = get(http, base_url, "/deployments/d2", "team-2")
    assert old_team2.status_code == 401
    assert err_code(old_team2) == "unauthenticated"
    t2_own = get(http, base_url, "/exposures", "team-2b", params={"deployment_id": "d2"})
    assert t2_own.status_code == 200
    assert ("d2", "A1") in {(e["deployment_id"], e["advisory_id"])
                            for e in t2_own.json()["exposures"]}
    t2_wrong = get(http, base_url, "/exposures", "team-2b", params={"deployment_id": "d1"})
    assert t2_wrong.status_code == 404
    assert err_code(t2_wrong) == "not_found"

    rot_feed2 = post(http, base_url, "/tokens", "ops-1",
                     {"role": "feed", "token": "feed-3", "day": 1})
    assert rot_feed2.status_code == 200
    assert rot_feed2.json()["token"]["day"] == 1
    assert "feed-3" not in rot_feed2.text
    old_feed2 = post(http, base_url, "/releases", "feed-2",
                     {"package": "p3", "version": "1.0.0", "day": 1})
    assert old_feed2.status_code == 401
    assert err_code(old_feed2) == "unauthenticated"
    new_feed2 = post(http, base_url, "/releases", "feed-3",
                     {"package": "p3", "version": "1.0.0", "day": 1})
    assert new_feed2.status_code == 201
