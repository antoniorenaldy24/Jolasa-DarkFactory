import uuid

import pytest


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def key(k):
    return {"Idempotency-Key": k}


def post(http, base_url, path, token, body, k=None, headers_extra=None):
    headers = {}
    if token is not None:
        headers.update(auth(token))
    if k is not None:
        headers.update(key(k))
    if headers_extra:
        headers.update(headers_extra)
    return http.post(base_url + path, json=body, headers=headers)


def post_no_key(http, base_url, path, token, body):
    headers = auth(token) if token is not None else {}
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


def setup(http, base_url, body=None):
    resp = reset(http, base_url, body or base_reset())
    assert resp.status_code == 204


def err_code(resp):
    return resp.json()["error"]["code"]


def release(http, base_url, pkg, ver, day, k=None, token="feed-1"):
    return post(http, base_url, "/releases", token,
                {"package": pkg, "version": ver, "day": day}, k=k)


def advisory(http, base_url, aid, pkg, day, k=None, token="feed-1", sev=50):
    return post(http, base_url, "/advisories", token, {
        "advisory_id": aid, "package": pkg,
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": sev, "likelihood": 10, "day": day}, k=k)


def scan(http, base_url, did, day, pkgs, k=None, token="scan-1"):
    return post(http, base_url, f"/deployments/{did}/scans", token,
                {"day": day, "packages": [{"package": p, "version": v} for p, v in pkgs]}, k=k)


def change(http, base_url, did, body, k=None, token="ops-1"):
    return post(http, base_url, f"/deployments/{did}/changes", token, body, k=k)


def plan(http, base_url, day, slots, k=None, token="ops-1"):
    return post(http, base_url, "/plans", token, {"day": day, "slots": slots}, k=k)


def token_issue(http, base_url, body, k=None, token="ops-1"):
    return post(http, base_url, "/tokens", token, body, k=k)


def uniq():
    return "k-" + uuid.uuid4().hex


@pytest.mark.req("REQ-41")
def test_req41_idempotency_key_required_on_every_mutation(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0.0", 0, k=uniq()).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, k=uniq()).status_code == 201
    assert advisory(http, base_url, "A1", "libz", 0, k=uniq()).status_code == 201
    assert scan(http, base_url, "d1", 0, [("libz", "1.0.0")], k=uniq()).status_code == 200
    assert scan(http, base_url, "d2", 0, [("libz", "1.0.0")], k=uniq()).status_code == 200

    calls = [
        ("release", "/releases", "feed-1", {"package": "newpkg", "version": "1.0.0", "day": 0}),
        ("advisory", "/advisories", "feed-1", {
            "advisory_id": "ANEW", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 50, "likelihood": 10, "day": 0}),
        ("exploited", "/advisories/A1/exploited", "feed-1", {"day": 0}),
        ("scan", "/deployments/d1/scans", "scan-1", {"day": 0, "packages": []}),
        ("change", "/deployments/d1/changes", "ops-1", {"day": 0, "criticality": 4}),
        ("token", "/tokens", "ops-1", {"role": "feed", "token": "feed-new", "day": 0}),
        ("plan", "/plans", "ops-1", {"day": 0, "slots": 1}),
    ]
    for name, path, tok, body in calls:
        r = post_no_key(http, base_url, path, tok, body)
        assert r.status_code == 422, name
        assert err_code(r) == "validation_failed", name
        r = post(http, base_url, path, tok, body, k="")
        assert r.status_code == 422, name
        assert err_code(r) == "validation_failed", name
        r = post(http, base_url, path, tok, body, k="x" * 201)
        assert r.status_code == 422, name
        assert err_code(r) == "validation_failed", name

    assert get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]["exploited_day"] is None
    assert get(http, base_url, "/advisories/ANEW", "ops-1").status_code == 404
    d1 = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(d1["packages"]) == 1
    assert d1["packages"][0]["package"] == "libz"
    assert d1["packages"][0]["version"] == "1.0.0"
    assert d1["criticality"] == 3
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 0
    assert release(http, base_url, "newpkg", "1.0.0", 0, k=uniq()).status_code == 201
    assert token_issue(http, base_url, {"role": "feed", "token": "feed-new", "day": 0},
                       k=uniq()).status_code == 200

    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0.0", 0, k=uniq()).status_code == 201
    assert advisory(http, base_url, "A1", "libz", 0, k=uniq()).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, k=uniq()).status_code == 201
    assert scan(http, base_url, "d1", 0, [("libz", "1.0.0")], k=uniq()).status_code == 200

    assert release(http, base_url, "p1", "1.0.0", 0, k="a").status_code == 201
    assert release(http, base_url, "p2", "1.0.0", 0, k="b" * 200).status_code == 201
    assert advisory(http, base_url, "A2", "libz", 0, k="c").status_code == 201
    assert advisory(http, base_url, "A3", "libz", 0, k="d" * 200).status_code == 201
    r = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 0}, k="e")
    assert r.status_code == 200
    assert r.json()["advisory"]["exploited_day"] == 0
    assert scan(http, base_url, "d1", 0, [("libz", "1.0.0")], k="f" * 200).status_code == 200
    assert scan(http, base_url, "d2", 0, [("libz", "1.0.0")], k="g").status_code == 200
    assert change(http, base_url, "d1", {"day": 0, "criticality": 4}, k="h" * 200).status_code == 200
    assert plan(http, base_url, 0, 0, k="i").status_code == 201
    assert plan(http, base_url, 1, 0, k="j" * 200).status_code == 201
    assert token_issue(http, base_url, {"role": "feed", "token": "feed-z", "day": 1},
                       k="k").status_code == 200
    assert token_issue(http, base_url, {"role": "scanner", "token": "scan-z", "day": 1},
                       k="l" * 200).status_code == 200


