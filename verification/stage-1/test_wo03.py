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


def exposures(http, base_url, token="ops-1", params=None):
    r = get(http, base_url, "/exposures", token, params=params)
    assert r.status_code == 200
    return r.json()


@pytest.mark.req("REQ-06")
def test_req06_fix_by_set_at_opening_and_never_changes(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "1.1.0", 0)
    release(http, base_url, "libz", "1.5.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 75, 0)
    assert scan(http, base_url, "d1", 2, [("libz", "1.0.0")]).status_code == 200

    row = [e for e in exposures(http, base_url)["exposures"]
           if e["deployment_id"] == "d1" and e["advisory_id"] == "A1"]
    assert len(row) == 1
    assert row[0]["opened_day"] == 2
    assert row[0]["fix_by"] == 32

    assert scan(http, base_url, "d1", 5, [("libz", "1.1.0")]).status_code == 200
    release(http, base_url, "libz", "3.0.0", 6)
    post(http, base_url, "/plans", "ops-1", {"day": 7, "slots": 5})
    post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 8, "criticality": 5, "windows": [0]})
    release(http, base_url, "libz", "3.1.0", 9)
    assert scan(http, base_url, "d1", 10, [("libz", "1.5.0")]).status_code == 200

    row = [e for e in exposures(http, base_url)["exposures"]
           if e["deployment_id"] == "d1" and e["advisory_id"] == "A1"]
    assert len(row) == 1
    assert row[0]["opened_day"] == 2
    assert row[0]["fix_by"] == 32
    assert row[0]["version"] == "1.5.0"


