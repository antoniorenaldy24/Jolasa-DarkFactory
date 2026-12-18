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


def change(http, base_url, dep, body, key=None):
    return post(http, base_url, f"/deployments/{dep}/changes", "ops-1", body, key=key)


def exploit(http, base_url, aid, day, key=None):
    return post(http, base_url, f"/advisories/{aid}/exploited", "feed-1",
                {"day": day}, key=key)


def do_export(http, base_url):
    return http.get(base_url + "/_test/export", headers=auth("ops-1"), timeout=10)


def do_import(http, base_url, doc):
    return http.post(base_url + "/_test/import", json=doc, timeout=10)


def err_code(resp):
    return resp.json()["error"]["code"]


def exposure_map(resp):
    return {(e["deployment_id"], e["advisory_id"]): e for e in resp.json()["exposures"]}


@pytest.mark.req("REQ-44")
def test_req44_stage3_import_continuation_replay_and_late_scan_bounds(
        http, base_url, previous_base_url):
    old = previous_base_url
    assert reset(http, old, base_reset()).status_code == 204
    r_rel = release(http, old, "pkg", "1.0.0", 0, key="s3-pre-rel")
    assert r_rel.status_code == 201
    rel_body = r_rel.json()
    assert release(http, old, "pkg", "2.0.0", 0).status_code == 201
    r_adv = advisory(http, old, "A1", "pkg",
                     [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                     key="s3-pre-adv")
    assert r_adv.status_code == 201
    r_scan1 = scan(http, old, "d1", 1, [("plain", "pkg", "1.0.0")], key="s3-pre-scan1")
    assert r_scan1.status_code == 200
    r_scan10 = scan(http, old, "d1", 10, [("plain", "pkg", "1.0.0")], key="s3-pre-scan10")
    assert r_scan10.status_code == 200
    scan10_body = r_scan10.json()
    assert scan(http, old, "d2", 1, [("plain", "pkg", "1.0.0")]).status_code == 200
    r_chg = change(http, old, "d1", {"day": 3, "criticality": 4}, key="s3-pre-chg")
    assert r_chg.status_code == 200
    r_exp = exploit(http, old, "A1", 2, key="s3-pre-exp")
    assert r_exp.status_code == 200
    r_dup = release(http, old, "pkg", "1.0.0", 0, key="s3-pre-dup")
    assert r_dup.status_code == 409
    assert err_code(r_dup) == "already_released"
    dup_body = r_dup.json()
    r_stale = release(http, old, "newpkg", "1.0.0", 5, key="s3-pre-stale")
    assert r_stale.status_code == 409
    assert err_code(r_stale) == "stale_time"
    stale_body = r_stale.json()

    exported = do_export(http, old)
    assert exported.status_code == 200
    doc = exported.json()

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "other", "9.9.9", 0).status_code == 201
    assert do_import(http, base_url, doc).status_code == 204

    dep = get(http, base_url, "/deployments/d1", "ops-1")
    assert dep.status_code == 200
    dep_body = dep.json()["deployment"]
    assert dep_body["criticality"] == 4
    assert dep_body["last_scan_day"] == 10
    assert [(p["ecosystem"], p["package"], p["version"])
            for p in dep_body["packages"]] == [("plain", "pkg", "1.0.0")]

    adv = get(http, base_url, "/advisories/A1", "ops-1")
    assert adv.status_code == 200
    adv_body = adv.json()["advisory"]
    assert adv_body["amended_day"] is None
    assert adv_body["withdrawn_day"] is None
    assert adv_body["exploited_day"] == 2
    assert [(r["introduced"], r["fixed"]) for r in adv_body["ranges"]] == [
        ("1.0.0", "2.0.0")]
    assert adv_body["severity"] == 50

    rows_resp = get(http, base_url, "/exposures", "ops-1", params={"limit": 500})
    assert rows_resp.status_code == 200
    rows = exposure_map(rows_resp)
    assert set(rows) == {("d1", "A1"), ("d2", "A1")}
    for key in [("d1", "A1"), ("d2", "A1")]:
        row = rows[key]
        assert row["opened_day"] == 1
        assert row["fix_by"] == 91
        assert row["exploited"] is True
        assert row["overdue"] is False
        assert row["accepted_until"] is None

    summary = get(http, base_url, "/summary", "ops-1")
    assert summary.status_code == 200
    sum_body = summary.json()
    assert sum_body["day"] == 10
    assert sum_body["open_exposures"] == 2
    assert sum_body["overdue"] == 0
    assert sum_body["exploited_open"] == 2
    assert sum_body["risk"] == 3000

    replay_rel = release(http, base_url, "pkg", "1.0.0", 0, key="s3-pre-rel")
    assert replay_rel.status_code == 201
    assert replay_rel.json() == rel_body
    replay_scan = scan(http, base_url, "d1", 10, [("plain", "pkg", "1.0.0")],
                       key="s3-pre-scan10")
    assert replay_scan.status_code == 200
    assert replay_scan.json() == scan10_body
    replay_dup = release(http, base_url, "pkg", "1.0.0", 0, key="s3-pre-dup")
    assert replay_dup.status_code == 409
    assert replay_dup.json() == dup_body
    replay_stale = release(http, base_url, "newpkg", "1.0.0", 5, key="s3-pre-stale")
    assert replay_stale.status_code == 409
    assert replay_stale.json() == stale_body

    for params in [
        {"as_of": 5, "known": 9},
        {"as_of": 5, "known": 0},
        {"as_of": 5, "known": -1},
        {"as_of": 5, "known": 11},
        {"as_of": 5, "known": True},
        {"as_of": 5, "known": "10"},
        {"known": 10},
    ]:
        bad = get(http, base_url, "/exposures", "ops-1", params=params)
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"
        bad_sum = get(http, base_url, "/summary", "ops-1", params=params)
        assert bad_sum.status_code == 422
        assert err_code(bad_sum) == "validation_failed"
    ok = get(http, base_url, "/exposures", "ops-1", params={"as_of": 5, "known": 10})
    assert ok.status_code == 200
    assert set(exposure_map(ok)) == {("d1", "A1"), ("d2", "A1")}
    ok_sum = get(http, base_url, "/summary", "ops-1", params={"as_of": 5, "known": 10})
    assert ok_sum.status_code == 200
    assert ok_sum.json()["day"] == 5

    for dep_id, day in [("d1", 9), ("d2", 9), ("d1", 0)]:
        below = scan(http, base_url, dep_id, day, [("plain", "pkg", "1.0.0")])
        assert below.status_code == 409
        assert err_code(below) == "stale_time"
    at = scan(http, base_url, "d1", 10, [("plain", "pkg", "1.0.0")])
    assert at.status_code == 200
    above = scan(http, base_url, "d1", 11, [("plain", "pkg", "2.0.0")])
    assert above.status_code == 200
    assert release(http, base_url, "newpkg", "1.0.0", 11).status_code == 201
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 11

    known10 = get(http, base_url, "/exposures", "ops-1", params={"as_of": 5, "known": 10})
    assert known10.status_code == 200
    assert set(exposure_map(known10)) == {("d1", "A1"), ("d2", "A1")}
    known11 = get(http, base_url, "/summary", "ops-1", params={"as_of": 5, "known": 11})
    assert known11.status_code == 200
    assert known11.json()["day"] == 5
    for bad_known in [9, 12]:
        bad = get(http, base_url, "/exposures", "ops-1",
                  params={"as_of": 5, "known": bad_known})
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"