@pytest.mark.req("REQ-42")
def test_req42_replay_refusals_scope_rotation_and_reuse(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0.0", 0, k=uniq()).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, k=uniq()).status_code == 201

    k_adv = uniq()
    first = advisory(http, base_url, "A1", "libz", 0, k=k_adv)
    assert first.status_code == 201
    again = advisory(http, base_url, "A1", "libz", 0, k=k_adv)
    assert again.status_code == 201
    assert again.json() == first.json()
    dup = advisory(http, base_url, "A1", "libz", 0, k=uniq())
    assert dup.status_code == 409
    assert err_code(dup) == "already_exists"

    k_plan = uniq()
    p1 = plan(http, base_url, 0, 1, k=k_plan)
    assert p1.status_code == 201
    p1b = plan(http, base_url, 0, 1, k=k_plan)
    assert p1b.status_code == 201
    assert p1b.json() == p1.json()
    pdup = plan(http, base_url, 0, 1, k=uniq())
    assert pdup.status_code == 409
    assert err_code(pdup) == "already_planned"

    k_scan = uniq()
    s1 = scan(http, base_url, "d1", 0, [("libz", "1.0.0")], k=k_scan)
    assert s1.status_code == 200
    s1b = scan(http, base_url, "d1", 0, [("libz", "1.0.0")], k=k_scan)
    assert s1b.status_code == 200
    assert s1b.json() == s1.json()

    k_change = uniq()
    c1 = change(http, base_url, "d1", {"day": 0, "criticality": 5}, k=k_change)
    assert c1.status_code == 200
    c1b = change(http, base_url, "d1", {"day": 0, "criticality": 5}, k=k_change)
    assert c1b.status_code == 200
    assert c1b.json() == c1.json()
    assert get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["criticality"] == 5

    k_exp = uniq()
    e1 = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 0}, k=k_exp)
    assert e1.status_code == 200
    e1b = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 0}, k=k_exp)
    assert e1b.status_code == 200
    assert e1b.json() == e1.json()
    edup = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 0}, k=uniq())
    assert edup.status_code == 409
    assert err_code(edup) == "already_exploited"

    k_tok = uniq()
    t1 = token_issue(http, base_url, {"role": "feed", "token": "feed-n", "day": 0}, k=k_tok)
    assert t1.status_code == 200
    t1b = token_issue(http, base_url, {"role": "feed", "token": "feed-n", "day": 0}, k=k_tok)
    assert t1b.status_code == 200
    assert t1b.json() == t1.json()
    assert release(http, base_url, "p2", "1.0.0", 0, k=uniq(), token="feed-n").status_code == 201
    assert release(http, base_url, "p3", "1.0.0", 0, k=uniq(), token="feed-1").status_code == 401

    k_reuse_adv = uniq()
    r1 = advisory(http, base_url, "A2", "libz", 0, k=k_reuse_adv, token="feed-n")
    assert r1.status_code == 201
    same_key_diff_body = advisory(http, base_url, "A3", "libz", 0, k=k_reuse_adv, token="feed-n")
    assert same_key_diff_body.status_code == 409
    assert err_code(same_key_diff_body) == "idempotency_key_reuse"
    same_key_diff_path = post(http, base_url, "/advisories/A2/exploited", "feed-n",
                              {"day": 0}, k=k_reuse_adv)
    assert same_key_diff_path.status_code == 409
    assert err_code(same_key_diff_path) == "idempotency_key_reuse"
    assert get(http, base_url, "/advisories/A3", "ops-1").status_code == 404
    assert get(http, base_url, "/advisories/A2", "ops-1").json()["advisory"]["exploited_day"] is None

    k_refuse = uniq()
    ref1 = release(http, base_url, "libz", "1.0.0", 0, k=k_refuse, token="feed-n")
    assert ref1.status_code == 409
    assert err_code(ref1) == "already_released"
    ref2 = release(http, base_url, "libz", "1.0.0", 0, k=k_refuse, token="feed-n")
    assert ref2.status_code == 409
    assert ref2.json() == ref1.json()
    ref3 = release(http, base_url, "libz", "2.0.0", 0, k=k_refuse, token="feed-n")
    assert ref3.status_code == 409
    assert err_code(ref3) == "idempotency_key_reuse"

    k_cross = uniq()
    cr1 = release(http, base_url, "p4", "1.0.0", 0, k=k_cross, token="feed-n")
    assert cr1.status_code == 201
    cr2 = release(http, base_url, "p4", "1.0.0", 0, k=k_cross, token="feed-n")
    assert cr2.status_code == 201
    assert cr2.json() == cr1.json()
    cr_diff = release(http, base_url, "p5", "1.0.0", 0, k=k_cross, token="feed-n")
    assert cr_diff.status_code == 409
    assert err_code(cr_diff) == "idempotency_key_reuse"
    cr_path = post(http, base_url, "/advisories", "feed-n", {
        "advisory_id": "AX", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}, k=k_cross)
    assert cr_path.status_code == 409
    assert err_code(cr_path) == "idempotency_key_reuse"

    k_same = uniq()
    sc1 = scan(http, base_url, "d1", 0, [("libz", "1.0.0")], k=k_same)
    assert sc1.status_code == 200
    sc_diff_dep = scan(http, base_url, "d2", 0, [("libz", "1.0.0")], k=k_same)
    assert sc_diff_dep.status_code == 409
    assert err_code(sc_diff_dep) == "idempotency_key_reuse"
    assert get(http, base_url, "/deployments/d2", "ops-1").json()["deployment"]["last_scan_day"] is None

    k_scope = uniq()
    ops_plan = plan(http, base_url, 2, 0, k=k_scope, token="ops-1")
    assert ops_plan.status_code == 201
    other_scope = scan(http, base_url, "d2", 2, [("libz", "1.0.0")], k=k_scope, token="scan-1")
    assert other_scope.status_code == 200
    feed_scope = release(http, base_url, "p6", "1.0.0", 2, k=k_scope, token="feed-n")
    assert feed_scope.status_code == 201

    k_rot = uniq()
    rr1 = release(http, base_url, "p7", "1.0.0", 2, k=k_rot, token="feed-n")
    assert rr1.status_code == 201
    rot = token_issue(http, base_url, {"role": "feed", "token": "feed-r", "day": 2}, k=uniq())
    assert rot.status_code == 200
    rr2 = release(http, base_url, "p7", "1.0.0", 2, k=k_rot, token="feed-r")
    assert rr2.status_code == 201
    assert rr2.json() == rr1.json()
    rr3 = release(http, base_url, "p8", "1.0.0", 2, k=k_rot, token="feed-r")
    assert rr3.status_code == 409
    assert err_code(rr3) == "idempotency_key_reuse"
    assert release(http, base_url, "p8", "1.0.0", 2, k=uniq(), token="feed-r").status_code == 201


