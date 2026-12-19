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


def dep_packages(resp):
    return [(p["ecosystem"], p["package"], p["version"])
            for p in resp.json()["deployment"]["packages"]]


def exposure_map(resp):
    return {(e["deployment_id"], e["advisory_id"]): e for e in resp.json()["exposures"]}


def exposures_at(http, base_url, day, token="ops-1", known=None):
    params = {"as_of": day}
    if known is not None:
        params["known"] = known
    resp = get(http, base_url, "/exposures", token, params=params)
    assert resp.status_code == 200
    return exposure_map(resp)


@pytest.mark.req("REQ-02")
def test_req02_deployment_installed_software_by_moment_and_late_scans(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for pkg, ver, eco in [
        ("libz", "1.0.0", "wren"), ("libz", "2.0.0", "wren"),
        ("libz", "1.0.0", "plain"), ("libz", "2.0.0", "plain"),
        ("libz", "3.0.0", "plain"), ("alpha", "1.0.0", "heron"),
    ]:
        assert release(http, base_url, pkg, ver, 0, ecosystem=eco).status_code == 201
    assert advisory(http, base_url, "A-wren", "libz", ecosystem="wren",
                    ranges=[{"introduced": "1.0.0", "fixed": "2.0.0"}],
                    day=0).status_code == 201
    assert advisory(http, base_url, "A-plain", "libz", ecosystem="plain",
                    ranges=[{"introduced": "1.0.0", "fixed": "2.5.0"}],
                    day=0).status_code == 201
    assert advisory(http, base_url, "A-heron", "alpha", ecosystem="heron",
                    ranges=[{"introduced": "1.0.0", "fixed": "2.0.0"}],
                    day=0).status_code == 201

    assert scan(http, base_url, "d1", 19, [
        ("wren", "libz", "1.0.0"), ("heron", "alpha", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 10, [("plain", "libz", "3.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 15, [("plain", "libz", "2.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 5, [("plain", "libz", "2.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 10, [("plain", "libz", "2.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 15, [("plain", "libz", "3.0.0")]).status_code == 200

    bad = scan(http, base_url, "d1", 10, [("plain", "libz", "9.9.9")])
    assert bad.status_code == 409
    assert err_code(bad) == "unknown_release"
    dup = scan(http, base_url, "d1", 19, [
        ("plain", "libz", "2.0.0"), ("plain", "libz", "3.0.0")])
    assert dup.status_code == 422
    assert err_code(dup) == "validation_failed"
    bad_eco = scan(http, base_url, "d1", 19, [("rust", "libz", "1.0.0")])
    assert bad_eco.status_code == 422
    assert err_code(bad_eco) == "validation_failed"

    cur = get(http, base_url, "/deployments/d1", "ops-1")
    assert cur.status_code == 200
    assert cur.json()["deployment"]["last_scan_day"] == 19
    assert dep_packages(cur) == [("heron", "alpha", "1.0.0"), ("wren", "libz", "1.0.0")]

    expected_dep = {
        4: ([], None),
        5: ([("plain", "libz", "2.0.0")], 5),
        9: ([("plain", "libz", "2.0.0")], 5),
        10: ([("plain", "libz", "2.0.0")], 10),
        14: ([("plain", "libz", "2.0.0")], 10),
        15: ([("plain", "libz", "3.0.0")], 15),
        18: ([("plain", "libz", "3.0.0")], 15),
        19: ([("heron", "alpha", "1.0.0"), ("wren", "libz", "1.0.0")], 19),
    }
    for day, (pkgs, last_day) in expected_dep.items():
        r = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": day})
        assert r.status_code == 200
        assert dep_packages(r) == pkgs
        assert r.json()["deployment"]["last_scan_day"] == last_day

    at4 = exposures_at(http, base_url, 4)
    assert ("d1", "A-plain") not in at4
    assert ("d1", "A-wren") not in at4
    at5 = exposures_at(http, base_url, 5)
    assert ("d1", "A-plain") in at5
    assert at5[("d1", "A-plain")]["opened_day"] == 5
    assert at5[("d1", "A-plain")]["version"] == "2.0.0"
    assert ("d1", "A-wren") not in at5
    at14 = exposures_at(http, base_url, 14)
    assert at14[("d1", "A-plain")]["opened_day"] == 5
    at15 = exposures_at(http, base_url, 15)
    assert ("d1", "A-plain") not in at15
    assert ("d1", "A-wren") not in at15
    assert ("d1", "A-heron") not in at15
    at19 = exposures_at(http, base_url, 19)
    assert ("d1", "A-plain") not in at19
    assert at19[("d1", "A-wren")]["opened_day"] == 19
    assert at19[("d1", "A-wren")]["version"] == "1.0.0"
    assert at19[("d1", "A-wren")]["ecosystem"] == "wren"
    assert at19[("d1", "A-heron")]["opened_day"] == 19
    assert at19[("d1", "A-heron")]["ecosystem"] == "heron"
    cur_exp = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert ("d1", "A-wren") in cur_exp
    assert ("d1", "A-heron") in cur_exp
    assert ("d1", "A-plain") not in cur_exp


@pytest.mark.req("REQ-02")
def test_req02_late_scan_bounded_by_next_later_scan_and_same_day_order(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0", "3.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", day=0).status_code == 201
    assert scan(http, base_url, "d1", 2, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 5, [("plain", "libz", "3.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 8, [("plain", "libz", "3.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 4, [("plain", "libz", "2.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 5, [("plain", "libz", "1.0.0")]).status_code == 200

    expected = {
        1: ([], None),
        2: ([("plain", "libz", "1.0.0")], 2),
        3: ([("plain", "libz", "1.0.0")], 2),
        4: ([("plain", "libz", "2.0.0")], 4),
        5: ([("plain", "libz", "1.0.0")], 5),
        7: ([("plain", "libz", "1.0.0")], 5),
        8: ([("plain", "libz", "3.0.0")], 8),
    }
    for day, (pkgs, last_day) in expected.items():
        r = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": day})
        assert r.status_code == 200
        assert dep_packages(r) == pkgs
        assert r.json()["deployment"]["last_scan_day"] == last_day
    cur = get(http, base_url, "/deployments/d1", "ops-1")
    assert dep_packages(cur) == [("plain", "libz", "3.0.0")]
    assert cur.json()["deployment"]["last_scan_day"] == 8

    for day in [2, 3]:
        row = exposures_at(http, base_url, day)[("d1", "A1")]
        assert row["opened_day"] == 2
        assert row["version"] == "1.0.0"
    assert ("d1", "A1") not in exposures_at(http, base_url, 4)
    for day in [5, 7]:
        row = exposures_at(http, base_url, day)[("d1", "A1")]
        assert row["opened_day"] == 5
        assert row["version"] == "1.0.0"
    assert ("d1", "A1") not in exposures_at(http, base_url, 8)
    assert ("d1", "A1") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))


@pytest.mark.req("REQ-03")
def test_req03_exposure_membership_uses_moment_installed_and_advisory_state(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "1.2.0", "1.5.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.5.0"}], severity=50, day=2).status_code == 201
    assert scan(http, base_url, "d1", 2, [("plain", "libz", "1.2.0")]).status_code == 200

    assert ("d1", "A1") not in exposures_at(http, base_url, 1)
    at2 = exposures_at(http, base_url, 2)
    assert ("d1", "A1") in at2
    assert at2[("d1", "A1")]["opened_day"] == 2
    assert at2[("d1", "A1")]["version"] == "1.2.0"
    assert at2[("d1", "A1")]["fix_by"] == 92

    assert amend(http, base_url, "A1", {"day": 4, "ranges": [
        {"introduced": "1.0.0", "fixed": "1.2.0"}]}).status_code == 200
    assert ("d1", "A1") in exposures_at(http, base_url, 3)
    assert ("d1", "A1") not in exposures_at(http, base_url, 4)

    assert amend(http, base_url, "A1", {"day": 6, "ranges": [
        {"introduced": "1.0.0", "fixed": "2.0.0"}]}).status_code == 200
    at6 = exposures_at(http, base_url, 6)
    assert at6[("d1", "A1")]["opened_day"] == 6
    assert at6[("d1", "A1")]["fix_by"] == 96

    assert amend(http, base_url, "A1", {"day": 7, "severity": 75}).status_code == 200
    at7 = exposures_at(http, base_url, 7)
    assert at7[("d1", "A1")]["opened_day"] == 6
    assert at7[("d1", "A1")]["fix_by"] == 36
    assert exposures_at(http, base_url, 6)[("d1", "A1")]["fix_by"] == 96
    cur = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert cur[("d1", "A1")]["fix_by"] == 36

    assert withdraw(http, base_url, "A1", {"day": 8}).status_code == 200
    assert ("d1", "A1") in exposures_at(http, base_url, 7)
    assert ("d1", "A1") not in exposures_at(http, base_url, 8)

    assert scan(http, base_url, "d1", 3, [("plain", "libz", "1.0.0")]).status_code == 200
    at2b = exposures_at(http, base_url, 2)
    assert at2b[("d1", "A1")]["version"] == "1.2.0"
    at3 = exposures_at(http, base_url, 3)
    assert at3[("d1", "A1")]["version"] == "1.0.0"
    assert at3[("d1", "A1")]["opened_day"] == 2
    assert ("d1", "A1") in exposures_at(http, base_url, 6)
    assert ("d1", "A1") not in exposures_at(http, base_url, 8)


@pytest.mark.req("REQ-03")
def test_req03_publication_withdrawal_multi_ranges_and_late_scan_revision(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "1.1.0", "1.2.0", "2.5.0", "3.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert scan(http, base_url, "d1", 2, [("plain", "libz", "1.1.0")]).status_code == 200
    assert advisory(http, base_url, "A1", "libz", [
        {"introduced": "1.0.0", "fixed": "1.2.0"},
        {"introduced": "2.0.0", "fixed": "3.0.0"}], severity=50, day=4).status_code == 201
    assert ("d1", "A1") not in exposures_at(http, base_url, 3)
    at4 = exposures_at(http, base_url, 4)[("d1", "A1")]
    assert at4["opened_day"] == 4
    assert at4["version"] == "1.1.0"
    assert at4["fix_by"] == 94

    assert amend(http, base_url, "A1", {"day": 6, "ranges": [
        {"introduced": "1.0.0", "fixed": "1.1.0"}]}).status_code == 200
    assert exposures_at(http, base_url, 5)[("d1", "A1")]["opened_day"] == 4
    assert ("d1", "A1") not in exposures_at(http, base_url, 6)

    assert amend(http, base_url, "A1", {"day": 8, "ranges": [
        {"introduced": "2.0.0", "fixed": "3.0.0"}]}).status_code == 200
    assert ("d1", "A1") not in exposures_at(http, base_url, 7)
    assert ("d1", "A1") not in exposures_at(http, base_url, 8)
    assert scan(http, base_url, "d1", 9, [("plain", "libz", "2.5.0")]).status_code == 200
    at9 = exposures_at(http, base_url, 9)[("d1", "A1")]
    assert at9["opened_day"] == 9
    assert at9["version"] == "2.5.0"
    assert at9["fix_by"] == 99

    assert withdraw(http, base_url, "A1", {"day": 11}).status_code == 200
    assert exposures_at(http, base_url, 10)[("d1", "A1")]["opened_day"] == 9
    assert ("d1", "A1") not in exposures_at(http, base_url, 11)
    assert ("d1", "A1") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert exposures_at(http, base_url, 5)[("d1", "A1")]["version"] == "1.1.0"

    assert scan(http, base_url, "d1", 5, [("plain", "libz", "2.5.0")]).status_code == 200
    at5 = exposures_at(http, base_url, 5)[("d1", "A1")]
    assert at5["opened_day"] == 4
    assert at5["version"] == "2.5.0"
    assert at5["fix_by"] == 94
    assert exposures_at(http, base_url, 4)[("d1", "A1")]["version"] == "1.1.0"
    assert ("d1", "A1") not in exposures_at(http, base_url, 6)
    assert ("d1", "A1") not in exposures_at(http, base_url, 7)
    at8 = exposures_at(http, base_url, 8)[("d1", "A1")]
    assert at8["opened_day"] == 8
    assert at8["version"] == "2.5.0"
    assert at8["fix_by"] == 98
    assert exposures_at(http, base_url, 9)[("d1", "A1")]["opened_day"] == 8
    assert exposures_at(http, base_url, 10)[("d1", "A1")]["fix_by"] == 98
    assert ("d1", "A1") not in exposures_at(http, base_url, 11)
    assert ("d1", "A1") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))


@pytest.mark.req("REQ-06")
def test_req06_fix_by_tracks_read_day_severity_amendments_and_known(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    for aid, sev in [("A100", 100), ("A90", 90), ("A89", 89), ("A70", 70),
                     ("A69", 69), ("A40", 40), ("A39", 39), ("A1", 1),
                     ("A0", 0), ("A-PRE", 39)]:
        assert advisory(http, base_url, aid, "libz", severity=sev, day=0).status_code == 201
    assert amend(http, base_url, "A-PRE", {"day": 5, "severity": 90}).status_code == 200
    assert scan(http, base_url, "d1", 10, [("plain", "libz", "1.0.0")]).status_code == 200

    cur = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    expected = {"A100": 17, "A90": 17, "A89": 40, "A70": 40, "A69": 100,
                "A40": 100, "A39": 190, "A1": 190, "A0": 190, "A-PRE": 17}
    for aid, fix_by in expected.items():
        assert cur[("d1", aid)]["opened_day"] == 10
        assert cur[("d1", aid)]["fix_by"] == fix_by

    assert change(http, base_url, "d1", {"day": 11, "criticality": 5}).status_code == 200
    after_change = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    for aid, fix_by in expected.items():
        assert after_change[("d1", aid)]["opened_day"] == 10
        assert after_change[("d1", aid)]["fix_by"] == fix_by

    assert amend(http, base_url, "A90", {"day": 12, "severity": 69}).status_code == 200
    at11 = exposures_at(http, base_url, 11)
    assert at11[("d1", "A90")]["fix_by"] == 17
    cur12 = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert cur12[("d1", "A90")]["fix_by"] == 100

    assert amend(http, base_url, "A89", {"day": 14, "severity": 39}).status_code == 200
    at13 = exposures_at(http, base_url, 13)
    assert at13[("d1", "A89")]["fix_by"] == 40
    assert at13[("d1", "A90")]["fix_by"] == 100
    cur14 = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    expected14 = {"A100": 17, "A90": 100, "A89": 190, "A70": 40, "A69": 100,
                  "A40": 100, "A39": 190, "A1": 190, "A0": 190, "A-PRE": 17}
    for aid, fix_by in expected14.items():
        assert cur14[("d1", aid)]["opened_day"] == 10
        assert cur14[("d1", aid)]["fix_by"] == fix_by

    assert scan(http, base_url, "d1", 11, [("plain", "libz", "2.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 12, [("plain", "libz", "1.0.0")]).status_code == 200
    assert ("d1", "A90") not in exposures_at(http, base_url, 11)
    k13 = exposures_at(http, base_url, 11, known=13)
    assert k13[("d1", "A90")]["fix_by"] == 17
    assert k13[("d1", "A90")]["opened_day"] == 10
    assert k13[("d1", "A89")]["fix_by"] == 40
    assert ("d1", "A90") not in exposures_at(http, base_url, 11, known=14)

    assert amend(http, base_url, "A69", {"day": 15, "severity": 70}).status_code == 200
    at14 = exposures_at(http, base_url, 14)
    assert at14[("d1", "A69")]["opened_day"] == 12
    assert at14[("d1", "A69")]["fix_by"] == 102
    at15 = exposures_at(http, base_url, 15)
    assert at15[("d1", "A69")]["fix_by"] == 42
    cur15 = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert cur15[("d1", "A69")]["opened_day"] == 12
    assert cur15[("d1", "A69")]["fix_by"] == 42

    assert amend(http, base_url, "A40", {"day": 16, "severity": 39}).status_code == 200
    at15b = exposures_at(http, base_url, 15)
    assert at15b[("d1", "A40")]["fix_by"] == 102
    at16 = exposures_at(http, base_url, 16)
    assert at16[("d1", "A40")]["fix_by"] == 192
    assert at16[("d1", "A69")]["fix_by"] == 42
    cur16 = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert cur16[("d1", "A40")]["opened_day"] == 12
    assert cur16[("d1", "A40")]["fix_by"] == 192
    assert cur16[("d1", "A69")]["fix_by"] == 42


@pytest.mark.req("REQ-29")
def test_req29_deployment_as_of_reconstruction_settings_packages_and_last_scan(http, base_url):
    body = base_reset()
    body["deployments"].append({"deployment_id": "d3", "team_id": "t1",
                                "criticality": 2, "windows": [0]})
    assert reset(http, base_url, body).status_code == 204
    for pkg, ver, eco in [
        ("libz", "1.0.0", "plain"), ("libz", "2.0.0", "plain"),
        ("alpha", "1.0.0", "plain"), ("alpha", "1.0.0", "heron"),
        ("libz", "1.0.0", "wren"),
    ]:
        assert release(http, base_url, pkg, ver, 0, ecosystem=eco).status_code == 201

    assert change(http, base_url, "d1", {"day": 10, "criticality": 2,
                                         "windows": [1, 3]}).status_code == 200
    assert scan(http, base_url, "d1", 10, [
        ("plain", "libz", "1.0.0"), ("heron", "alpha", "1.0.0")]).status_code == 200
    assert change(http, base_url, "d1", {"day": 10, "criticality": 4,
                                         "windows": [5, 6]}).status_code == 200
    assert scan(http, base_url, "d1", 10, [("plain", "alpha", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 20, [
        ("wren", "libz", "1.0.0"), ("plain", "libz", "2.0.0"),
        ("heron", "alpha", "1.0.0")]).status_code == 200
    assert change(http, base_url, "d1", {"day": 20, "criticality": 5,
                                         "windows": [0, 2, 4]}).status_code == 200
    assert scan(http, base_url, "d1", 10, [
        ("plain", "libz", "1.0.0"), ("heron", "alpha", "1.0.0")]).status_code == 200

    cur = get(http, base_url, "/deployments/d1", "ops-1")
    assert cur.status_code == 200
    dep = cur.json()["deployment"]
    assert set(dep.keys()) == {"deployment_id", "team_id", "criticality", "windows",
                               "packages", "last_scan_day"}
    assert dep["deployment_id"] == "d1"
    assert dep["team_id"] == "t1"
    assert dep["criticality"] == 5
    assert dep["windows"] == [0, 2, 4]
    assert dep["last_scan_day"] == 20
    for entry in dep["packages"]:
        assert set(entry.keys()) == {"ecosystem", "package", "version"}
    assert dep_packages(cur) == [
        ("heron", "alpha", "1.0.0"), ("plain", "libz", "2.0.0"),
        ("wren", "libz", "1.0.0")]

    r9 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 9})
    assert r9.status_code == 200
    d9 = r9.json()["deployment"]
    assert d9["criticality"] == 3
    assert d9["windows"] == [0, 1, 2, 3, 4, 5, 6]
    assert d9["last_scan_day"] is None
    assert dep_packages(r9) == []

    expected = {
        0: (3, [0, 1, 2, 3, 4, 5, 6], None, []),
        10: (4, [5, 6], 10, [("heron", "alpha", "1.0.0"), ("plain", "libz", "1.0.0")]),
        15: (4, [5, 6], 10, [("heron", "alpha", "1.0.0"), ("plain", "libz", "1.0.0")]),
        19: (4, [5, 6], 10, [("heron", "alpha", "1.0.0"), ("plain", "libz", "1.0.0")]),
        20: (5, [0, 2, 4], 20, [
            ("heron", "alpha", "1.0.0"), ("plain", "libz", "2.0.0"),
            ("wren", "libz", "1.0.0")]),
    }
    for day, (crit, windows, last_day, pkgs) in expected.items():
        r = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": day})
        assert r.status_code == 200
        d = r.json()["deployment"]
        assert set(d.keys()) == {"deployment_id", "team_id", "criticality", "windows",
                                 "packages", "last_scan_day"}
        assert d["deployment_id"] == "d1"
        assert d["team_id"] == "t1"
        assert d["criticality"] == crit
        assert d["windows"] == windows
        assert d["last_scan_day"] == last_day
        for entry in d["packages"]:
            assert set(entry.keys()) == {"ecosystem", "package", "version"}
        assert dep_packages(r) == pkgs

    d3 = get(http, base_url, "/deployments/d3", "team-1")
    assert d3.status_code == 200
    assert d3.json()["deployment"]["criticality"] == 2
    assert d3.json()["deployment"]["windows"] == [0]
    assert d3.json()["deployment"]["last_scan_day"] is None
    assert dep_packages(d3) == []
    d3_hist = get(http, base_url, "/deployments/d3", "team-1", params={"as_of": 20})
    assert d3_hist.status_code == 200
    assert d3_hist.json()["deployment"]["last_scan_day"] is None
    assert dep_packages(d3_hist) == []

    owner = get(http, base_url, "/deployments/d1", "team-1")
    assert owner.status_code == 200
    assert owner.json()["deployment"]["criticality"] == 5
    assert owner.json()["deployment"]["last_scan_day"] == 20

    for token in ["team-1", "team-2"]:
        hidden = get(http, base_url, "/deployments/d2" if token == "team-1"
                     else "/deployments/d1", token)
        assert hidden.status_code == 404
        assert err_code(hidden) == "not_found"
        hidden_hist = get(http, base_url, "/deployments/d2" if token == "team-1"
                          else "/deployments/d1", token, params={"as_of": 10})
        assert hidden_hist.status_code == 404
        assert err_code(hidden_hist) == "not_found"

    r20_int = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 20})
    r20_str = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": "20"})
    assert r20_int.status_code == 200
    assert r20_str.status_code == 200
    assert r20_int.json()["deployment"] == r20_str.json()["deployment"]
    assert r20_int.json()["deployment"] == dep
    assert r20_str.json()["deployment"]["criticality"] == 5
    assert r20_str.json()["deployment"]["windows"] == [0, 2, 4]
    assert r20_str.json()["deployment"]["last_scan_day"] == 20
    assert dep_packages(r20_str) == [
        ("heron", "alpha", "1.0.0"), ("plain", "libz", "2.0.0"),
        ("wren", "libz", "1.0.0")]
    r0_int = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 0})
    r0_str = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": "0"})
    assert r0_int.status_code == 200
    assert r0_str.status_code == 200
    assert r0_int.json()["deployment"] == r0_str.json()["deployment"]
    assert r0_int.json()["deployment"]["criticality"] == 3
    assert r0_int.json()["deployment"]["last_scan_day"] is None
    assert dep_packages(r0_int) == []
    for bad in [-1, 21, True, 1.5, "abc", "", "3abc", "999999999999999999999",
                "20.0", "2e1", "0x10"]:
        resp = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": bad})
        assert resp.status_code == 422
        assert err_code(resp) == "validation_failed"


@pytest.mark.req("REQ-32")
def test_req32_exposure_lifetime_opened_day_recurrence_and_same_day_events(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0", "3.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", day=0).status_code == 201
    assert scan(http, base_url, "d1", 2, [("plain", "libz", "1.0.0")]).status_code == 200

    cur = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert cur[("d1", "A1")]["opened_day"] == 2
    assert exposures_at(http, base_url, 2)[("d1", "A1")]["opened_day"] == 2
    assert ("d1", "A1") not in exposures_at(http, base_url, 1)

    assert scan(http, base_url, "d1", 5, [("plain", "libz", "2.0.0")]).status_code == 200
    assert ("d1", "A1") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert ("d1", "A1") not in exposures_at(http, base_url, 5)
    assert exposures_at(http, base_url, 4)[("d1", "A1")]["opened_day"] == 2

    assert scan(http, base_url, "d1", 8, [("plain", "libz", "1.0.0")]).status_code == 200
    reopened = exposures_at(http, base_url, 8)
    assert reopened[("d1", "A1")]["opened_day"] == 8
    assert ("d1", "A1") not in exposures_at(http, base_url, 7)

    assert withdraw(http, base_url, "A1", {"day": 12}).status_code == 200
    assert exposures_at(http, base_url, 9)[("d1", "A1")]["opened_day"] == 8
    assert exposures_at(http, base_url, 11)[("d1", "A1")]["opened_day"] == 8
    assert ("d1", "A1") not in exposures_at(http, base_url, 12)
    assert ("d1", "A1") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))

    assert advisory(http, base_url, "A3", "libz", day=15).status_code == 201
    assert scan(http, base_url, "d1", 15, [("plain", "libz", "1.0.0")]).status_code == 200
    assert exposures_at(http, base_url, 15)[("d1", "A3")]["opened_day"] == 15
    assert scan(http, base_url, "d1", 15, [("plain", "libz", "2.0.0")]).status_code == 200
    assert ("d1", "A3") not in exposures_at(http, base_url, 15)
    assert scan(http, base_url, "d1", 15, [("plain", "libz", "1.0.0")]).status_code == 200
    at15 = exposures_at(http, base_url, 15)
    assert at15[("d1", "A3")]["opened_day"] == 15
    assert at15[("d1", "A3")]["fix_by"] == 105

    assert withdraw(http, base_url, "A3", {"day": 17}).status_code == 200
    assert exposures_at(http, base_url, 16)[("d1", "A3")]["opened_day"] == 15
    assert ("d1", "A3") not in exposures_at(http, base_url, 17)
    assert ("d1", "A3") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))

    assert scan(http, base_url, "d1", 10, [("plain", "libz", "2.0.0")]).status_code == 200
    assert ("d1", "A1") in exposures_at(http, base_url, 8)
    assert exposures_at(http, base_url, 8)[("d1", "A1")]["opened_day"] == 8
    assert ("d1", "A1") in exposures_at(http, base_url, 9)
    assert ("d1", "A1") not in exposures_at(http, base_url, 10)
    assert ("d1", "A1") not in exposures_at(http, base_url, 11)
    assert ("d1", "A1") not in exposures_at(http, base_url, 12)
    assert ("d1", "A3") not in exposures_at(http, base_url, 14)
    assert ("d1", "A3") in exposures_at(http, base_url, 15)
    assert exposures_at(http, base_url, 15)[("d1", "A3")]["opened_day"] == 15
    assert exposures_at(http, base_url, 15)[("d1", "A3")]["version"] == "1.0.0"
    assert exposures_at(http, base_url, 15)[("d1", "A3")]["fix_by"] == 105
    assert ("d1", "A3") in exposures_at(http, base_url, 16)
    assert exposures_at(http, base_url, 16)[("d1", "A3")]["opened_day"] == 15
    assert exposures_at(http, base_url, 16)[("d1", "A3")]["fix_by"] == 105
    assert ("d1", "A3") not in exposures_at(http, base_url, 17)
    final = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert ("d1", "A1") not in final
    assert ("d1", "A3") not in final


@pytest.mark.req("REQ-32")
def test_req32_bounded_late_scan_with_prior_exposure_and_recurrence(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", day=0).status_code == 201
    assert scan(http, base_url, "d1", 2, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 15, [("plain", "libz", "1.0.0")]).status_code == 200
    assert withdraw(http, base_url, "A1", {"day": 17}).status_code == 200
    assert scan(http, base_url, "d1", 10, [("plain", "libz", "2.0.0")]).status_code == 200

    for day in [2, 9]:
        row = exposures_at(http, base_url, day)[("d1", "A1")]
        assert row["opened_day"] == 2
        assert row["version"] == "1.0.0"
    for day in [10, 14]:
        assert ("d1", "A1") not in exposures_at(http, base_url, day)
    for day in [15, 16]:
        row = exposures_at(http, base_url, day)[("d1", "A1")]
        assert row["opened_day"] == 15
        assert row["version"] == "1.0.0"
        assert row["fix_by"] == 105
    assert ("d1", "A1") not in exposures_at(http, base_url, 17)
    assert ("d1", "A1") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))

    d10 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 10})
    assert d10.json()["deployment"]["last_scan_day"] == 10
    assert dep_packages(d10) == [("plain", "libz", "2.0.0")]
    d15 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 15})
    assert d15.json()["deployment"]["last_scan_day"] == 15
    assert dep_packages(d15) == [("plain", "libz", "1.0.0")]
    cur = get(http, base_url, "/deployments/d1", "ops-1")
    assert cur.json()["deployment"]["last_scan_day"] == 15
    assert dep_packages(cur) == [("plain", "libz", "1.0.0")]


