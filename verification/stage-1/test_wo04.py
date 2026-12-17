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


def release(http, base_url, pkg, ver, day):
    return post(http, base_url, "/releases", "feed-1", {"package": pkg, "version": ver, "day": day})


def advisory(http, base_url, aid, pkg, ranges, sev, day, lik=10):
    return post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": aid, "package": pkg, "ranges": ranges,
        "severity": sev, "likelihood": lik, "day": day})


def scan(http, base_url, did, day, pkgs):
    return post(http, base_url, f"/deployments/{did}/scans", "scan-1",
                {"day": day, "packages": [{"package": p, "version": v} for p, v in pkgs]})


def plan(http, base_url, day, slots):
    r = post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots})
    assert r.status_code == 201
    return r.json()["plan"]


def exposures(http, base_url, token="ops-1", params=None):
    r = get(http, base_url, "/exposures", token, params=params)
    assert r.status_code == 200
    return r.json()["exposures"]


def ver_key(v):
    return tuple(int(x) for x in v.split("."))


@pytest.mark.req("REQ-04")
def test_req04_plan_eligibility_constraints(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [1]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 3, "windows": [0, 2]},
        {"deployment_id": "d4", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d5", "team_id": "t1", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body)
    released = set()
    for p, vers in [
        ("liba", ["0.9.0", "1.0.0", "1.5.0", "2.0.0", "2.5.0"]),
        ("libb", ["1.0.0"]),
        ("libc", ["1.0.0", "3.0.0"]),
        ("libd", ["1.0.0", "1.1.0"]),
        ("libe", ["1.0.0", "2.0.0", "3.0.0"]),
        ("unused", ["1.0.0", "2.0.0"]),
    ]:
        for v in vers:
            assert release(http, base_url, p, v, 0).status_code == 201
            released.add((p, v))
    assert advisory(http, base_url, "A1", "liba", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "A2", "libd", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "A3", "libe", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "AU", "unused", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    installed = {
        "d1": {"liba": "1.0.0", "libb": "1.0.0", "libc": "3.0.0"},
        "d2": {"liba": "1.0.0", "libd": "1.0.0"},
        "d3": {"libd": "1.0.0"},
        "d4": {"libe": "1.0.0"},
        "d5": {"libc": "1.0.0"},
    }
    windows = {"d1": [0], "d2": [1], "d3": [0, 2], "d4": [0], "d5": [0]}
    for did, pkgs in installed.items():
        assert scan(http, base_url, did, 1, list(pkgs.items())).status_code == 200

    p0 = plan(http, base_url, 7, 10)
    assert p0["day"] == 7
    assert p0["slots"] == 10
    ups = p0["upgrades"]
    assert len(ups) <= 10
    ids = [(u["deployment_id"], u["package"]) for u in ups]
    assert len(ids) == len(set(ids))
    for u in ups:
        assert u["deployment_id"] in windows
        assert 7 % 7 in windows[u["deployment_id"]]
        assert u["package"] in installed[u["deployment_id"]]
        assert (u["package"], u["version"]) in released
        assert ver_key(u["version"]) > ver_key(installed[u["deployment_id"]][u["package"]])
    assert ("d2", "liba") not in ids
    assert ("d2", "libd") not in ids
    assert not any(u["package"] == "unused" for u in ups)
    assert not any(u["package"] == "libb" for u in ups)
    assert not any(u["deployment_id"] == "d1" and u["package"] == "libc" for u in ups)
    assert not any(u["deployment_id"] == "d3" and u["package"] == "liba" for u in ups)
    assert ("d1", "liba") in ids
    assert ("d4", "libe") in ids
    liba_vers = [u["version"] for u in ups if u["deployment_id"] == "d1" and u["package"] == "liba"]
    assert len(liba_vers) == 1
    assert liba_vers[0] in {"1.5.0", "2.0.0", "2.5.0"}
    libe_vers = [u["version"] for u in ups if u["deployment_id"] == "d4" and u["package"] == "libe"]
    assert len(libe_vers) == 1
    assert libe_vers[0] in {"2.0.0", "3.0.0"}

    body = base_reset()
    body["deployments"] = [
        {"deployment_id": f"d{i}", "team_id": "t1", "criticality": 3, "windows": [0]}
        for i in range(1, 6)
    ]
    setup(http, base_url, body)
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    for i in range(1, 6):
        assert scan(http, base_url, f"d{i}", 1, [("libz", "1.0.0")]).status_code == 200
    p = plan(http, base_url, 7, 2)
    ups = p["upgrades"]
    assert len(ups) == 2
    assert len({(u["deployment_id"], u["package"]) for u in ups}) == 2
    for u in ups:
        assert u["deployment_id"] in {f"d{i}" for i in range(1, 6)}
        assert u["package"] == "libz"
        assert u["version"] == "2.0.0"
    p0 = plan(http, base_url, 14, 0)
    assert p0["upgrades"] == []

    body = base_reset()
    body["deployments"] = [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]}]
    setup(http, base_url, body)
    assert release(http, base_url, "libz", "1.9.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.10.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", [{"introduced": "1.9.0", "fixed": "1.10.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.9.0")]).status_code == 200
    p = plan(http, base_url, 7, 5)
    ups = p["upgrades"]
    assert len(ups) == 1
    assert ups[0]["deployment_id"] == "d1"
    assert ups[0]["package"] == "libz"
    assert ups[0]["version"] == "1.10.0"

    body = base_reset()
    body["deployments"] = [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]}]
    setup(http, base_url, body)
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200
    p = plan(http, base_url, 7, 5)
    assert p["upgrades"] == []

    body = base_reset()
    body["deployments"] = [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]}]
    setup(http, base_url, body)
    for pkg in ["libz", "libq"]:
        for v in ["1.0.0", "2.0.0"]:
            assert release(http, base_url, pkg, v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "A2", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "AQ", "libq", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200
    p = plan(http, base_url, 7, 10)
    ups = p["upgrades"]
    assert len(ups) == 1
    assert ups[0]["deployment_id"] == "d1"
    assert ups[0]["package"] == "libz"
    assert ups[0]["version"] == "2.0.0"

    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [1]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body)
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0.0")]).status_code == 200
    p = plan(http, base_url, 7, 10)
    ups = p["upgrades"]
    assert len(ups) == 1
    assert ups[0]["deployment_id"] == "d2"
    assert ups[0]["package"] == "libz"
    assert ups[0]["version"] == "2.0.0"


