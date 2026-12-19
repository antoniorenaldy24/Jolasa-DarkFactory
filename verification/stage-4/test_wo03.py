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


def base_reset():
    return {
        "teams": [{"team_id": "t1", "token": "team-1"},
                  {"team_id": "t2", "token": "team-2"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1",
        "scanner_token": "scan-1",
        "ops_token": "ops-1",
    }


def release(http, base_url, pkg, version, day=0, ecosystem=None, key=None):
    body = {"package": pkg, "version": version, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/releases", "feed-1", body, key=key)


def advisory(http, base_url, aid, pkg, ranges=None, severity=50, day=0, ecosystem=None,
             likelihood=10, key=None):
    body = {
        "advisory_id": aid, "package": pkg,
        "ranges": ranges or [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": severity, "likelihood": likelihood, "day": day,
    }
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/advisories", "feed-1", body, key=key)


def scan(http, base_url, dep, day, packages, key=None):
    entries = [{"ecosystem": e, "package": p, "version": v} for e, p, v in packages]
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1",
                {"day": day, "packages": entries}, key=key)


def amend(http, base_url, aid, body, token="feed-1", key=None):
    return post(http, base_url, f"/advisories/{aid}/amendments", token, body, key=key)


def withdraw(http, base_url, aid, body, token="feed-1", key=None):
    return post(http, base_url, f"/advisories/{aid}/withdrawal", token, body, key=key)


def exploit(http, base_url, aid, body, token="feed-1", key=None):
    return post(http, base_url, f"/advisories/{aid}/exploited", token, body, key=key)


def accept(http, base_url, body, token="team-1", key=None):
    return post(http, base_url, "/acceptances", token, body, key=key)


def change(http, base_url, dep, body, token="ops-1", key=None):
    return post(http, base_url, f"/deployments/{dep}/changes", token, body, key=key)


def err_code(resp):
    return resp.json()["error"]["code"]


def exposure_map(resp):
    return {(e["deployment_id"], e["advisory_id"]): e for e in resp.json()["exposures"]}


def exposure_keys(resp):
    return [e["deployment_id"] + "/" + e["advisory_id"] for e in resp.json()["exposures"]]


def get_exposures(http, base_url, token="ops-1", **params):
    return get(http, base_url, "/exposures", token, params=params or None)


def get_summary(http, base_url, token="ops-1", **params):
    return get(http, base_url, "/summary", token, params=params or None)


@pytest.mark.req("REQ-35")
def test_req35_exposures_known_cutoff_validation_filters_and_pagination(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", severity=50, day=0).status_code == 201
    assert advisory(http, base_url, "A2", "libz", severity=80, day=0).status_code == 201

    assert scan(http, base_url, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert exploit(http, base_url, "A1", {"day": 2, "since": 2}).status_code == 200
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 6, "day": 2}).status_code == 201
    assert scan(http, base_url, "d1", 5, [("plain", "libz", "1.0.0")]).status_code == 200
    assert amend(http, base_url, "A2", {"day": 5, "severity": 40}).status_code == 200
    assert scan(http, base_url, "d1", 3, [("plain", "libz", "2.0.0")]).status_code == 200
    assert withdraw(http, base_url, "A2", {"day": 6}).status_code == 200
    assert accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                   "until": 8, "day": 6}, token="ops-1").status_code == 201
    assert change(http, base_url, "d1", {"day": 8, "criticality": 5}).status_code == 200

    unbounded4 = get_exposures(http, base_url, as_of=4)
    assert unbounded4.status_code == 200
    assert exposure_keys(unbounded4) == ["d2/A1", "d2/A2"]
    u4 = exposure_map(unbounded4)
    assert u4[("d2", "A1")]["opened_day"] == 1
    assert u4[("d2", "A1")]["accepted_until"] is None
    assert u4[("d2", "A1")]["exploited"] is True

    k4e = get_exposures(http, base_url, as_of=4, known=4)
    assert k4e.status_code == 200
    assert exposure_keys(k4e) == ["d1/A1", "d1/A2", "d2/A1", "d2/A2"]
    km4e = exposure_map(k4e)
    assert km4e[("d1", "A1")]["opened_day"] == 1
    assert km4e[("d1", "A1")]["accepted_until"] == 6
    assert km4e[("d1", "A1")]["exploited"] is True
    assert km4e[("d1", "A2")]["opened_day"] == 1
    assert km4e[("d1", "A2")]["accepted_until"] is None
    assert km4e[("d1", "A2")]["fix_by"] == 31

    k5 = get_exposures(http, base_url, as_of=4, known=5)
    assert k5.status_code == 200
    assert exposure_keys(k5) == ["d2/A1", "d2/A2"]
    k7 = get_exposures(http, base_url, as_of=4, known=7)
    assert k7.status_code == 200
    assert exposure_keys(k7) == ["d2/A1", "d2/A2"]
    k8 = get_exposures(http, base_url, as_of=4, known=8)
    assert k8.status_code == 200
    assert exposure_keys(k8) == ["d2/A1", "d2/A2"]

    k2d2 = get_exposures(http, base_url, as_of=2, known=2)
    assert k2d2.status_code == 200
    assert exposure_keys(k2d2) == ["d1/A1", "d1/A2", "d2/A1", "d2/A2"]
    assert exposure_map(k2d2)[("d1", "A1")]["accepted_until"] == 6
    assert exposure_map(k2d2)[("d1", "A1")]["exploited"] is True

    k1d1 = get_exposures(http, base_url, as_of=1, known=1)
    assert k1d1.status_code == 200
    assert exposure_keys(k1d1) == ["d1/A1", "d1/A2", "d2/A1", "d2/A2"]
    k1m = exposure_map(k1d1)
    assert k1m[("d1", "A1")]["accepted_until"] is None
    assert k1m[("d1", "A1")]["exploited"] is False
    assert k1m[("d1", "A2")]["fix_by"] == 31

    k4d4 = get_exposures(http, base_url, as_of=4, known=4)
    assert k4d4.status_code == 200
    assert exposure_keys(k4d4) == ["d1/A1", "d1/A2", "d2/A1", "d2/A2"]
    assert exposure_map(k4d4)[("d1", "A1")]["accepted_until"] == 6

    k8d8 = get_exposures(http, base_url, as_of=8, known=8)
    assert k8d8.status_code == 200
    assert exposure_keys(k8d8) == ["d1/A1", "d2/A1"]
    k8m = exposure_map(k8d8)
    assert k8m[("d1", "A1")]["accepted_until"] is None
    assert k8m[("d2", "A1")]["accepted_until"] == 8

    page1 = get_exposures(http, base_url, as_of=4, known=4, limit=1)
    assert page1.status_code == 200
    assert page1.json()["has_more"] is True
    assert exposure_keys(page1) == ["d1/A1"]
    page2 = get_exposures(http, base_url, as_of=4, known=4, limit=2, after="d1/A1")
    assert page2.status_code == 200
    assert page2.json()["has_more"] is True
    assert exposure_keys(page2) == ["d1/A2", "d2/A1"]
    page3 = get_exposures(http, base_url, as_of=4, known=4, limit=2, after="d2/A1")
    assert page3.status_code == 200
    assert page3.json()["has_more"] is False
    assert exposure_keys(page3) == ["d2/A2"]

    full = get_exposures(http, base_url, as_of=4, known=4, limit=500)
    assert full.status_code == 200
    assert full.json()["has_more"] is False
    assert exposure_keys(full) == ["d1/A1", "d1/A2", "d2/A1", "d2/A2"]
    beyond = get_exposures(http, base_url, as_of=4, known=4, after="d2/A2")
    assert beyond.status_code == 200
    assert beyond.json()["has_more"] is False
    assert exposure_keys(beyond) == []
    too_big = get_exposures(http, base_url, as_of=4, known=4, limit=501)
    assert too_big.status_code == 422
    assert err_code(too_big) == "validation_failed"

    filt = get_exposures(http, base_url, as_of=4, known=4, ecosystem="plain",
                         deployment_id="d1")
    assert filt.status_code == 200
    assert exposure_keys(filt) == ["d1/A1", "d1/A2"]
    team = get_exposures(http, base_url, token="team-1", as_of=4, known=4)
    assert team.status_code == 200
    assert exposure_keys(team) == ["d1/A1", "d1/A2"]
    hidden = get_exposures(http, base_url, token="team-1", as_of=4, known=4,
                           deployment_id="d2")
    assert hidden.status_code == 404
    assert err_code(hidden) == "not_found"
    team2 = get_exposures(http, base_url, token="team-2", as_of=4, known=4)
    assert team2.status_code == 200
    assert exposure_keys(team2) == ["d2/A1", "d2/A2"]
    anon = get_exposures(http, base_url, token=None, as_of=4, known=4)
    assert anon.status_code == 401
    assert err_code(anon) == "unauthenticated"

    for path in ["/exposures", "/summary"]:
        no_as_of = get(http, base_url, path, "ops-1", params={"known": 4})
        assert no_as_of.status_code == 422
        assert err_code(no_as_of) == "validation_failed"
        no_as_of_zero = get(http, base_url, path, "ops-1", params={"known": 0})
        assert no_as_of_zero.status_code == 422
        assert err_code(no_as_of_zero) == "validation_failed"
        for known in [-1, "x", "2.5", "", "4x", "true", "false", "1e2",
                      "99999999999999999999999999"]:
            bad = get(http, base_url, path, "ops-1",
                      params={"as_of": 4, "known": known})
            assert bad.status_code == 422
            assert err_code(bad) == "validation_failed"
        for low in [0, 1, 3]:
            below = get(http, base_url, path, "ops-1",
                        params={"as_of": 4, "known": low})
            assert below.status_code == 422
            assert err_code(below) == "validation_failed"
        for high in [9, 100]:
            above = get(http, base_url, path, "ops-1",
                        params={"as_of": 4, "known": high})
            assert above.status_code == 422
            assert err_code(above) == "validation_failed"
        bad_as_of = get(http, base_url, path, "ops-1",
                        params={"as_of": 99, "known": 2})
        assert bad_as_of.status_code == 422
        assert err_code(bad_as_of) == "validation_failed"
        both_bad = get(http, base_url, path, "ops-1",
                       params={"as_of": 99, "known": 99})
        assert both_bad.status_code == 422
        assert err_code(both_bad) == "validation_failed"

    precedence = get_exposures(http, base_url, as_of=4, known=9, limit=0)
    assert precedence.status_code == 422
    assert err_code(precedence) == "validation_failed"
    precedence2 = get_exposures(http, base_url, as_of=4, known=9, after="bad")
    assert precedence2.status_code == 422
    assert err_code(precedence2) == "validation_failed"
    precedence3 = get_exposures(http, base_url, as_of=4, known="x", limit=0)
    assert precedence3.status_code == 422
    assert err_code(precedence3) == "validation_failed"

    for token in ["team-1", "team-2", "feed-1", "scan-1"]:
        denied = get(http, base_url, "/summary", token,
                     params={"as_of": 4, "known": 2})
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"


@pytest.mark.req("REQ-38")
def test_req38_accepted_day_weight_zero_and_overdue_rules_with_amendments(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", severity=50, day=0).status_code == 201
    assert advisory(http, base_url, "A2", "libz", severity=80, day=0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "libz", "1.0.0")]).status_code == 200

    d1 = get_summary(http, base_url, as_of=1)
    assert d1.status_code == 200
    assert {k: d1.json()[k] for k in ["day", "open_exposures", "overdue",
                                      "exploited_open", "risk"]} == {
        "day": 1, "open_exposures": 4, "overdue": 0, "exploited_open": 0, "risk": 650}

    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 5, "day": 2}).status_code == 201
    d2 = get_summary(http, base_url, as_of=2)
    assert d2.status_code == 200
    assert d2.json()["risk"] == 500
    assert d2.json()["overdue"] == 0
    assert d2.json()["exploited_open"] == 0
    rows2 = exposure_map(get_exposures(http, base_url, as_of=2))
    assert rows2[("d1", "A1")]["accepted_until"] == 5
    assert rows2[("d1", "A1")]["overdue"] is False

    assert exploit(http, base_url, "A1", {"day": 3, "since": 3}).status_code == 200
    d3 = get_summary(http, base_url, as_of=3)
    assert d3.status_code == 200
    assert d3.json()["risk"] == 1400
    assert d3.json()["exploited_open"] == 2
    assert d3.json()["overdue"] == 0

    assert change(http, base_url, "d2", {"day": 6, "criticality": 2}).status_code == 200
    d5 = get_summary(http, base_url, as_of=5)
    assert d5.status_code == 200
    assert d5.json()["risk"] == 1400
    rows5 = exposure_map(get_exposures(http, base_url, as_of=5))
    assert rows5[("d1", "A1")]["accepted_until"] == 5
    assert rows5[("d1", "A1")]["overdue"] is False

    d6 = get_summary(http, base_url, as_of=6)
    assert d6.status_code == 200
    assert d6.json()["risk"] == 2900
    assert d6.json()["overdue"] == 0
    rows6 = exposure_map(get_exposures(http, base_url, as_of=6))
    assert rows6[("d1", "A1")]["accepted_until"] is None
    assert rows6[("d1", "A1")]["overdue"] is False

    assert change(http, base_url, "d2", {"day": 32, "criticality": 2}).status_code == 200
    d32 = get_summary(http, base_url, as_of=32)
    assert d32.status_code == 200
    assert {k: d32.json()[k] for k in ["day", "open_exposures", "overdue",
                                       "exploited_open", "risk"]} == {
        "day": 32, "open_exposures": 4, "overdue": 2, "exploited_open": 2, "risk": 4500}
    rows32 = exposure_map(get_exposures(http, base_url, as_of=32))
    assert rows32[("d1", "A2")]["overdue"] is True
    assert rows32[("d2", "A2")]["overdue"] is True
    assert rows32[("d1", "A1")]["overdue"] is False

    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                   "until": 40, "day": 32}).status_code == 201
    d32b = get_summary(http, base_url, as_of=32)
    assert d32b.status_code == 200
    assert d32b.json()["risk"] == 3300
    assert d32b.json()["overdue"] == 1
    rows32b = exposure_map(get_exposures(http, base_url, as_of=32))
    assert rows32b[("d1", "A2")]["accepted_until"] == 40
    assert rows32b[("d1", "A2")]["overdue"] is False
    assert rows32b[("d2", "A2")]["overdue"] is True

    assert amend(http, base_url, "A2", {"day": 33, "severity": 40}).status_code == 200
    d33 = get_summary(http, base_url, as_of=33)
    assert d33.status_code == 200
    assert d33.json()["risk"] == 2580
    assert d33.json()["overdue"] == 0
    rows33 = exposure_map(get_exposures(http, base_url, as_of=33))
    assert rows33[("d2", "A2")]["fix_by"] == 91
    assert rows33[("d2", "A2")]["overdue"] is False
    assert rows33[("d1", "A2")]["accepted_until"] == 40
    assert rows33[("d1", "A2")]["overdue"] is False


