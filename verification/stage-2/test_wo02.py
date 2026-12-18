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


def setup(http, base_url, body=None):
    resp = reset(http, base_url, body or base_reset())
    assert resp.status_code == 204


def err_code(resp):
    return resp.json()["error"]["code"]


def release(http, base_url, pkg, version, day=0, ecosystem=None):
    body = {"package": pkg, "version": version, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/releases", "feed-1", body)


def advisory(http, base_url, aid, pkg, ranges, severity=50, day=0, ecosystem=None):
    body = {"advisory_id": aid, "package": pkg, "ranges": ranges,
            "severity": severity, "likelihood": 10, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/advisories", "feed-1", body)


def scan(http, base_url, dep, day, packages):
    body = {"day": day, "packages": []}
    for p in packages:
        entry = {"package": p[0], "version": p[1]}
        if len(p) > 2 and p[2] is not None:
            entry["ecosystem"] = p[2]
        body["packages"].append(entry)
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1", body)


def exposures(http, base_url, token="ops-1", params=None):
    r = get(http, base_url, "/exposures", token, params=params)
    assert r.status_code == 200
    return r.json()


@pytest.mark.req("REQ-29")
def test_req29_deployment_packages_ecosystem_order_and_fields(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 1, "windows": [2]},
    ]
    setup(http, base_url, body)

    r = get(http, base_url, "/deployments/d1", "team-1")
    assert r.status_code == 200
    d = r.json()["deployment"]
    assert {k: d[k] for k in ("deployment_id", "team_id", "criticality",
                              "windows", "packages", "last_scan_day")} == {
        "deployment_id": "d1", "team_id": "t1", "criticality": 3,
        "windows": [0, 3, 6], "packages": [], "last_scan_day": None}

    scan_pkgs = [
        ("zlib", "1.0.0", "wren"),
        ("a-lib", "1.0.0", "heron"),
        ("libz", "1.0.0", "wren"),
        ("libz", "1.0.0", "crane"),
        ("libz", "1.0.0", None),
        ("m10", "1.0.0", "heron"),
        ("m2", "1.0.0", "heron"),
        ("a-lib", "1.0.0", None),
        ("zlib", "1.0.0", "plain"),
        ("m10", "1.0.0", "crane"),
        ("m2", "1.0.0", "crane"),
        ("a-lib", "1.0.0", "wren"),
    ]
    for pkg, ver, eco in scan_pkgs:
        r_rel = release(http, base_url, pkg, ver, 0, eco)
        assert r_rel.status_code == 201, (pkg, ver, eco, r_rel.text)

    r_scan = scan(http, base_url, "d1", 4, scan_pkgs)
    assert r_scan.status_code == 200, r_scan.text
    dep_scan = r_scan.json()["deployment"]
    assert {k: dep_scan[k] for k in ("deployment_id", "team_id", "criticality",
                                     "windows", "last_scan_day")} == {
        "deployment_id": "d1", "team_id": "t1", "criticality": 3,
        "windows": [0, 3, 6], "last_scan_day": 4}

    expected = [
        {"ecosystem": "crane", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "crane", "package": "m10", "version": "1.0.0"},
        {"ecosystem": "crane", "package": "m2", "version": "1.0.0"},
        {"ecosystem": "heron", "package": "a-lib", "version": "1.0.0"},
        {"ecosystem": "heron", "package": "m10", "version": "1.0.0"},
        {"ecosystem": "heron", "package": "m2", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "a-lib", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "zlib", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "a-lib", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "zlib", "version": "1.0.0"},
    ]
    got = [{k: p[k] for k in ("ecosystem", "package", "version")}
           for p in dep_scan["packages"]]
    assert got == expected

    for token in ("team-1", "ops-1"):
        r_get = get(http, base_url, "/deployments/d1", token)
        assert r_get.status_code == 200
        d_get = r_get.json()["deployment"]
        assert {k: d_get[k] for k in ("deployment_id", "team_id", "criticality",
                                      "windows", "last_scan_day")} == {
            "deployment_id": "d1", "team_id": "t1", "criticality": 3,
            "windows": [0, 3, 6], "last_scan_day": 4}
        got_get = [{k: p[k] for k in ("ecosystem", "package", "version")}
                   for p in d_get["packages"]]
        assert got_get == expected

    r_other = get(http, base_url, "/deployments/d1", "team-2")
    assert r_other.status_code == 404
    assert err_code(r_other) == "not_found"
    r_unknown = get(http, base_url, "/deployments/ghost", "team-1")
    assert r_unknown.status_code == 404
    assert err_code(r_unknown) == "not_found"
    for token in ("feed-1", "scan-1"):
        r_forbidden = get(http, base_url, "/deployments/d1", token)
        assert r_forbidden.status_code == 403
        assert err_code(r_forbidden) == "forbidden"
    for token in (None, "no-such-token"):
        r_unauth = get(http, base_url, "/deployments/d1", token)
        assert r_unauth.status_code == 401
        assert err_code(r_unauth) == "unauthenticated"

    r_d2 = get(http, base_url, "/deployments/d2", "team-2")
    assert r_d2.status_code == 200
    assert r_d2.json()["deployment"]["packages"] == []
    assert r_d2.json()["deployment"]["last_scan_day"] is None


@pytest.mark.req("REQ-35")
def test_req35_exposures_ecosystem_filter_with_filters_and_visibility(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body)

    ranges = {"wren": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
              "heron": [{"introduced": "1.0", "fixed": "2.0"}],
              "crane": [{"introduced": "1.0", "fixed": "2.0"}],
              "plain": [{"introduced": "1.0.0", "fixed": "2.0.0"}]}
    for eco in ("wren", "heron", "crane", "plain"):
        assert release(http, base_url, "libz", ranges[eco][0]["introduced"], 0, eco).status_code == 201
        assert release(http, base_url, "libz", ranges[eco][0]["fixed"], 0, eco).status_code == 201
    for i in range(5):
        for eco in ("wren", "heron", "crane", "plain"):
            assert advisory(http, base_url, f"{eco[0].upper()}{i}", "libz",
                            ranges[eco], 50, 0, eco).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("libz", "1.0.0", "wren"),
        ("libz", "1.0", "heron"),
        ("libz", "1.0", "crane"),
        ("libz", "1.0.0", None),
    ]).status_code == 200
    assert scan(http, base_url, "d2", 1, [
        ("libz", "1.0.0", "wren"),
        ("libz", "1.0", "heron"),
    ]).status_code == 200

    everything = exposures(http, base_url)
    assert everything["has_more"] is False
    assert len(everything["exposures"]) == 5 * 4 + 5 * 2

    expected_ids = {
        "wren": {"W0", "W1", "W2", "W3", "W4"},
        "heron": {"H0", "H1", "H2", "H3", "H4"},
        "crane": {"C0", "C1", "C2", "C3", "C4"},
        "plain": {"P0", "P1", "P2", "P3", "P4"},
    }
    for eco, ids in expected_ids.items():
        r = get(http, base_url, "/exposures", "ops-1", params={"ecosystem": eco})
        assert r.status_code == 200
        page = r.json()
        assert page["has_more"] is False
        rows = page["exposures"]
        assert len(rows) == len(ids) * (2 if eco in ("wren", "heron") else 1)
        assert all(e["ecosystem"] == eco for e in rows)
        assert {e["advisory_id"] for e in rows} == ids
        keys = [(e["deployment_id"], e["advisory_id"]) for e in rows]
        assert keys == sorted(keys)

    r = get(http, base_url, "/exposures", "ops-1",
            params={"ecosystem": "wren", "deployment_id": "d2"})
    assert r.status_code == 200
    rows = r.json()["exposures"]
    assert [(e["deployment_id"], e["advisory_id"]) for e in rows] == [
        ("d2", "W0"), ("d2", "W1"), ("d2", "W2"), ("d2", "W3"), ("d2", "W4")]
    assert all(e["ecosystem"] == "wren" for e in rows)

    r = get(http, base_url, "/exposures", "ops-1",
            params={"ecosystem": "heron", "deployment_id": "d1"})
    assert r.status_code == 200
    assert [(e["deployment_id"], e["advisory_id"]) for e in r.json()["exposures"]] == [
        ("d1", "H0"), ("d1", "H1"), ("d1", "H2"), ("d1", "H3"), ("d1", "H4")]

    r = get(http, base_url, "/exposures", "ops-1",
            params={"ecosystem": "crane", "limit": 2})
    assert r.status_code == 200
    page = r.json()
    assert page["has_more"] is True
    assert [(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]] == [
        ("d1", "C0"), ("d1", "C1")]

    r = get(http, base_url, "/exposures", "ops-1",
            params={"ecosystem": "crane", "limit": 2, "after": "d1/C1"})
    assert r.status_code == 200
    page = r.json()
    assert page["has_more"] is True
    assert [(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]] == [
        ("d1", "C2"), ("d1", "C3")]

    r = get(http, base_url, "/exposures", "ops-1",
            params={"ecosystem": "plain", "after": "d1/P4"})
    assert r.status_code == 200
    assert r.json()["exposures"] == []
    assert r.json()["has_more"] is False

    r = get(http, base_url, "/exposures", "team-1", params={"ecosystem": "plain"})
    assert r.status_code == 200
    rows = r.json()["exposures"]
    assert len(rows) == 5
    assert all(e["deployment_id"] == "d1" and e["ecosystem"] == "plain" for e in rows)

    r = get(http, base_url, "/exposures", "team-2", params={"ecosystem": "crane"})
    assert r.status_code == 200
    assert r.json()["exposures"] == []
    assert r.json()["has_more"] is False

    r = get(http, base_url, "/exposures", "team-2", params={"ecosystem": "wren"})
    assert r.status_code == 200
    rows = r.json()["exposures"]
    assert len(rows) == 5
    assert all(e["deployment_id"] == "d2" and e["ecosystem"] == "wren" for e in rows)

    for bad in ["npm", "", "Plain", "WREN", "5", "wren,heron"]:
        r_bad = get(http, base_url, "/exposures", "ops-1", params={"ecosystem": bad})
        assert r_bad.status_code == 422, repr(bad)
        assert err_code(r_bad) == "validation_failed"
    r_bad2 = get(http, base_url, "/exposures", "team-1",
                 params={"ecosystem": "heron", "deployment_id": "d2"})
    assert r_bad2.status_code == 404
    assert err_code(r_bad2) == "not_found"
    for token in ("feed-1", "scan-1"):
        r_forbidden = get(http, base_url, "/exposures", token, params={"ecosystem": "wren"})
        assert r_forbidden.status_code == 403
        assert err_code(r_forbidden) == "forbidden"
