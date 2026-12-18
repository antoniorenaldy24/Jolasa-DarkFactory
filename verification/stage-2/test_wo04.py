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


def release(http, base_url, body, key=None, token="feed-1", ecosystem=None):
    if ecosystem is not None:
        body = dict(body, ecosystem=ecosystem)
    return post(http, base_url, "/releases", token, body, key=key)


def advisory(http, base_url, body, key=None, ecosystem=None):
    if ecosystem is not None:
        body = dict(body, ecosystem=ecosystem)
    return post(http, base_url, "/advisories", "feed-1", body, key=key)


def scan(http, base_url, dep, body, key=None):
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1", body, key=key)


def plan(http, base_url, body, key=None):
    return post(http, base_url, "/plans", "ops-1", body, key=key)


def err_code(resp):
    return resp.json()["error"]["code"]


@pytest.mark.req("REQ-44")
def test_req44_import_stage1_export_defaults_plain_continues_and_replays(http, base_url, previous_base_url):
    old = previous_base_url
    assert reset(http, old, base_reset()).status_code == 204

    r1 = release(http, old, {"package": "libz", "version": "1.0.0", "day": 0}, key="pre-rel")
    assert r1.status_code == 201
    r1_body = r1.json()
    assert release(http, old, {"package": "libz", "version": "2.0.0", "day": 0}).status_code == 201
    assert release(http, old, {"package": "libq", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, old, {"package": "libq", "version": "2.0.0", "day": 0}).status_code == 201
    assert advisory(http, old, {
        "advisory_id": "A1", "package": "libz", "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert advisory(http, old, {
        "advisory_id": "AQ", "package": "libq", "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 75, "likelihood": 10, "day": 0}).status_code == 201
    r_scan = scan(http, old, "d1", {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}]},
                  key="pre-scan")
    assert r_scan.status_code == 200
    r_scan_body = r_scan.json()
    assert scan(http, old, "d2", {"day": 1, "packages": [{"package": "libq", "version": "1.0.0"}]}).status_code == 200

    r_plan = plan(http, old, {"day": 7, "slots": 2}, key="pre-plan")
    assert r_plan.status_code == 201
    r_plan_body = r_plan.json()
    r_dup = release(http, old, {"package": "libz", "version": "1.0.0", "day": 7}, key="pre-dup")
    assert r_dup.status_code == 409
    assert err_code(r_dup) == "already_released"
    r_dup_body = r_dup.json()
    r_stale = release(http, old, {"package": "libz", "version": "1.0.0", "day": 3}, key="pre-stale")
    assert r_stale.status_code == 409
    assert err_code(r_stale) == "stale_time"
    r_stale_body = r_stale.json()

    r_export = get(http, old, "/_test/export", "ops-1")
    assert r_export.status_code == 200
    exported = r_export.json()

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "other", "version": "9.9.9", "day": 0}).status_code == 201
    r_import = http.post(base_url + "/_test/import", json=exported, timeout=10)
    assert r_import.status_code == 204

    d1 = get(http, base_url, "/deployments/d1", "team-1")
    assert d1.status_code == 200
    d1_pkgs = [(p["ecosystem"], p["package"], p["version"])
               for p in d1.json()["deployment"]["packages"]]
    assert d1_pkgs == [("plain", "libz", "1.0.0")]
    d2 = get(http, base_url, "/deployments/d2", "team-2")
    assert d2.status_code == 200
    d2_pkgs = [(p["ecosystem"], p["package"], p["version"])
               for p in d2.json()["deployment"]["packages"]]
    assert d2_pkgs == [("plain", "libq", "1.0.0")]

    rows = get(http, base_url, "/exposures", "ops-1")
    assert rows.status_code == 200
    got = sorted((e["deployment_id"], e["advisory_id"], e["ecosystem"], e["package"],
                  e["version"], e["opened_day"], e["fix_by"]) for e in rows.json()["exposures"])
    assert got == [
        ("d1", "A1", "plain", "libz", "1.0.0", 1, 91),
        ("d2", "AQ", "plain", "libq", "1.0.0", 1, 31),
    ]

    summary = get(http, base_url, "/summary", "ops-1")
    assert summary.status_code == 200
    summary_body = summary.json()
    assert summary_body["day"] == 7
    assert summary_body["open_exposures"] == 2
    assert summary_body["overdue"] == 0
    assert summary_body["exploited_open"] == 0
    assert summary_body["risk"] == 300

    replay_scan = scan(http, base_url, "d1",
                       {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}]},
                       key="pre-scan")
    assert replay_scan.status_code == 200
    assert replay_scan.json() == r_scan_body
    replay_stale = release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 3},
                           key="pre-stale")
    assert replay_stale.status_code == 409
    assert replay_stale.json() == r_stale_body

    replay_rel = release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}, key="pre-rel")
    assert replay_rel.status_code == 201
    assert replay_rel.json() == r1_body
    replay_plan = plan(http, base_url, {"day": 7, "slots": 2}, key="pre-plan")
    assert replay_plan.status_code == 201
    assert replay_plan.json() == r_plan_body
    replay_dup = release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 7}, key="pre-dup")
    assert replay_dup.status_code == 409
    assert replay_dup.json() == r_dup_body

    stale = release(http, base_url, {"package": "late", "version": "1.0.0", "day": 3})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"

    dup = release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 7})
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"

    p8 = plan(http, base_url, {"day": 8, "slots": 2})
    assert p8.status_code == 201
    ups = {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
           for u in p8.json()["plan"]["upgrades"]}
    assert ups == {
        ("d1", "plain", "libz", "2.0.0"),
        ("d2", "plain", "libq", "2.0.0"),
    }
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 8