@pytest.mark.req("REQ-39")
def test_req39_summary_known_cutoff_counts_risk_and_validation_order(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", severity=50, day=0).status_code == 201
    assert advisory(http, base_url, "A2", "libz", severity=80, day=0).status_code == 201

    assert scan(http, base_url, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert exploit(http, base_url, "A1", {"day": 2, "since": 2}).status_code == 200
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 6, "day": 2}).status_code == 201
    assert scan(http, base_url, "d1", 5, [("plain", "libz", "1.0.0")]).status_code == 200
    assert amend(http, base_url, "A2", {"day": 5, "severity": 40}).status_code == 200
    assert scan(http, base_url, "d1", 3, [("plain", "libz", "2.0.0")]).status_code == 200
    assert withdraw(http, base_url, "A2", {"day": 6}).status_code == 200
    assert accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                   "until": 8, "day": 6}, token="ops-1").status_code == 201
    assert change(http, base_url, "d1", {"day": 8, "criticality": 5}).status_code == 200

    expected = {
        1: {"day": 1, "open_exposures": 4, "overdue": 0, "exploited_open": 0, "risk": 650},
        2: {"day": 2, "open_exposures": 4, "overdue": 0, "exploited_open": 2, "risk": 1400},
        3: {"day": 3, "open_exposures": 2, "overdue": 0, "exploited_open": 1, "risk": 1160},
        4: {"day": 4, "open_exposures": 2, "overdue": 0, "exploited_open": 1, "risk": 1160},
        5: {"day": 5, "open_exposures": 4, "overdue": 0, "exploited_open": 2, "risk": 1200},
        6: {"day": 6, "open_exposures": 2, "overdue": 0, "exploited_open": 2, "risk": 0},
        7: {"day": 7, "open_exposures": 2, "overdue": 0, "exploited_open": 2, "risk": 1500},
        8: {"day": 8, "open_exposures": 2, "overdue": 0, "exploited_open": 2, "risk": 2500},
    }
    for day, want in expected.items():
        r = get_summary(http, base_url, as_of=day)
        assert r.status_code == 200
        assert {k: r.json()[k] for k in want} == want
    cur = get_summary(http, base_url)
    assert cur.status_code == 200
    assert {k: cur.json()[k] for k in expected[8]} == expected[8]

    k2d4 = get_summary(http, base_url, as_of=4, known=4)
    assert k2d4.status_code == 200
    assert {k: k2d4.json()[k] for k in ["day", "open_exposures", "overdue",
                                        "exploited_open", "risk"]} == {
        "day": 4, "open_exposures": 4, "overdue": 0, "exploited_open": 2, "risk": 1400}
    k4d4 = get_summary(http, base_url, as_of=4, known=4)
    assert k4d4.status_code == 200
    assert k4d4.json()["risk"] == 1400
    assert k4d4.json()["open_exposures"] == 4
    k5d4 = get_summary(http, base_url, as_of=4, known=5)
    assert k5d4.status_code == 200
    assert {k: k5d4.json()[k] for k in ["day", "open_exposures", "overdue",
                                        "exploited_open", "risk"]} == {
        "day": 4, "open_exposures": 2, "overdue": 0, "exploited_open": 1, "risk": 1160}
    k7d7 = get_summary(http, base_url, as_of=7, known=7)
    assert k7d7.status_code == 200
    assert {k: k7d7.json()[k] for k in ["day", "open_exposures", "overdue",
                                        "exploited_open", "risk"]} == {
        "day": 7, "open_exposures": 2, "overdue": 0, "exploited_open": 2, "risk": 1500}
    k8d4 = get_summary(http, base_url, as_of=4, known=8)
    assert k8d4.status_code == 200
    assert k8d4.json()["risk"] == 1160
    assert k8d4.json()["open_exposures"] == 2
    k2d2 = get_summary(http, base_url, as_of=2, known=2)
    assert k2d2.status_code == 200
    assert k2d2.json()["risk"] == 1400
    assert k2d2.json()["exploited_open"] == 2

    def reconstructed(day, exps):
        crit = {"d1": 5 if day >= 8 else 3, "d2": 2}
        sev = {"A1": 50, "A2": 80 if day < 5 else 40}
        risk = 0
        for e in exps:
            if e["accepted_until"] is not None:
                continue
            w = crit[e["deployment_id"]] * sev[e["advisory_id"]]
            if e["exploited"]:
                w *= 10
            if e["overdue"]:
                w *= 5
            risk += w
        return {"day": day, "open_exposures": len(exps),
                "overdue": sum(1 for e in exps if e["overdue"]),
                "exploited_open": sum(1 for e in exps if e["exploited"]),
                "risk": risk}

    for day, known in [(1, None), (2, None), (3, None), (4, None), (5, None),
                       (6, None), (7, None), (8, None), (1, 1), (2, 2),
                       (2, 3), (4, 4), (4, 5), (4, 8), (7, 7), (8, 8)]:
        params = {"as_of": day}
        if known is not None:
            params["known"] = known
        s = get(http, base_url, "/summary", "ops-1", params=params)
        e = get(http, base_url, "/exposures", "ops-1", params=params)
        assert s.status_code == 200
        assert e.status_code == 200
        want = reconstructed(day, e.json()["exposures"])
        assert {k: s.json()[k] for k in want} == want

    for token in ["team-1", "team-2", "feed-1", "scan-1"]:
        denied = get(http, base_url, "/summary", token,
                     params={"as_of": 4, "known": 2})
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"
    anon = get(http, base_url, "/summary", None,
               params={"as_of": 4, "known": 2})
    assert anon.status_code == 401
    assert err_code(anon) == "unauthenticated"
    bad_token = get(http, base_url, "/summary", "no-such-token",
                    params={"as_of": 4, "known": 2})
    assert bad_token.status_code == 401
    assert err_code(bad_token) == "unauthenticated"
    no_as_of = get(http, base_url, "/summary", "ops-1", params={"known": 4})
    assert no_as_of.status_code == 422
    assert err_code(no_as_of) == "validation_failed"
    for known in [-1, "x", "2.5", "", "4x", "true", "false", "1e2",
                  "99999999999999999999999999"]:
        bad = get(http, base_url, "/summary", "ops-1",
                  params={"as_of": 4, "known": known})
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"
    for low in [0, 1, 3]:
        below = get(http, base_url, "/summary", "ops-1",
                    params={"as_of": 4, "known": low})
        assert below.status_code == 422
        assert err_code(below) == "validation_failed"
    for high in [9, 100]:
        above = get(http, base_url, "/summary", "ops-1",
                    params={"as_of": 4, "known": high})
        assert above.status_code == 422
        assert err_code(above) == "validation_failed"
    bad_as_of = get(http, base_url, "/summary", "ops-1",
                    params={"as_of": 99, "known": 2})
    assert bad_as_of.status_code == 422
    assert err_code(bad_as_of) == "validation_failed"
    both_bad = get(http, base_url, "/summary", "ops-1",
                   params={"as_of": 99, "known": 99})
    assert both_bad.status_code == 422
    assert err_code(both_bad) == "validation_failed"