@pytest.mark.req("REQ-05")
def test_req05_plan_full_whenever_eligible_exposure_closure_exists(http, base_url):
    body = base_reset()
    body["deployments"] = [
        {"deployment_id": f"d{i}", "team_id": "t1", "criticality": 3, "windows": [0]}
        for i in range(1, 7)
    ]
    setup(http, base_url, body)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    release(http, base_url, "harmless", "1.0.0", 0)
    release(http, base_url, "harmless", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    for i in range(1, 6):
        scan(http, base_url, f"d{i}", 1, [("libz", "1.0.0")])
    scan(http, base_url, "d6", 1, [("harmless", "1.0.0")])

    p2 = plan(http, base_url, 7, 2)
    assert len(p2["upgrades"]) == 2
    assert all(u["package"] == "libz" for u in p2["upgrades"])
    assert len({u["deployment_id"] for u in p2["upgrades"]}) == 2

    p5 = plan(http, base_url, 14, 5)
    assert len(p5["upgrades"]) == 5
    assert {u["deployment_id"] for u in p5["upgrades"]} == {"d1", "d2", "d3", "d4", "d5"}

    p9 = plan(http, base_url, 21, 9)
    assert len(p9["upgrades"]) == 5
    assert all(u["package"] == "libz" for u in p9["upgrades"])
    assert not any(u["deployment_id"] == "d6" for u in p9["upgrades"])

    p0 = plan(http, base_url, 28, 0)
    assert p0["upgrades"] == []

    body2 = base_reset()
    body2["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [0]},
    ]
    setup(http, base_url, body2)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    release(http, base_url, "inside", "1.0.0", 0)
    release(http, base_url, "inside", "1.5.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    advisory(http, base_url, "A2", "inside", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d1", 1, [("libz", "1.0.0"), ("inside", "1.0.0")])
    scan(http, base_url, "d2", 1, [("inside", "1.0.0")])
    p = plan(http, base_url, 7, 10)
    assert [(u["deployment_id"], u["package"]) for u in p["upgrades"]] == [("d1", "libz")]
    assert p["upgrades"][0]["version"] == "2.0.0"


@pytest.mark.req("REQ-37")
def test_req37_plan_does_not_install_and_reported_upgrade_closes_exposure(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "1.5.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    release(http, base_url, "libz", "3.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d1", 1, [("libz", "1.0.0")])

    p = plan(http, base_url, 2, 1)
    assert len(p["upgrades"]) == 1
    assert p["upgrades"][0]["deployment_id"] == "d1"
    assert p["upgrades"][0]["package"] == "libz"
    assert p["upgrades"][0]["version"] == "2.0.0"

    dep = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(dep["packages"]) == 1
    assert dep["packages"][0]["package"] == "libz"
    assert dep["packages"][0]["version"] == "1.0.0"
    assert dep["last_scan_day"] == 1
    rows = [e for e in exposures(http, base_url) if e["deployment_id"] == "d1"]
    assert len(rows) == 1
    assert rows[0]["version"] == "1.0.0"

    applied = scan(http, base_url, "d1", 2, [("libz", "2.0.0")])
    assert applied.status_code == 200
    ap = applied.json()["deployment"]["packages"]
    assert len(ap) == 1
    assert ap[0]["package"] == "libz"
    assert ap[0]["version"] == "2.0.0"
    assert applied.json()["deployment"]["last_scan_day"] == 2
    dep = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(dep["packages"]) == 1
    assert dep["packages"][0]["package"] == "libz"
    assert dep["packages"][0]["version"] == "2.0.0"
    assert not any(e["deployment_id"] == "d1" for e in exposures(http, base_url))

    body2 = base_reset()
    body2["deployments"] = [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]}]
    setup(http, base_url, body2)
    for v in ["1.0.0", "2.0.0", "3.0.0"]:
        release(http, base_url, "libz", v, 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    advisory(http, base_url, "A2", "libz", [{"introduced": "1.0.0", "fixed": "3.0.0"}], 50, 0)
    scan(http, base_url, "d1", 1, [("libz", "1.0.0")])
    p = plan(http, base_url, 2, 5)
    assert len([u for u in p["upgrades"] if u["package"] == "libz"]) <= 1
    dep = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert len(dep["packages"]) == 1
    assert dep["packages"][0]["package"] == "libz"
    assert dep["packages"][0]["version"] == "1.0.0"
    assert len([e for e in exposures(http, base_url) if e["deployment_id"] == "d1"]) == 2

    scan(http, base_url, "d1", 3, [("libz", "2.0.0")])
    rows = {e["advisory_id"]: e for e in exposures(http, base_url) if e["deployment_id"] == "d1"}
    assert "A1" not in rows
    assert "A2" in rows
    assert rows["A2"]["version"] == "2.0.0"
    scan(http, base_url, "d1", 4, [("libz", "3.0.0")])
    assert not any(e["deployment_id"] == "d1" for e in exposures(http, base_url))