@pytest.mark.req("REQ-67")
def test_req67_day_then_acceptance_order_same_day_and_late_knowledge(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", severity=50, day=0).status_code == 201
    assert scan(http, base_url, "d1", 5, [("plain", "libz", "1.0.0")]).status_code == 200
    assert amend(http, base_url, "A1", {"day": 5, "severity": 60}).status_code == 200
    assert exploit(http, base_url, "A1", {"day": 5, "since": 5}).status_code == 200
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 9, "day": 5}).status_code == 201
    assert amend(http, base_url, "A1", {"day": 5, "severity": 80}).status_code == 200

    at5 = exposures_at(http, base_url, 5)
    row5 = at5[("d1", "A1")]
    assert row5["opened_day"] == 5
    assert row5["version"] == "1.0.0"
    assert row5["fix_by"] == 35
    assert row5["exploited"] is True
    assert row5["accepted_until"] == 9
    assert row5["overdue"] is False

    assert scan(http, base_url, "d1", 6, [("plain", "libz", "2.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 6, [("plain", "libz", "1.0.0")]).status_code == 200
    d5 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 5})
    assert d5.status_code == 200
    assert d5.json()["deployment"]["last_scan_day"] == 5
    assert dep_packages(d5) == [("plain", "libz", "1.0.0")]
    d6 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 6})
    assert d6.status_code == 200
    assert d6.json()["deployment"]["last_scan_day"] == 6
    assert dep_packages(d6) == [("plain", "libz", "1.0.0")]
    assert amend(http, base_url, "A1", {"day": 6, "severity": 90}).status_code == 200

    cur = exposure_map(get(http, base_url, "/exposures", "ops-1"))
    assert cur[("d1", "A1")]["opened_day"] == 6
    assert cur[("d1", "A1")]["version"] == "1.0.0"
    assert cur[("d1", "A1")]["fix_by"] == 13
    assert cur[("d1", "A1")]["accepted_until"] == 9
    assert cur[("d1", "A1")]["exploited"] is True
    assert cur[("d1", "A1")]["overdue"] is False
    assert exposures_at(http, base_url, 5)[("d1", "A1")]["opened_day"] == 5
    assert exposures_at(http, base_url, 5)[("d1", "A1")]["fix_by"] == 35
    assert exposures_at(http, base_url, 6)[("d1", "A1")]["opened_day"] == 6
    assert exposures_at(http, base_url, 6)[("d1", "A1")]["version"] == "1.0.0"
    assert exposures_at(http, base_url, 6)[("d1", "A1")]["fix_by"] == 13

    assert withdraw(http, base_url, "A1", {"day": 8}).status_code == 200
    assert ("d1", "A1") not in exposures_at(http, base_url, 8)
    assert scan(http, base_url, "d1", 7, [("plain", "libz", "2.0.0")]).status_code == 200
    assert ("d1", "A1") in exposures_at(http, base_url, 6)
    assert exposures_at(http, base_url, 6)[("d1", "A1")]["opened_day"] == 6
    assert ("d1", "A1") not in exposures_at(http, base_url, 7)
    assert ("d1", "A1") not in exposures_at(http, base_url, 8)
    assert ("d1", "A1") not in exposure_map(get(http, base_url, "/exposures", "ops-1"))
    k7 = exposures_at(http, base_url, 7, known=7)
    assert k7[("d1", "A1")]["opened_day"] == 6
    assert k7[("d1", "A1")]["version"] == "1.0.0"
    assert k7[("d1", "A1")]["fix_by"] == 13
    d7 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 7})
    assert d7.status_code == 200
    assert d7.json()["deployment"]["last_scan_day"] == 7
    assert dep_packages(d7) == [("plain", "libz", "2.0.0")]