@pytest.mark.req("REQ-44")
def test_req44_native_stage2_export_import_preserves_ecosystems_and_replay(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "libz", "version": "1.0", "day": 0},
                   ecosystem="heron").status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "2.0", "day": 0},
                   ecosystem="heron").status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0},
                   ecosystem="wren").status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "2.0.0", "day": 0},
                   ecosystem="wren").status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "2.0.0", "day": 0}).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "AH", "package": "libz", "ranges": [{"introduced": "1.0", "fixed": "2.0"}],
        "severity": 50, "likelihood": 10, "day": 0}, ecosystem="heron").status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "AW", "package": "libz", "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}, ecosystem="wren").status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "AP", "package": "libz", "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    r_scan = scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "libz", "version": "1.0", "ecosystem": "heron"},
        {"package": "libz", "version": "1.0.0", "ecosystem": "wren"},
        {"package": "libz", "version": "1.0.0"},
    ]}, key="native-scan")
    assert r_scan.status_code == 200
    scan_body = r_scan.json()
    r_plan = plan(http, base_url, {"day": 7, "slots": 1}, key="native-plan")
    assert r_plan.status_code == 201
    plan_body = r_plan.json()

    exported = get(http, base_url, "/_test/export", "ops-1")
    assert exported.status_code == 200
    doc = exported.json()

    assert reset(http, base_url, base_reset()).status_code == 204
    assert http.post(base_url + "/_test/import", json=doc, timeout=10).status_code == 204

    dep = get(http, base_url, "/deployments/d1", "team-1")
    assert dep.status_code == 200
    pkgs = [(p["ecosystem"], p["package"], p["version"]) for p in dep.json()["deployment"]["packages"]]
    assert pkgs == [("heron", "libz", "1.0"), ("plain", "libz", "1.0.0"), ("wren", "libz", "1.0.0")]

    rows = get(http, base_url, "/exposures", "ops-1").json()["exposures"]
    assert {(e["ecosystem"], e["advisory_id"], e["version"]) for e in rows} == {
        ("heron", "AH", "1.0"), ("wren", "AW", "1.0.0"), ("plain", "AP", "1.0.0")}

    summary = get(http, base_url, "/summary", "ops-1")
    assert summary.status_code == 200
    summary_body = summary.json()
    assert summary_body["day"] == 7
    assert summary_body["open_exposures"] == 3
    assert summary_body["overdue"] == 0
    assert summary_body["exploited_open"] == 0
    assert summary_body["risk"] == 450

    replay_scan = scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "libz", "version": "1.0", "ecosystem": "heron"},
        {"package": "libz", "version": "1.0.0", "ecosystem": "wren"},
        {"package": "libz", "version": "1.0.0"},
    ]}, key="native-scan")
    assert replay_scan.status_code == 200
    assert replay_scan.json() == scan_body
    replay_plan = plan(http, base_url, {"day": 7, "slots": 1}, key="native-plan")
    assert replay_plan.status_code == 201
    assert replay_plan.json() == plan_body

    stale = release(http, base_url, {"package": "late", "version": "1.0.0", "day": 2})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"

    p8 = plan(http, base_url, {"day": 8, "slots": 3})
    assert p8.status_code == 201
    ups = {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
           for u in p8.json()["plan"]["upgrades"]}
    assert ups == {
        ("d1", "heron", "libz", "2.0"),
        ("d1", "wren", "libz", "2.0.0"),
        ("d1", "plain", "libz", "2.0.0"),
    }