@pytest.mark.req("REQ-43")
def test_req43_replay_before_stale_time_and_after_restart(http, base_url, df_restart):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0.0", 0, k=uniq()).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, k=uniq()).status_code == 201
    assert advisory(http, base_url, "A1", "libz", 0, k=uniq()).status_code == 201
    assert scan(http, base_url, "d1", 0, [("libz", "1.0.0")], k=uniq()).status_code == 200
    assert scan(http, base_url, "d2", 0, [("libz", "1.0.0")], k=uniq()).status_code == 200

    k_rel = uniq()
    rel_body = {"package": "p1", "version": "1.0.0", "day": 0}
    rel_first = post(http, base_url, "/releases", "feed-1", rel_body, k=k_rel)
    assert rel_first.status_code == 201
    k_adv = uniq()
    adv_body = {"advisory_id": "A2", "package": "libz",
                "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                "severity": 50, "likelihood": 10, "day": 0}
    adv_first = post(http, base_url, "/advisories", "feed-1", adv_body, k=k_adv)
    assert adv_first.status_code == 201
    k_plan = uniq()
    plan_body = {"day": 0, "slots": 1}
    plan_first = post(http, base_url, "/plans", "ops-1", plan_body, k=k_plan)
    assert plan_first.status_code == 201
    k_scan = uniq()
    scan_body = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}
    scan_first = post(http, base_url, "/deployments/d1/scans", "scan-1", scan_body, k=k_scan)
    assert scan_first.status_code == 200
    k_refuse = uniq()
    refuse_body = {"package": "libz", "version": "1.0.0", "day": 0}
    refuse_first = post(http, base_url, "/releases", "feed-1", refuse_body, k=k_refuse)
    assert refuse_first.status_code == 409
    assert err_code(refuse_first) == "already_released"

    assert scan(http, base_url, "d2", 6, [("libz", "2.0.0")], k=uniq()).status_code == 200
    s = get(http, base_url, "/summary", "ops-1").json()
    assert s["day"] == 6
    d1p = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["packages"]
    assert len(d1p) == 1
    assert d1p[0]["package"] == "libz"
    assert d1p[0]["version"] == "1.0.0"

    r = post(http, base_url, "/releases", "feed-1", rel_body, k=k_rel)
    assert r.status_code == 201
    assert r.json() == rel_first.json()
    r = post(http, base_url, "/advisories", "feed-1", adv_body, k=k_adv)
    assert r.status_code == 201
    assert r.json() == adv_first.json()
    r = post(http, base_url, "/plans", "ops-1", plan_body, k=k_plan)
    assert r.status_code == 201
    assert r.json() == plan_first.json()
    r = post(http, base_url, "/deployments/d1/scans", "scan-1", scan_body, k=k_scan)
    assert r.status_code == 200
    assert r.json() == scan_first.json()
    r = post(http, base_url, "/releases", "feed-1", refuse_body, k=k_refuse)
    assert r.status_code == 409
    assert r.json() == refuse_first.json()

    d1 = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(d1["packages"]) == 1
    assert d1["packages"][0]["package"] == "libz"
    assert d1["packages"][0]["version"] == "1.0.0"
    assert d1["last_scan_day"] == 0
    assert get(http, base_url, "/advisories/A2", "ops-1").status_code == 200
    p0 = plan(http, base_url, 0, 1, k=uniq())
    assert p0.status_code == 409
    assert err_code(p0) == "stale_time"

    df_restart(timeout=75.0)

    r = post(http, base_url, "/releases", "feed-1", rel_body, k=k_rel)
    assert r.status_code == 201
    assert r.json() == rel_first.json()
    r = post(http, base_url, "/advisories", "feed-1", adv_body, k=k_adv)
    assert r.status_code == 201
    assert r.json() == adv_first.json()
    r = post(http, base_url, "/plans", "ops-1", plan_body, k=k_plan)
    assert r.status_code == 201
    assert r.json() == plan_first.json()
    r = post(http, base_url, "/deployments/d1/scans", "scan-1", scan_body, k=k_scan)
    assert r.status_code == 200
    assert r.json() == scan_first.json()
    r = post(http, base_url, "/releases", "feed-1", refuse_body, k=k_refuse)
    assert r.status_code == 409
    assert r.json() == refuse_first.json()
    conflict = post(http, base_url, "/releases", "feed-1",
                    {"package": "p1", "version": "1.0.0", "day": 7}, k=k_rel)
    assert conflict.status_code == 409
    assert err_code(conflict) == "idempotency_key_reuse"

    s = get(http, base_url, "/summary", "ops-1").json()
    assert s["day"] == 6
    d1 = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(d1["packages"]) == 1
    assert d1["packages"][0]["package"] == "libz"
    assert d1["packages"][0]["version"] == "1.0.0"
    assert d1["last_scan_day"] == 0
    assert release(http, base_url, "p9", "1.0.0", 6, k=uniq()).status_code == 201
