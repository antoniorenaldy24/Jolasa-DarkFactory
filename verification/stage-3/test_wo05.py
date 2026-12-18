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
        "teams": [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}],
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


def release(http, base_url, pkg, version, day=0, ecosystem=None, requires=None, key=None):
    body = {"package": pkg, "version": version, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    if requires is not None:
        body["requires"] = requires
    return post(http, base_url, "/releases", "feed-1", body, key=key)


def advisory(http, base_url, aid, pkg, ranges, ecosystem=None, severity=50, day=0,
             likelihood=0):
    body = {"advisory_id": aid, "package": pkg, "ranges": ranges,
            "severity": severity, "likelihood": likelihood, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/advisories", "feed-1", body)


def scan(http, base_url, dep, day, packages, key=None):
    entries = [{"ecosystem": e, "package": p, "version": v} for e, p, v in packages]
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1",
                {"day": day, "packages": entries}, key=key)


def change(http, base_url, dep, body):
    return post(http, base_url, f"/deployments/{dep}/changes", "ops-1", body)


def exploit(http, base_url, aid, day):
    return post(http, base_url, f"/advisories/{aid}/exploited", "feed-1", {"day": day})


def plan(http, base_url, day, slots, key=None):
    return post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots}, key=key)


def err_code(resp):
    return resp.json()["error"]["code"]


def do_export(http, base_url):
    return http.get(base_url + "/_test/export", headers=auth("ops-1"), timeout=10)


def do_import(http, base_url, doc):
    return http.post(base_url + "/_test/import", json=doc, timeout=10)


def row_fields(row):
    return {
        "deployment_id": row["deployment_id"],
        "advisory_id": row["advisory_id"],
        "ecosystem": row["ecosystem"],
        "package": row["package"],
        "version": row["version"],
        "via": row["via"],
        "opened_day": row["opened_day"],
        "fix_by": row["fix_by"],
        "exploited": row["exploited"],
        "overdue": row["overdue"],
    }


