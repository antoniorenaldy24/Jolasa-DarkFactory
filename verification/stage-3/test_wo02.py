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
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1",
        "scanner_token": "scan-1",
        "ops_token": "ops-1",
    }


def release(http, base_url, body, ecosystem="wren"):
    return post(http, base_url, "/releases", "feed-1", dict(body, ecosystem=ecosystem))


def advisory(http, base_url, aid, pkg, ecosystem="wren"):
    return post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": aid, "ecosystem": ecosystem, "package": pkg,
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0,
    })


def scan(http, base_url, dep, day, packages):
    entries = [{"ecosystem": e, "package": p, "version": v} for e, p, v in packages]
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1",
                {"day": day, "packages": entries})


@pytest.mark.req("REQ-33")
def test_req33_via_top_level_reachability_order_dedup_cycles_rescan_and_isolation(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204

    assert release(http, base_url, {"package": "zeta", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "worker", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]}).status_code == 201
    assert release(http, base_url, {"package": "alpha", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "mid", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]}).status_code == 201
    assert release(http, base_url, {"package": "top", "version": "1.0.0", "day": 0,
                                    "requires": [
                                        {"package": "api", "range": {
                                            "introduced": "1.0.0", "fixed": "2.0.0"}},
                                        {"package": "worker", "range": {
                                            "introduced": "1.0.0", "fixed": "2.0.0"}},
                                    ]}).status_code == 201
    assert release(http, base_url, {"package": "api", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "mid", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]}).status_code == 201
    assert release(http, base_url, {"package": "worker", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "libz", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]}).status_code == 201
    assert release(http, base_url, {"package": "mid", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "libz", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "solo", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "cyc1", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "cyc2", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]}).status_code == 201
    assert release(http, base_url, {"package": "cyc2", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "cyc1", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]}).status_code == 201
    assert release(http, base_url, {"package": "alpha", "version": "2.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "top", "version": "2.0.0", "day": 0}).status_code == 201

    assert release(http, base_url, {"package": "api", "version": "1.0.0", "day": 0,
                                    "requires": [{"package": "libz", "range": {
                                        "introduced": "1.0.0", "fixed": "2.0.0"}}]},
                   ecosystem="plain").status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0},
                   ecosystem="plain").status_code == 201

    for aid, pkg in [("A-LIBZ", "libz"), ("A-MID", "mid"), ("A-API", "api"),
                     ("A-WORK", "worker"), ("A-SOLO", "solo"),
                     ("A-C1", "cyc1"), ("A-C2", "cyc2")]:
        assert advisory(http, base_url, aid, pkg).status_code == 201
    assert advisory(http, base_url, "AP-LIBZ", "libz", ecosystem="plain").status_code == 201

    assert scan(http, base_url, "d1", 1, [
        ("wren", "alpha", "1.0.0"),
        ("wren", "zeta", "1.0.0"),
        ("wren", "top", "1.0.0"),
        ("wren", "api", "1.0.0"),
        ("wren", "worker", "1.0.0"),
        ("wren", "mid", "1.0.0"),
        ("wren", "libz", "1.0.0"),
        ("wren", "solo", "1.0.0"),
        ("wren", "cyc1", "1.0.0"),
        ("wren", "cyc2", "1.0.0"),
    ]).status_code == 200
    assert scan(http, base_url, "d2", 1, [
        ("plain", "api", "1.0.0"),
        ("plain", "libz", "1.0.0"),
    ]).status_code == 200

    r = get(http, base_url, "/exposures", "ops-1")
    assert r.status_code == 200
    rows = r.json()["exposures"]
    by_key = {(e["deployment_id"], e["advisory_id"]): e for e in rows}
    d1_keys = [(e["deployment_id"], e["advisory_id"]) for e in rows if e["deployment_id"] == "d1"]
    assert d1_keys == sorted(d1_keys)

    libz = by_key[("d1", "A-LIBZ")]
    assert libz["ecosystem"] == "wren"
    assert libz["package"] == "libz"
    assert libz["version"] == "1.0.0"
    assert libz["opened_day"] == 1
    assert libz["fix_by"] == 31
    assert libz["exploited"] is False
    assert libz["overdue"] is False
    assert libz["via"] == ["alpha", "top", "zeta"]

    assert by_key[("d1", "A-MID")]["via"] == ["alpha", "top"]
    assert by_key[("d1", "A-API")]["via"] == ["top"]
    assert by_key[("d1", "A-WORK")]["via"] == ["top", "zeta"]
    assert by_key[("d1", "A-SOLO")]["via"] == ["solo"]
    assert by_key[("d1", "A-C1")]["via"] == []
    assert by_key[("d1", "A-C2")]["via"] == []

    d2 = by_key[("d2", "AP-LIBZ")]
    assert d2["ecosystem"] == "plain"
    assert d2["package"] == "libz"
    assert d2["version"] == "1.0.0"
    assert d2["opened_day"] == 1
    assert d2["fix_by"] == 31
    assert d2["exploited"] is False
    assert d2["overdue"] is False
    assert d2["via"] == ["api"]
    assert not any(e["deployment_id"] == "d2" and e["advisory_id"].startswith("A-")
                   for e in rows)

    assert scan(http, base_url, "d1", 2, [
        ("wren", "alpha", "2.0.0"),
        ("wren", "zeta", "1.0.0"),
        ("wren", "top", "2.0.0"),
        ("wren", "api", "1.0.0"),
        ("wren", "worker", "1.0.0"),
        ("wren", "mid", "1.0.0"),
        ("wren", "libz", "1.0.0"),
        ("wren", "solo", "1.0.0"),
        ("wren", "cyc1", "1.0.0"),
        ("wren", "cyc2", "1.0.0"),
    ]).status_code == 200
    r2 = get(http, base_url, "/exposures", "ops-1")
    assert r2.status_code == 200
    rows2 = r2.json()["exposures"]
    by_key2 = {(e["deployment_id"], e["advisory_id"]): e for e in rows2}
    assert by_key2[("d1", "A-LIBZ")]["via"] == ["api", "zeta"]
    assert by_key2[("d1", "A-MID")]["via"] == ["api"]
    assert by_key2[("d1", "A-WORK")]["via"] == ["zeta"]
    assert by_key2[("d1", "A-API")]["via"] == ["api"]
    assert by_key2[("d1", "A-SOLO")]["via"] == ["solo"]
    assert by_key2[("d1", "A-C1")]["via"] == []
    assert by_key2[("d1", "A-C2")]["via"] == []
    assert by_key2[("d1", "A-LIBZ")]["version"] == "1.0.0"
    assert by_key2[("d1", "A-LIBZ")]["opened_day"] == 1
    assert by_key2[("d1", "A-LIBZ")]["fix_by"] == 31
    assert by_key2[("d1", "A-LIBZ")]["exploited"] is False
    assert by_key2[("d1", "A-LIBZ")]["overdue"] is False