@pytest.mark.req("REQ-69")
def test_req69_accepted_intervals_accepted_until_overdue_and_restart(
        http, base_url, df_restart):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", severity=90, day=0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "libz", "1.0.0")]).status_code == 200

    d1 = get_summary(http, base_url, as_of=1)
    assert d1.status_code == 200
    assert d1.json()["risk"] == 450
    assert d1.json()["overdue"] == 0
    rows1 = exposure_map(get_exposures(http, base_url, as_of=1))
    assert rows1[("d1", "A1")]["accepted_until"] is None
    assert rows1[("d2", "A1")]["accepted_until"] is None

    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 5, "day": 2}).status_code == 201
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 8, "day": 4}, token="ops-1").status_code == 201
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 6, "day": 6}).status_code == 201

    assert change(http, base_url, "d2", {"day": 8, "criticality": 2}).status_code == 200
    for day, until in [(2, 5), (3, 5), (4, 8), (5, 8), (6, 8), (7, 8), (8, 8)]:
        r = get_summary(http, base_url, as_of=day)
        assert r.status_code == 200
        assert r.json()["open_exposures"] == 2
        assert r.json()["risk"] == 180
        assert r.json()["overdue"] == 0
        rows = exposure_map(get_exposures(http, base_url, as_of=day))
        assert rows[("d1", "A1")]["accepted_until"] == until
        assert rows[("d1", "A1")]["overdue"] is False
        assert rows[("d2", "A1")]["accepted_until"] is None

    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 12, "day": 10}).status_code == 201
    d9 = get_summary(http, base_url, as_of=9)
    assert d9.status_code == 200
    assert {k: d9.json()[k] for k in ["day", "open_exposures", "overdue",
                                      "exploited_open", "risk"]} == {
        "day": 9, "open_exposures": 2, "overdue": 2, "exploited_open": 0, "risk": 2250}
    rows9 = exposure_map(get_exposures(http, base_url, as_of=9))
    assert rows9[("d1", "A1")]["accepted_until"] is None
    assert rows9[("d1", "A1")]["overdue"] is True
    assert rows9[("d2", "A1")]["overdue"] is True

    d10 = get_summary(http, base_url, as_of=10)
    assert d10.status_code == 200
    assert d10.json()["risk"] == 900
    assert d10.json()["overdue"] == 1
    rows10 = exposure_map(get_exposures(http, base_url, as_of=10))
    assert rows10[("d1", "A1")]["accepted_until"] == 12
    assert rows10[("d1", "A1")]["overdue"] is False
    assert rows10[("d2", "A1")]["overdue"] is True
    assert change(http, base_url, "d2", {"day": 12, "criticality": 2}).status_code == 200
    d12 = get_summary(http, base_url, as_of=12)
    assert d12.status_code == 200
    assert d12.json()["risk"] == 900
    assert exposure_map(get_exposures(http, base_url, as_of=12))[
        ("d1", "A1")]["accepted_until"] == 12

    assert change(http, base_url, "d1", {"day": 13, "criticality": 3}).status_code == 200
    d13 = get_summary(http, base_url, as_of=13)
    assert d13.status_code == 200
    assert d13.json()["risk"] == 2250
    assert d13.json()["overdue"] == 2
    rows13 = exposure_map(get_exposures(http, base_url, as_of=13))
    assert rows13[("d1", "A1")]["accepted_until"] is None
    assert rows13[("d1", "A1")]["overdue"] is True

    df_restart()
    after2 = get_summary(http, base_url, as_of=2)
    assert after2.status_code == 200
    assert after2.json()["risk"] == 180
    rows2 = exposure_map(get_exposures(http, base_url, as_of=2))
    assert rows2[("d1", "A1")]["accepted_until"] == 5
    after6 = exposure_map(get_exposures(http, base_url, as_of=6))
    assert after6[("d1", "A1")]["accepted_until"] == 8
    after10 = exposure_map(get_exposures(http, base_url, as_of=10))
    assert after10[("d1", "A1")]["accepted_until"] == 12
    after13 = exposure_map(get_exposures(http, base_url, as_of=13))
    assert after13[("d1", "A1")]["accepted_until"] is None
    cur = get_summary(http, base_url)
    assert cur.status_code == 200
    assert cur.json()["risk"] == 2250
    assert cur.json()["overdue"] == 2
    k8 = get_summary(http, base_url, as_of=8, known=8)
    assert k8.status_code == 200
    assert k8.json()["risk"] == 180