@pytest.mark.req("REQ-44")
def test_req44_stage2_export_import_ecosystems_empty_requires_continuation_and_as_of(
        http, base_url, previous_base_url):
    old = previous_base_url
    assert reset(http, old, base_reset()).status_code == 204

    r_rel = release(http, old, "libz", "1.0.0", 0, "wren", key="s2-pre-rel")
    assert r_rel.status_code == 201
    rel_body = r_rel.json()
    assert release(http, old, "libz", "2.0.0", 0, "wren").status_code == 201
    assert release(http, old, "app", "1.0.0", 0, "wren").status_code == 201
    assert release(http, old, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, old, "libz", "2.0", 0, "heron").status_code == 201
    assert release(http, old, "libz", "1.0.0", 0, "plain").status_code == 201
    assert release(http, old, "libz", "2.0.0", 0, "plain").status_code == 201

    assert advisory(http, old, "AW", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "wren", 50, 0).status_code == 201
    assert advisory(http, old, "AH", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], "heron", 75, 0).status_code == 201
    assert advisory(http, old, "AP", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "plain", 90, 0).status_code == 201

    r_scan = scan(http, old, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("wren", "app", "1.0.0"),
        ("heron", "libz", "1.0"), ("plain", "libz", "1.0.0")], key="s2-pre-scan")
    assert r_scan.status_code == 200
    scan_body = r_scan.json()
    assert scan(http, old, "d2", 1, [("wren", "libz", "1.0.0")]).status_code == 200
    assert exploit(http, old, "AW", 2).status_code == 200
    assert change(http, old, "d1", {"day": 3, "criticality": 4}).status_code == 200

    r_plan = plan(http, old, 7, 2, key="s2-pre-plan")
    assert r_plan.status_code == 201
    plan_body = r_plan.json()
    r_dup = release(http, old, "libz", "1.0.0", 7, "wren", key="s2-pre-dup")
    assert r_dup.status_code == 409
    assert err_code(r_dup) == "already_released"
    dup_body = r_dup.json()
    r_stale = release(http, old, "libz", "1.0.0", 3, "wren", key="s2-pre-stale")
    assert r_stale.status_code == 409
    assert err_code(r_stale) == "stale_time"
    stale_body = r_stale.json()

    src_summary = get(http, old, "/summary", "ops-1")
    assert src_summary.status_code == 200
    exported = do_export(http, old)
    assert exported.status_code == 200
    doc = exported.json()

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "other", "9.9.9", 0).status_code == 201
    imp = do_import(http, base_url, doc)
    assert imp.status_code == 204

    d1 = get(http, base_url, "/deployments/d1", "team-1")
    assert d1.status_code == 200
    dep = d1.json()["deployment"]
    assert dep["criticality"] == 4
    assert dep["last_scan_day"] == 1
    assert [(p["ecosystem"], p["package"], p["version"]) for p in dep["packages"]] == [
        ("heron", "libz", "1.0"), ("plain", "libz", "1.0.0"),
        ("wren", "app", "1.0.0"), ("wren", "libz", "1.0.0"),
    ]

    rows_resp = get(http, base_url, "/exposures", "ops-1")
    assert rows_resp.status_code == 200
    rows = rows_resp.json()["exposures"]
    expected_rows = [
        {"deployment_id": "d1", "advisory_id": "AH", "ecosystem": "heron",
         "package": "libz", "version": "1.0", "via": ["libz"], "opened_day": 1,
         "fix_by": 31, "exploited": False, "overdue": False},
        {"deployment_id": "d1", "advisory_id": "AP", "ecosystem": "plain",
         "package": "libz", "version": "1.0.0", "via": ["libz"], "opened_day": 1,
         "fix_by": 8, "exploited": False, "overdue": False},
        {"deployment_id": "d1", "advisory_id": "AW", "ecosystem": "wren",
         "package": "libz", "version": "1.0.0", "via": ["libz"], "opened_day": 1,
         "fix_by": 91, "exploited": True, "overdue": False},
        {"deployment_id": "d2", "advisory_id": "AW", "ecosystem": "wren",
         "package": "libz", "version": "1.0.0", "via": ["libz"], "opened_day": 1,
         "fix_by": 91, "exploited": True, "overdue": False},
    ]
    assert [r["deployment_id"] + "/" + r["advisory_id"] for r in rows] == [
        r["deployment_id"] + "/" + r["advisory_id"] for r in expected_rows]
    assert len(rows) == len(expected_rows)
    for row, want in zip(rows, expected_rows):
        view = row_fields(row)
        for field, value in want.items():
            assert view[field] == value

    summary = get(http, base_url, "/summary", "ops-1")
    assert summary.status_code == 200
    sum_body = summary.json()
    assert sum_body["day"] == 7
    assert sum_body["open_exposures"] == 4
    assert sum_body["overdue"] == 0
    assert sum_body["exploited_open"] == 2
    assert sum_body["risk"] == 3660
    old_sum = src_summary.json()
    for field in ("day", "open_exposures", "overdue", "exploited_open", "risk"):
        assert sum_body[field] == old_sum[field]

    team2 = get(http, base_url, "/exposures", "team-2")
    assert team2.status_code == 200
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in team2.json()["exposures"]] == ["d2/AW"]
    team1 = get(http, base_url, "/exposures", "team-1")
    assert team1.status_code == 200
    assert [r["advisory_id"] for r in team1.json()["exposures"]] == ["AH", "AP", "AW"]

    for path in ["/exposures", "/summary", "/deployments/d1"]:
        ok = get(http, base_url, path, "ops-1", params={"as_of": 7})
        assert ok.status_code == 200
        for bad in [6, 0, 3, 8, -1, 99]:
            resp = get(http, base_url, path, "ops-1", params={"as_of": bad})
            assert resp.status_code == 422
            assert err_code(resp) == "validation_failed"
    hist_sum = get(http, base_url, "/summary", "ops-1", params={"as_of": 7})
    assert hist_sum.status_code == 200
    assert hist_sum.json()["day"] == 7
    assert hist_sum.json()["risk"] == 3660
    hist_dep = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 7})
    assert hist_dep.status_code == 200
    assert hist_dep.json()["deployment"]["criticality"] == 4
    hist_rows = get(http, base_url, "/exposures", "ops-1",
                    params={"as_of": 7, "ecosystem": "wren"})
    assert hist_rows.status_code == 200
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in hist_rows.json()["exposures"]] == ["d1/AW", "d2/AW"]

    replay_rel = release(http, base_url, "libz", "1.0.0", 0, "wren", key="s2-pre-rel")
    assert replay_rel.status_code == 201
    assert replay_rel.json() == rel_body
    replay_scan = scan(http, base_url, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("wren", "app", "1.0.0"),
        ("heron", "libz", "1.0"), ("plain", "libz", "1.0.0")], key="s2-pre-scan")
    assert replay_scan.status_code == 200
    assert replay_scan.json() == scan_body
    replay_plan = plan(http, base_url, 7, 2, key="s2-pre-plan")
    assert replay_plan.status_code == 201
    assert replay_plan.json() == plan_body
    replay_dup = release(http, base_url, "libz", "1.0.0", 7, "wren", key="s2-pre-dup")
    assert replay_dup.status_code == 409
    assert replay_dup.json() == dup_body
    replay_stale = release(http, base_url, "libz", "1.0.0", 3, "wren", key="s2-pre-stale")
    assert replay_stale.status_code == 409
    assert replay_stale.json() == stale_body

    stale = release(http, base_url, "newpkg", "1.0.0", 6)
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"
    dup = release(http, base_url, "libz", "1.0.0", 8, "wren")
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"
    assert release(http, base_url, "newpkg", "1.0.0", 8).status_code == 201
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 8
    assert get(http, base_url, "/summary", "ops-1",
               params={"as_of": 8}).status_code == 200
    assert get(http, base_url, "/summary", "ops-1",
               params={"as_of": 7}).status_code == 200
    below = get(http, base_url, "/summary", "ops-1", params={"as_of": 6})
    assert below.status_code == 422
    assert err_code(below) == "validation_failed"

    assert reset(http, old, base_reset()).status_code == 204
    assert release(http, old, "libz", "1.0.0", 0).status_code == 201
    assert release(http, old, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, old, "P1", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], severity=60, day=0).status_code == 201
    assert scan(http, old, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    plain_export = do_export(http, old)
    assert plain_export.status_code == 200

    assert reset(http, base_url, base_reset()).status_code == 204
    assert do_import(http, base_url, plain_export.json()).status_code == 204
    plain_d1 = get(http, base_url, "/deployments/d1", "team-1")
    assert plain_d1.status_code == 200
    assert [(p["ecosystem"], p["package"], p["version"])
            for p in plain_d1.json()["deployment"]["packages"]] == [
        ("plain", "libz", "1.0.0")]
    plain_rows = get(http, base_url, "/exposures", "ops-1")
    assert plain_rows.status_code == 200
    plain_list = plain_rows.json()["exposures"]
    assert len(plain_list) == 1
    assert plain_list[0]["ecosystem"] == "plain"
    assert plain_list[0]["package"] == "libz"
    assert plain_list[0]["version"] == "1.0.0"
    assert plain_list[0]["via"] == ["libz"]
    assert plain_list[0]["opened_day"] == 1
    assert plain_list[0]["fix_by"] == 91
    plain_sum = get(http, base_url, "/summary", "ops-1")
    assert plain_sum.status_code == 200
    assert plain_sum.json()["day"] == 1
    assert plain_sum.json()["open_exposures"] == 1
    assert plain_sum.json()["risk"] == 180
    assert get(http, base_url, "/summary", "ops-1",
               params={"as_of": 1}).status_code == 200
    plain_below = get(http, base_url, "/summary", "ops-1", params={"as_of": 0})
    assert plain_below.status_code == 422
    assert err_code(plain_below) == "validation_failed"
    assert release(http, base_url, "later", "1.0.0", 2).status_code == 201
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 2


@pytest.mark.req("REQ-44")
def test_req44_native_stage3_export_import_preserves_requires_and_past(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204

    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "3.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "app", "1.0.0", 0, "wren", [
        {"package": "libz", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]).status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, "wren", [
        {"package": "libz", "range": {"introduced": "2.0.0", "fixed": "3.0.0"}}]).status_code == 201
    assert release(http, base_url, "worker", "1.0.0", 0, "wren", [
        {"package": "libz", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]).status_code == 201
    assert advisory(http, base_url, "AW", "libz",
                    [{"introduced": "1.0.0", "fixed": "3.0.0"}], "wren", 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("wren", "app", "1.0.0"),
        ("wren", "worker", "1.0.0")]).status_code == 200
    assert change(http, base_url, "d1", {"day": 2, "criticality": 4}).status_code == 200
    assert scan(http, base_url, "d1", 3, [
        ("wren", "libz", "2.0.0"), ("wren", "app", "2.0.0")]).status_code == 200
    assert plan(http, base_url, 4, 3).status_code == 201

    exported = do_export(http, base_url)
    assert exported.status_code == 200
    doc = exported.json()

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "other", "1.0.0", 0).status_code == 201
    assert do_import(http, base_url, doc).status_code == 204

    current = get(http, base_url, "/deployments/d1", "team-1")
    assert current.status_code == 200
    dep = current.json()["deployment"]
    assert dep["criticality"] == 4
    assert dep["last_scan_day"] == 3
    assert [(p["ecosystem"], p["package"], p["version"]) for p in dep["packages"]] == [
        ("wren", "app", "2.0.0"), ("wren", "libz", "2.0.0")]

    rows = get(http, base_url, "/exposures", "ops-1")
    assert rows.status_code == 200
    now_rows = rows.json()["exposures"]
    assert len(now_rows) == 1
    assert now_rows[0]["deployment_id"] == "d1"
    assert now_rows[0]["advisory_id"] == "AW"
    assert now_rows[0]["ecosystem"] == "wren"
    assert now_rows[0]["package"] == "libz"
    assert now_rows[0]["version"] == "2.0.0"
    assert now_rows[0]["via"] == ["app"]
    assert now_rows[0]["opened_day"] == 1
    assert now_rows[0]["fix_by"] == 91

    day1_rows = get(http, base_url, "/exposures", "ops-1", params={"as_of": 1})
    assert day1_rows.status_code == 200
    old_rows = day1_rows.json()["exposures"]
    assert len(old_rows) == 1
    assert old_rows[0]["version"] == "1.0.0"
    assert old_rows[0]["via"] == ["app", "worker"]
    assert old_rows[0]["opened_day"] == 1
    assert old_rows[0]["fix_by"] == 91
    day1_dep = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 1})
    assert day1_dep.status_code == 200
    assert day1_dep.json()["deployment"]["criticality"] == 3
    assert day1_dep.json()["deployment"]["last_scan_day"] == 1
    assert [(p["ecosystem"], p["package"], p["version"])
            for p in day1_dep.json()["deployment"]["packages"]] == [
        ("wren", "app", "1.0.0"), ("wren", "libz", "1.0.0"),
        ("wren", "worker", "1.0.0")]
    day2_dep = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 2})
    assert day2_dep.status_code == 200
    assert day2_dep.json()["deployment"]["criticality"] == 4
    assert day2_dep.json()["deployment"]["last_scan_day"] == 1
    day3_rows = get(http, base_url, "/exposures", "ops-1", params={"as_of": 3})
    assert day3_rows.status_code == 200
    assert day3_rows.json()["exposures"][0]["version"] == "2.0.0"
    assert day3_rows.json()["exposures"][0]["via"] == ["app"]
    assert get(http, base_url, "/summary", "ops-1",
               params={"as_of": 1}).json()["day"] == 1
    assert get(http, base_url, "/summary", "ops-1",
               params={"as_of": 4}).json()["day"] == 4
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 4