@pytest.mark.req("REQ-33")
def test_req33_exposure_via_top_level_chains_cycles_exact_fields_and_accepted_until(
        http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    rng = {"introduced": "1.0.0", "fixed": "2.0.0"}

    def rel(pkg, reqs=(), version="1.0.0", day=0):
        body = {"package": pkg, "version": version, "day": day, "ecosystem": "crane",
                "requires": [{"package": p, "range": r} for p, r in reqs]}
        return post(http, base_url, "/releases", "feed-1", body)

    for pkg, reqs in [
        ("top", [("api", rng), ("worker", rng)]),
        ("api", [("mid", rng)]),
        ("worker", [("libz", rng)]),
        ("mid", [("libz", rng)]),
        ("alpha", [("mid", rng)]),
        ("zeta", [("worker", rng)]),
        ("libz", []),
        ("solo", []),
        ("orphan", []),
        ("cyc1", [("cyc2", rng)]),
        ("cyc2", [("cyc1", rng), ("deep", rng)]),
        ("deep", []),
    ]:
        assert rel(pkg, reqs).status_code == 201
    assert rel("alpha", (), version="2.0.0").status_code == 201

    for aid, pkg in [
        ("A-LIBZ", "libz"), ("A-MID", "mid"), ("A-API", "api"),
        ("A-WORK", "worker"), ("A-SOLO", "solo"), ("A-ORPHAN", "orphan"),
        ("A-C1", "cyc1"), ("A-C2", "cyc2"), ("A-DEEP", "deep"),
    ]:
        assert advisory(http, base_url, aid, pkg, ecosystem="crane", day=0).status_code == 201

    pkgs1 = ["top", "api", "worker", "mid", "alpha", "zeta", "libz",
             "solo", "orphan", "cyc1", "cyc2", "deep"]
    assert scan(http, base_url, "d1", 1, [
        ("crane", p, "1.0.0") for p in pkgs1]).status_code == 200

    r = get(http, base_url, "/exposures", "ops-1")
    assert r.status_code == 200
    by_key = exposure_map(r)
    expected_via = {
        ("d1", "A-LIBZ"): ["alpha", "top", "zeta"],
        ("d1", "A-MID"): ["alpha", "top"],
        ("d1", "A-API"): ["top"],
        ("d1", "A-WORK"): ["top", "zeta"],
        ("d1", "A-SOLO"): ["solo"],
        ("d1", "A-ORPHAN"): ["orphan"],
        ("d1", "A-C1"): [],
        ("d1", "A-C2"): [],
        ("d1", "A-DEEP"): [],
    }
    for key, via in expected_via.items():
        assert key in by_key
        assert by_key[key]["via"] == via
    fields = {"deployment_id", "advisory_id", "ecosystem", "package", "version",
              "via", "opened_day", "fix_by", "exploited", "overdue", "accepted_until"}
    for key in expected_via:
        row = by_key[key]
        assert set(row.keys()) == fields
        assert row["accepted_until"] is None

    libz = by_key[("d1", "A-LIBZ")]
    assert libz["deployment_id"] == "d1"
    assert libz["advisory_id"] == "A-LIBZ"
    assert libz["ecosystem"] == "crane"
    assert libz["package"] == "libz"
    assert libz["version"] == "1.0.0"
    assert libz["opened_day"] == 1
    assert libz["fix_by"] == 91
    assert libz["exploited"] is False
    assert libz["overdue"] is False
    assert libz["via"] == ["alpha", "top", "zeta"]
    assert libz["accepted_until"] is None
    solo = by_key[("d1", "A-SOLO")]
    assert solo["via"] == ["solo"]
    assert solo["accepted_until"] is None

    pkgs2 = [("crane", p, "2.0.0" if p == "alpha" else "1.0.0") for p in pkgs1]
    assert scan(http, base_url, "d1", 2, pkgs2).status_code == 200
    r2 = get(http, base_url, "/exposures", "ops-1")
    assert r2.status_code == 200
    by_key2 = exposure_map(r2)
    assert by_key2[("d1", "A-LIBZ")]["via"] == ["top", "zeta"]
    assert by_key2[("d1", "A-MID")]["via"] == ["top"]
    assert by_key2[("d1", "A-API")]["via"] == ["top"]
    assert by_key2[("d1", "A-WORK")]["via"] == ["top", "zeta"]
    assert by_key2[("d1", "A-SOLO")]["via"] == ["solo"]
    assert by_key2[("d1", "A-ORPHAN")]["via"] == ["orphan"]
    assert by_key2[("d1", "A-C1")]["via"] == []
    assert by_key2[("d1", "A-C2")]["via"] == []
    assert by_key2[("d1", "A-DEEP")]["via"] == []
    assert by_key2[("d1", "A-LIBZ")]["opened_day"] == 1
    assert by_key2[("d1", "A-LIBZ")]["fix_by"] == 91
    assert by_key2[("d1", "A-LIBZ")]["accepted_until"] is None
    for key in expected_via:
        assert set(by_key2[key].keys()) == fields

    at1 = exposures_at(http, base_url, 1)
    assert at1[("d1", "A-LIBZ")]["via"] == ["alpha", "top", "zeta"]
    assert at1[("d1", "A-MID")]["via"] == ["alpha", "top"]


@pytest.mark.req("REQ-33")
def test_req33_via_follows_only_requirements_between_packages_run(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    rng = {"introduced": "1.0.0", "fixed": "2.0.0"}

    def rel(pkg, reqs=()):
        body = {"package": pkg, "version": "1.0.0", "day": 0, "ecosystem": "crane",
                "requires": [{"package": p, "range": r} for p, r in reqs]}
        return post(http, base_url, "/releases", "feed-1", body)

    assert rel("libz").status_code == 201
    assert rel("ghost", [("libz", rng)]).status_code == 201
    assert rel("app", [("ghost", rng)]).status_code == 201
    assert rel("direct", [("libz", rng)]).status_code == 201
    assert advisory(http, base_url, "A-LIBZ", "libz", ecosystem="crane", day=0).status_code == 201

    assert scan(http, base_url, "d1", 1, [
        ("crane", "app", "1.0.0"), ("crane", "direct", "1.0.0"),
        ("crane", "libz", "1.0.0")]).status_code == 200
    row1 = exposure_map(get(http, base_url, "/exposures", "ops-1"))[("d1", "A-LIBZ")]
    assert row1["package"] == "libz"
    assert row1["version"] == "1.0.0"
    assert row1["via"] == ["direct"]
    assert set(row1.keys()) == {
        "deployment_id", "advisory_id", "ecosystem", "package", "version",
        "via", "opened_day", "fix_by", "exploited", "overdue", "accepted_until"}

    assert scan(http, base_url, "d1", 2, [
        ("crane", "app", "1.0.0"), ("crane", "libz", "1.0.0")]).status_code == 200
    row2 = exposure_map(get(http, base_url, "/exposures", "ops-1"))[("d1", "A-LIBZ")]
    assert row2["via"] == ["libz"]
    assert row2["opened_day"] == 1