@pytest.mark.req("REQ-18")
def test_req18_reset_field_boundaries_and_clean_state(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d1", 1, [("libz", "1.0.0")])
    post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 1})
    post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 2, "criticality": 4})

    good = {
        "teams": [{"team_id": "ta", "token": "tok-a"}, {"team_id": "tb", "token": "tok-b"}],
        "deployments": [
            {"deployment_id": "dx", "team_id": "ta", "criticality": 1, "windows": [0]},
            {"deployment_id": "dy", "team_id": "tb", "criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-new", "scanner_token": "scan-new", "ops_token": "ops-new",
    }
    assert reset(http, base_url, good).status_code == 204

    dep = get(http, base_url, "/deployments/dx", "ops-new")
    assert dep.status_code == 200
    d = dep.json()["deployment"]
    assert d["criticality"] == 1
    assert d["windows"] == [0]
    assert d["packages"] == []
    assert d["last_scan_day"] is None
    assert exposures(http, base_url, "ops-new")["exposures"] == []
    assert get(http, base_url, "/advisories/A1", "ops-new").status_code == 404
    assert get(http, base_url, "/deployments/dx", "team-1").status_code == 401

    assert post(http, base_url, "/plans", "ops-new", {"day": 0, "slots": 0}).status_code == 201
    assert post(http, base_url, "/plans", "ops-new", {"day": 0, "slots": 0}).status_code == 409
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 401
    assert post(http, base_url, "/releases", "feed-new",
                {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201

    def bad(mutator):
        body = {
            "teams": [{"team_id": "ta", "token": "tok-a"}],
            "deployments": [{"deployment_id": "dx", "team_id": "ta", "criticality": 3, "windows": [0]}],
            "feed_token": "feed-new", "scanner_token": "scan-new", "ops_token": "ops-new",
        }
        mutator(body)
        return reset(http, base_url, body)

    def dup_team(b):
        b["teams"].append({"team_id": "ta", "token": "tok-c"})

    def dup_team_tok(b):
        b["teams"].append({"team_id": "tc", "token": "tok-a"})

    def empty_team_id(b):
        b["teams"][0]["team_id"] = ""

    def empty_team_tok(b):
        b["teams"][0]["token"] = ""

    def dup_dep(b):
        b["deployments"].append({"deployment_id": "dx", "team_id": "ta", "criticality": 2, "windows": [1]})

    def unlisted_team(b):
        b["deployments"][0]["team_id"] = "ghost"

    def crit_low(b):
        b["deployments"][0]["criticality"] = 0

    def crit_high(b):
        b["deployments"][0]["criticality"] = 6

    def crit_bool(b):
        b["deployments"][0]["criticality"] = True

    def crit_float(b):
        b["deployments"][0]["criticality"] = 2.5

    def win_empty(b):
        b["deployments"][0]["windows"] = []

    def win_dup(b):
        b["deployments"][0]["windows"] = [1, 1]

    def win_neg(b):
        b["deployments"][0]["windows"] = [-1]

    def win_high(b):
        b["deployments"][0]["windows"] = [7]

    def win_bool(b):
        b["deployments"][0]["windows"] = [True]

    def win_str(b):
        b["deployments"][0]["windows"] = ["1"]

    def feed_collides_team(b):
        b["feed_token"] = "tok-a"

    def scan_collides_ops(b):
        b["scanner_token"] = "ops-new"

    def ops_collides_feed(b):
        b["ops_token"] = "feed-new"

    def dup_feed_scanner(b):
        b["scanner_token"] = "feed-new"

    def empty_feed(b):
        b["feed_token"] = ""

    mutators = [dup_team, dup_team_tok, empty_team_id, empty_team_tok, dup_dep, unlisted_team,
                crit_low, crit_high, crit_bool, crit_float, win_empty, win_dup, win_neg,
                win_high, win_bool, win_str, feed_collides_team, scan_collides_ops,
                ops_collides_feed, dup_feed_scanner, empty_feed]
    for m in mutators:
        r = bad(m)
        assert r.status_code == 422, m.__name__
        assert err_code(r) == "validation_failed"

    still = get(http, base_url, "/deployments/dx", "ops-new")
    assert still.status_code == 200
    assert still.json()["deployment"]["criticality"] == 1
    assert post(http, base_url, "/plans", "ops-new", {"day": 1, "slots": 0}).status_code == 201


@pytest.mark.req("REQ-20")
def test_req20_role_permission_matrix(http, base_url):
    setup(http, base_url)
    # Allowed: feed publishes releases and advisories and flags an advisory exploited.
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.2.0", 0).status_code == 201
    assert release(http, base_url, "p2", "1.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.2.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "A2", "p2",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    # Allowed: scanner reports scans.
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0.0")]).status_code == 200
    assert post(http, base_url, "/advisories/A1/exploited", "feed-1",
                {"day": 1}).status_code == 200

    # Every protected operation against each disallowed known role must be 403 forbidden.
    denied = [
        ("POST", "/releases",
         {"package": "deny-pkg", "version": "1.0.0", "day": 2},
         ["scan-1", "team-1", "ops-1"]),
        ("POST", "/advisories",
         {"advisory_id": "DENY-A", "package": "deny-pkg",
          "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
          "severity": 50, "likelihood": 10, "day": 2},
         ["scan-1", "team-1", "ops-1"]),
        ("POST", "/advisories/A2/exploited", {"day": 2},
         ["scan-1", "team-1", "ops-1"]),
        ("POST", "/deployments/d1/scans", {"day": 2, "packages": []},
         ["feed-1", "team-1", "ops-1"]),
        ("POST", "/deployments/d1/changes", {"day": 2, "criticality": 4},
         ["feed-1", "scan-1", "team-1"]),
        ("POST", "/tokens", {"role": "feed", "token": "deny-tok-1", "day": 2},
         ["feed-1", "scan-1", "team-1"]),
        ("POST", "/plans", {"day": 2, "slots": 1},
         ["feed-1", "scan-1", "team-1"]),
        ("GET", "/deployments/d1", None, ["feed-1", "scan-1"]),
        ("GET", "/exposures", None, ["feed-1", "scan-1"]),
        ("GET", "/advisories/A1", None, ["feed-1", "scan-1", "team-1"]),
        ("GET", "/summary", None, ["feed-1", "scan-1", "team-1"]),
    ]
    for method, path, body, tokens in denied:
        for token in tokens:
            if method == "POST":
                r = post(http, base_url, path, token, body)
            else:
                r = get(http, base_url, path, token)
            assert r.status_code == 403, (method, path, token)
            assert err_code(r) == "forbidden", (method, path, token)

    # Permission is checked before path ids: a disallowed caller gets 403, not 404.
    assert post(http, base_url, "/deployments/ghost/scans", "feed-1",
                {"day": 2, "packages": []}).status_code == 403
    assert post(http, base_url, "/deployments/ghost/scans", "ops-1",
                {"day": 2, "packages": []}).status_code == 403
    assert get(http, base_url, "/advisories/ghost", "team-1").status_code == 403
    assert get(http, base_url, "/advisories/ghost", "scan-1").status_code == 403

    # Allowed role operations at day 2 succeed.
    assert release(http, base_url, "p3", "1.0.0", 2).status_code == 201
    assert advisory(http, base_url, "A3", "p3",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 2).status_code == 201
    assert post(http, base_url, "/advisories/A2/exploited", "feed-1",
                {"day": 2}).status_code == 200
    assert scan(http, base_url, "d1", 2, [("libz", "1.0.0")]).status_code == 200

    assert get(http, base_url, "/deployments/d1", "team-1").status_code == 200
    assert get(http, base_url, "/exposures", "team-1").status_code == 200
    assert get(http, base_url, "/exposures", "team-1",
               params={"deployment_id": "d1"}).status_code == 200

    assert post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 0}).status_code == 201
    assert post(http, base_url, "/deployments/d1/changes", "ops-1",
                {"day": 2, "criticality": 4}).status_code == 200
    assert post(http, base_url, "/tokens", "ops-1",
                {"role": "scanner", "token": "scan-r5-new", "day": 2}).status_code == 200
    assert get(http, base_url, "/deployments/d1", "ops-1").status_code == 200
    assert get(http, base_url, "/deployments/d2", "ops-1").status_code == 200
    assert get(http, base_url, "/advisories/A1", "ops-1").status_code == 200
    assert get(http, base_url, "/exposures", "ops-1").status_code == 200
    assert get(http, base_url, "/summary", "ops-1").status_code == 200


@pytest.mark.req("REQ-21")
def test_req21_other_teams_deployment_is_not_found(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d2", 1, [("libz", "1.0.0")])

    other = get(http, base_url, "/deployments/d2", "team-1")
    unknown = get(http, base_url, "/deployments/ghost", "team-1")
    assert other.status_code == 404
    assert unknown.status_code == 404
    assert err_code(other) == "not_found"
    assert err_code(unknown) == "not_found"
    assert other.json()["error"].keys() == unknown.json()["error"].keys()

    other_exp = get(http, base_url, "/exposures", "team-1", params={"deployment_id": "d2"})
    unknown_exp = get(http, base_url, "/exposures", "team-1", params={"deployment_id": "ghost"})
    assert other_exp.status_code == 404
    assert unknown_exp.status_code == 404
    assert err_code(other_exp) == "not_found"
    assert err_code(unknown_exp) == "not_found"

    assert get(http, base_url, "/deployments/d2", "team-2").status_code == 200
    assert get(http, base_url, "/exposures", "team-2", params={"deployment_id": "d2"}).status_code == 200
    assert get(http, base_url, "/deployments/d2", "ops-1").status_code == 200


@pytest.mark.req("REQ-29")
def test_req29_deployment_read_fields_order_and_null_scan_day(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 1, "windows": [2]},
    ]
    setup(http, base_url, body)
    for p in ["zlib", "a-lib", "m2", "m10"]:
        assert release(http, base_url, p, "1.0.0", 0).status_code == 201

    r = get(http, base_url, "/deployments/d1", "team-1")
    assert r.status_code == 200
    d = r.json()["deployment"]
    assert d["deployment_id"] == "d1"
    assert d["team_id"] == "t1"
    assert d["criticality"] == 3
    assert d["windows"] == [0, 3, 6]
    assert d["packages"] == []
    assert d["last_scan_day"] is None

    scan(http, base_url, "d1", 4, [("zlib", "1.0.0"), ("a-lib", "1.0.0"), ("m2", "1.0.0"), ("m10", "1.0.0")])
    r = get(http, base_url, "/deployments/d1", "team-1")
    assert r.status_code == 200
    d = r.json()["deployment"]
    assert d["last_scan_day"] == 4
    assert [p["package"] for p in d["packages"]] == ["a-lib", "m10", "m2", "zlib"]
    assert all(set(p.keys()) == {"package", "version"} for p in d["packages"])
    assert d["packages"][0]["package"] == "a-lib"
    assert d["packages"][0]["version"] == "1.0.0"

    r = get(http, base_url, "/deployments/d1", "ops-1")
    assert r.status_code == 200
    assert r.json()["deployment"]["deployment_id"] == "d1"

    scan(http, base_url, "d1", 7, [("zlib", "1.0.0")])
    r = get(http, base_url, "/deployments/d1", "team-1")
    rp = r.json()["deployment"]["packages"]
    assert len(rp) == 1
    assert rp[0]["package"] == "zlib"
    assert rp[0]["version"] == "1.0.0"
    assert r.json()["deployment"]["last_scan_day"] == 7

    r = get(http, base_url, "/deployments/d2", "team-2")
    assert r.status_code == 200
    assert r.json()["deployment"]["last_scan_day"] is None
    assert r.json()["deployment"]["packages"] == []


@pytest.mark.req("REQ-31")
def test_req31_scanner_reports_changes_from_plan_and_team_deploy(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 60, 0)
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200

    plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5})
    assert plan.status_code == 201
    ups = plan.json()["plan"]["upgrades"]
    assert any(u["deployment_id"] == "d1" and u["package"] == "libz"
               and u["version"] == "2.0.0" for u in ups)

    dep = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(dep["packages"]) == 1
    assert dep["packages"][0]["package"] == "libz"
    assert dep["packages"][0]["version"] == "1.0.0"
    assert dep["last_scan_day"] == 1
    assert len(exposures(http, base_url)["exposures"]) == 1

    applied = scan(http, base_url, "d1", 2, [("libz", "2.0.0")])
    assert applied.status_code == 200
    dep = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(dep["packages"]) == 1
    assert dep["packages"][0]["package"] == "libz"
    assert dep["packages"][0]["version"] == "2.0.0"
    assert dep["last_scan_day"] == 2
    assert not any(e["deployment_id"] == "d1" for e in exposures(http, base_url)["exposures"])

    own = scan(http, base_url, "d1", 5, [("libz", "1.0.0")])
    assert own.status_code == 200
    dep = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(dep["packages"]) == 1
    assert dep["packages"][0]["package"] == "libz"
    assert dep["packages"][0]["version"] == "1.0.0"
    assert dep["last_scan_day"] == 5
    rows = [e for e in exposures(http, base_url)["exposures"] if e["deployment_id"] == "d1"]
    assert len(rows) == 1
    assert rows[0]["opened_day"] == 5


@pytest.mark.req("REQ-32")
def test_req32_exposure_lifecycle_open_close_reopen(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "1.5.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)

    scan(http, base_url, "d1", 1, [("libz", "1.0.0")])
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 2)
    rows = [e for e in exposures(http, base_url)["exposures"] if e["deployment_id"] == "d1"]
    assert len(rows) == 1
    assert rows[0]["opened_day"] == 2
    assert rows[0]["fix_by"] == 92

    scan(http, base_url, "d1", 3, [("libz", "1.5.0")])
    rows = [e for e in exposures(http, base_url)["exposures"] if e["deployment_id"] == "d1"]
    assert len(rows) == 1
    assert rows[0]["opened_day"] == 2
    assert rows[0]["version"] == "1.5.0"

    scan(http, base_url, "d1", 5, [("libz", "2.0.0")])
    assert not any(e["deployment_id"] == "d1" for e in exposures(http, base_url)["exposures"])

    scan(http, base_url, "d1", 6, [("libz", "1.0.0")])
    rows = [e for e in exposures(http, base_url)["exposures"] if e["deployment_id"] == "d1"]
    assert len(rows) == 1
    assert rows[0]["opened_day"] == 6
    assert rows[0]["fix_by"] == 96
    assert rows[0]["version"] == "1.0.0"

    scan(http, base_url, "d1", 7, [("libz", "2.0.0")])
    assert not any(e["deployment_id"] == "d1" for e in exposures(http, base_url)["exposures"])
    scan(http, base_url, "d1", 8, [("libz", "1.5.0")])
    rows = [e for e in exposures(http, base_url)["exposures"] if e["deployment_id"] == "d1"]
    assert len(rows) == 1
    assert rows[0]["opened_day"] == 8
    assert rows[0]["fix_by"] == 98


@pytest.mark.req("REQ-33")
def test_req33_exposure_fields_severity_offsets_exploited_overdue(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": f"d{i}", "team_id": "t1", "criticality": 3, "windows": [0]}
        for i in range(7)
    ]
    setup(http, base_url, body)
    release(http, base_url, "libz", "1.0.0", 0)
    sevs = [90, 89, 70, 69, 40, 39, 0]
    for i, sev in enumerate(sevs):
        advisory(http, base_url, f"A{i}", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], sev, 0)
    for i in range(7):
        scan(http, base_url, f"d{i}", 10, [("libz", "1.0.0")])

    rows = {(e["deployment_id"], e["advisory_id"]): e
            for e in exposures(http, base_url)["exposures"]}
    expected_offsets = [7, 30, 30, 90, 90, 180, 180]
    for i, off in enumerate(expected_offsets):
        e = rows[(f"d{i}", f"A{i}")]
        assert e["package"] == "libz"
        assert e["version"] == "1.0.0"
        assert e["opened_day"] == 10
        assert e["fix_by"] == 10 + off
        assert e["exploited"] is False
        assert e["overdue"] is False

    post(http, base_url, "/advisories/A0/exploited", "feed-1", {"day": 11})
    rows = {(e["deployment_id"], e["advisory_id"]): e
            for e in exposures(http, base_url)["exposures"]}
    assert rows[("d0", "A0")]["exploited"] is True
    assert rows[("d1", "A1")]["exploited"] is False
    assert rows[("d0", "A0")]["fix_by"] == 17

    scan(http, base_url, "d0", 17, [("libz", "1.0.0")])
    rows = {(e["deployment_id"], e["advisory_id"]): e
            for e in exposures(http, base_url)["exposures"]}
    assert rows[("d0", "A0")]["overdue"] is False
    scan(http, base_url, "d0", 18, [("libz", "1.0.0")])
    rows = {(e["deployment_id"], e["advisory_id"]): e
            for e in exposures(http, base_url)["exposures"]}
    assert rows[("d0", "A0")]["overdue"] is True
    assert rows[("d1", "A1")]["overdue"] is False

    scan(http, base_url, "d1", 40, [("libz", "1.0.0")])
    rows = {(e["deployment_id"], e["advisory_id"]): e
            for e in exposures(http, base_url)["exposures"]}
    assert rows[("d1", "A1")]["overdue"] is False
    scan(http, base_url, "d1", 41, [("libz", "1.0.0")])
    rows = {(e["deployment_id"], e["advisory_id"]): e
            for e in exposures(http, base_url)["exposures"]}
    assert rows[("d1", "A1")]["overdue"] is True


@pytest.mark.req("REQ-34")
def test_req34_exposure_listing_visibility_and_order(http, base_url):
    body = base_reset()
    body["teams"] = [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}]
    body["deployments"] = [
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d10", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "D1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "e1", "team_id": "t2", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    for aid in ["A2", "A10", "A1"]:
        advisory(http, base_url, aid, "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    for d in ["d2", "d10", "D1", "e1"]:
        scan(http, base_url, d, 1, [("libz", "1.0.0")])
    scan(http, base_url, "d2", 2, [("libz", "2.0.0")])

    r = get(http, base_url, "/exposures", "ops-1")
    assert r.status_code == 200
    body = r.json()
    assert body["has_more"] is False
    assert isinstance(body["has_more"], bool)
    keys = [(e["deployment_id"], e["advisory_id"]) for e in body["exposures"]]
    assert keys == [
        ("D1", "A1"), ("D1", "A10"), ("D1", "A2"),
        ("d10", "A1"), ("d10", "A10"), ("d10", "A2"),
        ("e1", "A1"), ("e1", "A10"), ("e1", "A2"),
    ]
    for e in body["exposures"]:
        for field in ["deployment_id", "advisory_id", "package", "version",
                      "opened_day", "fix_by", "exploited", "overdue"]:
            assert field in e

    r = get(http, base_url, "/exposures", "team-1")
    assert r.status_code == 200
    body = r.json()
    keys = [(e["deployment_id"], e["advisory_id"]) for e in body["exposures"]]
    assert keys == [
        ("D1", "A1"), ("D1", "A10"), ("D1", "A2"),
        ("d10", "A1"), ("d10", "A10"), ("d10", "A2"),
    ]
    assert body["has_more"] is False

    r = get(http, base_url, "/exposures", "team-2")
    keys = [(e["deployment_id"], e["advisory_id"]) for e in r.json()["exposures"]]
    assert keys == [("e1", "A1"), ("e1", "A10"), ("e1", "A2")]

    r = get(http, base_url, "/exposures", "team-1", params={"deployment_id": "d10"})
    assert r.status_code == 200
    keys = [(e["deployment_id"], e["advisory_id"]) for e in r.json()["exposures"]]
    assert keys == [("d10", "A1"), ("d10", "A10"), ("d10", "A2")]


@pytest.mark.req("REQ-35")
def test_req35_exposure_filters_limits_cursor_and_errors(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body)
    release(http, base_url, "libz", "1.0.0", 0)
    for i in range(105):
        advisory(http, base_url, f"A{i:03d}", "libz",
                 [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d1", 1, [("libz", "1.0.0")])
    scan(http, base_url, "d2", 1, [("libz", "1.0.0")])

    r = get(http, base_url, "/exposures", "ops-1")
    assert r.status_code == 200
    assert len(r.json()["exposures"]) == 100
    assert r.json()["has_more"] is True
    assert r.json()["exposures"][0]["advisory_id"] == "A000"

    collected = []
    after = None
    pages = 0
    while True:
        params = {"limit": 7}
        if after is not None:
            params["after"] = after
        r = get(http, base_url, "/exposures", "ops-1", params=params)
        assert r.status_code == 200
        page = r.json()
        collected.extend((e["deployment_id"], e["advisory_id"]) for e in page["exposures"])
        pages += 1
        if not page["has_more"]:
            break
        assert page["exposures"]
        last = page["exposures"][-1]
        after = f"{last['deployment_id']}/{last['advisory_id']}"
        assert pages < 40
    assert len(collected) == 210
    assert collected[0] == ("d1", "A000")
    assert collected[104] == ("d1", "A104")
    assert collected[105] == ("d2", "A000")
    assert len(set(collected)) == 210
    assert collected == sorted(collected)

    r = get(http, base_url, "/exposures", "ops-1",
            params={"limit": 1, "after": "d1/A050"})
    assert r.status_code == 200
    assert [(e["deployment_id"], e["advisory_id"]) for e in r.json()["exposures"]] == [("d1", "A051")]
    assert r.json()["has_more"] is True

    r = get(http, base_url, "/exposures", "ops-1",
            params={"limit": 2, "after": "d1/A104"})
    assert r.status_code == 200
    assert [(e["deployment_id"], e["advisory_id"]) for e in r.json()["exposures"]] == [
        ("d2", "A000"), ("d2", "A001")]
    assert r.json()["has_more"] is True

    r = get(http, base_url, "/exposures", "ops-1",
            params={"after": "d2/A104"})
    assert r.status_code == 200
    assert r.json()["exposures"] == []
    assert r.json()["has_more"] is False

    r = get(http, base_url, "/exposures", "ops-1", params={"limit": 500})
    assert r.status_code == 200
    assert len(r.json()["exposures"]) == 210
    assert r.json()["has_more"] is False

    r = get(http, base_url, "/exposures", "ops-1", params={"deployment_id": "d2", "limit": 3})
    assert r.status_code == 200
    assert len(r.json()["exposures"]) == 3
    assert r.json()["has_more"] is True
    assert all(e["deployment_id"] == "d2" for e in r.json()["exposures"])

    for bad_limit in [0, 501, -1, "x", 1.5]:
        r = get(http, base_url, "/exposures", "ops-1", params={"limit": bad_limit})
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"
    for bad_after in ["bad", "a/b/c", "/A1", "d1/", "d1 /A1", "", "d1/A1/x"]:
        r = get(http, base_url, "/exposures", "ops-1", params={"after": bad_after})
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    r = get(http, base_url, "/exposures", "ops-1", params={"deployment_id": "ghost"})
    assert r.status_code == 404
    assert err_code(r) == "not_found"
    r = get(http, base_url, "/exposures", "team-1", params={"deployment_id": "d2"})
    assert r.status_code == 404
    assert err_code(r) == "not_found"
    r = get(http, base_url, "/exposures", "team-1", params={"deployment_id": "d1"})
    assert r.status_code == 200
    assert len(r.json()["exposures"]) == 100
    assert r.json()["has_more"] is True
    assert all(e["deployment_id"] == "d1" for e in r.json()["exposures"])

    r = get(http, base_url, "/exposures", "team-1",
            params={"deployment_id": "d1", "limit": 500})
    assert r.status_code == 200
    assert len(r.json()["exposures"]) == 105
    assert r.json()["has_more"] is False
