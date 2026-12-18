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


def base_reset(deployments=None):
    return {
        "teams": [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}],
        "deployments": deployments or [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1",
        "scanner_token": "scan-1",
        "ops_token": "ops-1",
    }


def release(http, base_url, pkg, version, day=0, ecosystem=None, requires=None):
    body = {"package": pkg, "version": version, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    if requires is not None:
        body["requires"] = requires
    return post(http, base_url, "/releases", "feed-1", body)


def advisory(http, base_url, aid, pkg, ranges, ecosystem=None, severity=50, day=0,
             likelihood=0):
    body = {"advisory_id": aid, "package": pkg, "ranges": ranges,
            "severity": severity, "likelihood": likelihood, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    return post(http, base_url, "/advisories", "feed-1", body)


def scan(http, base_url, dep, day, packages):
    entries = [{"ecosystem": e, "package": p, "version": v} for e, p, v in packages]
    return post(http, base_url, f"/deployments/{dep}/scans", "scan-1",
                {"day": day, "packages": entries})


def change(http, base_url, dep, body):
    return post(http, base_url, f"/deployments/{dep}/changes", "ops-1", body)


def exploit(http, base_url, aid, day):
    return post(http, base_url, f"/advisories/{aid}/exploited", "feed-1", {"day": day})


def err_code(resp):
    return resp.json()["error"]["code"]


def dep_view(resp):
    dep = resp.json()["deployment"]
    return dep


def row_view(row):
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


def exposure_view(row):
    return row_view(row)


@pytest.mark.req("REQ-29")
def test_req29_deployment_as_of_history_settings_scans_and_auth(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204

    for pkg, eco in [("alpha", "plain"), ("gamma", "crane"), ("beta", "heron"),
                     ("libz", "wren"), ("zulu", "wren")]:
        assert release(http, base_url, pkg, "1.0.0", 0, eco).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201

    assert scan(http, base_url, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("plain", "alpha", "1.0.0"),
        ("heron", "beta", "1.0.0"), ("crane", "gamma", "1.0.0"),
    ]).status_code == 200
    assert scan(http, base_url, "d1", 4, [
        ("wren", "zulu", "1.0.0"), ("wren", "libz", "1.0.0"),
    ]).status_code == 200
    assert change(http, base_url, "d1", {"day": 5, "criticality": 4,
                                         "windows": [2, 5]}).status_code == 200
    assert scan(http, base_url, "d1", 6, [("wren", "libz", "2.0.0")]).status_code == 200

    current = dep_view(get(http, base_url, "/deployments/d1", "team-1"))
    assert current["criticality"] == 4
    assert current["windows"] == [2, 5]
    assert current["last_scan_day"] == 6
    assert len(current["packages"]) == 1
    assert {k: current["packages"][0][k] for k in ("ecosystem", "package", "version")} == {
        "ecosystem": "wren", "package": "libz", "version": "2.0.0"}

    r0 = dep_view(get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 0}))
    assert r0["criticality"] == 3
    assert r0["windows"] == [0, 1, 2, 3, 4, 5, 6]
    assert r0["packages"] == []
    assert r0["last_scan_day"] is None

    r1 = dep_view(get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 1}))
    assert r1["criticality"] == 3
    assert r1["windows"] == [0, 1, 2, 3, 4, 5, 6]
    assert r1["last_scan_day"] == 1
    assert len(r1["packages"]) == 4
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in r1["packages"]] == [
        {"ecosystem": "crane", "package": "gamma", "version": "1.0.0"},
        {"ecosystem": "heron", "package": "beta", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "alpha", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
    ]

    r4 = dep_view(get(http, base_url, "/deployments/d1", "team-1", params={"as_of": "4"}))
    assert r4["criticality"] == 3
    assert r4["windows"] == [0, 1, 2, 3, 4, 5, 6]
    assert r4["last_scan_day"] == 4
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in r4["packages"]] == [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "zulu", "version": "1.0.0"},
    ]

    r5 = dep_view(get(http, base_url, "/deployments/d1", "team-1", params={"as_of": 5}))
    assert r5["criticality"] == 4
    assert r5["windows"] == [2, 5]
    assert r5["last_scan_day"] == 4
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in r5["packages"]] == [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "zulu", "version": "1.0.0"},
    ]

    r6 = dep_view(get(http, base_url, "/deployments/d1", "team-1", params={"as_of": 6}))
    assert r6["criticality"] == 4
    assert r6["windows"] == [2, 5]
    assert r6["last_scan_day"] == 6
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in r6["packages"]] == [
        {"ecosystem": "wren", "package": "libz", "version": "2.0.0"},
    ]

    r_d2 = dep_view(get(http, base_url, "/deployments/d2", "team-2", params={"as_of": 3}))
    assert r_d2["criticality"] == 2
    assert r_d2["windows"] == [0, 1, 2, 3, 4, 5, 6]
    assert r_d2["packages"] == []
    assert r_d2["last_scan_day"] is None

    assert get(http, base_url, "/deployments/d1", "ops-1",
               params={"as_of": 6}).status_code == 200
    assert get(http, base_url, "/deployments/d1", "team-1",
               params={"as_of": 6}).status_code == 200
    other = get(http, base_url, "/deployments/d1", "team-2", params={"as_of": 6})
    unknown = get(http, base_url, "/deployments/ghost", "team-1", params={"as_of": 6})
    assert other.status_code == 404
    assert unknown.status_code == 404
    assert err_code(other) == "not_found"
    assert err_code(unknown) == "not_found"
    assert get(http, base_url, "/deployments/d1", "feed-1",
               params={"as_of": 6}).status_code == 403
    assert get(http, base_url, "/deployments/d1", "scan-1",
               params={"as_of": 6}).status_code == 403

    for bad in [-1, 7, 100, "x", "1.5", "", "3abc"]:
        resp = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": bad})
        assert resp.status_code == 422
        assert err_code(resp) == "validation_failed"


@pytest.mark.req("REQ-35")
def test_req35_exposures_as_of_history_filters_pagination_and_invalid(http, base_url):
    deployments = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
    ]
    assert reset(http, base_url, base_reset(deployments)).status_code == 204

    libz_req_1 = [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]
    libz_req_2 = [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "3.0.0"}}]
    assert release(http, base_url, "app", "1.0.0", 0, "wren", libz_req_1).status_code == 201
    assert release(http, base_url, "app", "2.0.0", 0, "wren", libz_req_2).status_code == 201
    assert release(http, base_url, "worker", "1.0.0", 0, "wren", libz_req_1).status_code == 201
    for v in ["1.0.0", "1.5.0", "2.0.0", "3.0.0"]:
        assert release(http, base_url, "libz", v, 0, "wren").status_code == 201
    assert release(http, base_url, "tool", "1.0.0", 0, "heron").status_code == 201

    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "wren", 50, 0).status_code == 201
    assert advisory(http, base_url, "A5", "libz",
                    [{"introduced": "1.0.0", "fixed": "3.0.0"}], "wren", 85, 0).status_code == 201
    assert advisory(http, base_url, "A2", "tool",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "heron", 95, 0).status_code == 201

    assert scan(http, base_url, "d1", 1, [
        ("wren", "libz", "1.0.0"), ("wren", "app", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("wren", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d3", 1, [("heron", "tool", "1.0.0")]).status_code == 200
    assert exploit(http, base_url, "A2", 2).status_code == 200
    assert scan(http, base_url, "d1", 2, [
        ("wren", "libz", "1.5.0"), ("wren", "app", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 3, [
        ("wren", "libz", "1.5.0"), ("wren", "app", "1.0.0"),
        ("wren", "worker", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 4, [("wren", "libz", "1.5.0")]).status_code == 200
    assert scan(http, base_url, "d1", 5, [
        ("wren", "libz", "2.0.0"), ("wren", "app", "2.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 6, [("wren", "libz", "3.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 8, [
        ("wren", "libz", "1.5.0"), ("wren", "app", "1.0.0")]).status_code == 200
    assert exploit(http, base_url, "A1", 9).status_code == 200

    def exp(dep, aid, version, via, opened, fix_by, exploited, overdue, eco="wren", pkg="libz"):
        return {
            "deployment_id": dep, "advisory_id": aid, "ecosystem": eco, "package": pkg,
            "version": version, "via": via, "opened_day": opened, "fix_by": fix_by,
            "exploited": exploited, "overdue": overdue,
        }

    expected = {
        0: [],
        1: [
            exp("d1", "A1", "1.0.0", ["app"], 1, 91, False, False),
            exp("d1", "A5", "1.0.0", ["app"], 1, 31, False, False),
            exp("d2", "A1", "1.0.0", ["libz"], 1, 91, False, False),
            exp("d2", "A5", "1.0.0", ["libz"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, False, False, "heron", "tool"),
        ],
        2: [
            exp("d1", "A1", "1.5.0", ["app"], 1, 91, False, False),
            exp("d1", "A5", "1.5.0", ["app"], 1, 31, False, False),
            exp("d2", "A1", "1.0.0", ["libz"], 1, 91, False, False),
            exp("d2", "A5", "1.0.0", ["libz"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, False, "heron", "tool"),
        ],
        3: [
            exp("d1", "A1", "1.5.0", ["app", "worker"], 1, 91, False, False),
            exp("d1", "A5", "1.5.0", ["app", "worker"], 1, 31, False, False),
            exp("d2", "A1", "1.0.0", ["libz"], 1, 91, False, False),
            exp("d2", "A5", "1.0.0", ["libz"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, False, "heron", "tool"),
        ],
        4: [
            exp("d1", "A1", "1.5.0", ["libz"], 1, 91, False, False),
            exp("d1", "A5", "1.5.0", ["libz"], 1, 31, False, False),
            exp("d2", "A1", "1.0.0", ["libz"], 1, 91, False, False),
            exp("d2", "A5", "1.0.0", ["libz"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, False, "heron", "tool"),
        ],
        5: [
            exp("d1", "A5", "2.0.0", ["app"], 1, 31, False, False),
            exp("d2", "A1", "1.0.0", ["libz"], 1, 91, False, False),
            exp("d2", "A5", "1.0.0", ["libz"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, False, "heron", "tool"),
        ],
        6: [
            exp("d1", "A5", "2.0.0", ["app"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, False, "heron", "tool"),
        ],
        7: [
            exp("d1", "A5", "2.0.0", ["app"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, False, "heron", "tool"),
        ],
        8: [
            exp("d1", "A1", "1.5.0", ["app"], 8, 98, False, False),
            exp("d1", "A5", "1.5.0", ["app"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, False, "heron", "tool"),
        ],
        9: [
            exp("d1", "A1", "1.5.0", ["app"], 8, 98, True, False),
            exp("d1", "A5", "1.5.0", ["app"], 1, 31, False, False),
            exp("d3", "A2", "1.0.0", ["tool"], 1, 8, True, True, "heron", "tool"),
        ],
    }

    for day, rows in expected.items():
        resp = get(http, base_url, "/exposures", "ops-1", params={"as_of": day})
        assert resp.status_code == 200
        got = resp.json()["exposures"]
        assert [r["deployment_id"] + "/" + r["advisory_id"] for r in got] == [
            r["deployment_id"] + "/" + r["advisory_id"] for r in rows]
        assert len(got) == len(rows)
        for row, want in zip(got, rows):
            view = exposure_view(row)
            for field, value in want.items():
                assert view[field] == value

    t1_day1 = get(http, base_url, "/exposures", "team-1", params={"as_of": 1})
    assert t1_day1.status_code == 200
    assert [r["deployment_id"] for r in t1_day1.json()["exposures"]] == ["d1", "d1", "d3"]
    t2_day5 = get(http, base_url, "/exposures", "team-2", params={"as_of": 5})
    assert t2_day5.status_code == 200
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in t2_day5.json()["exposures"]] == ["d2/A1", "d2/A5"]
    t2_day6 = get(http, base_url, "/exposures", "team-2", params={"as_of": 6})
    assert t2_day6.status_code == 200
    assert t2_day6.json()["exposures"] == []

    wren_day1 = get(http, base_url, "/exposures", "ops-1",
                    params={"as_of": 1, "ecosystem": "wren"})
    assert wren_day1.status_code == 200
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in wren_day1.json()["exposures"]] == ["d1/A1", "d1/A5", "d2/A1", "d2/A5"]
    heron_day1 = get(http, base_url, "/exposures", "ops-1",
                     params={"as_of": 1, "ecosystem": "heron"})
    assert heron_day1.status_code == 200
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in heron_day1.json()["exposures"]] == ["d3/A2"]
    plain_day1 = get(http, base_url, "/exposures", "ops-1",
                     params={"as_of": 1, "ecosystem": "plain"})
    assert plain_day1.status_code == 200
    assert plain_day1.json()["exposures"] == []
    wren_day6 = get(http, base_url, "/exposures", "ops-1",
                    params={"as_of": 6, "ecosystem": "wren"})
    assert wren_day6.status_code == 200
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in wren_day6.json()["exposures"]] == ["d1/A5"]

    d1_day1 = get(http, base_url, "/exposures", "team-1",
                  params={"as_of": 1, "deployment_id": "d1"})
    assert d1_day1.status_code == 200
    assert [r["advisory_id"] for r in d1_day1.json()["exposures"]] == ["A1", "A5"]
    assert get(http, base_url, "/exposures", "team-1",
               params={"as_of": 1, "deployment_id": "d2"}).status_code == 404
    assert err_code(get(http, base_url, "/exposures", "team-1",
                        params={"as_of": 1, "deployment_id": "ghost"})) == "not_found"
    ops_d2_day1 = get(http, base_url, "/exposures", "ops-1",
                      params={"as_of": 1, "deployment_id": "d2"})
    assert ops_d2_day1.status_code == 200
    assert [r["advisory_id"] for r in ops_d2_day1.json()["exposures"]] == ["A1", "A5"]

    page1 = get(http, base_url, "/exposures", "ops-1", params={"as_of": 1, "limit": 2})
    assert page1.status_code == 200
    assert page1.json()["has_more"] is True
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in page1.json()["exposures"]] == ["d1/A1", "d1/A5"]
    page2 = get(http, base_url, "/exposures", "ops-1",
                params={"as_of": 1, "limit": 2, "after": "d1/A5"})
    assert page2.status_code == 200
    assert page2.json()["has_more"] is True
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in page2.json()["exposures"]] == ["d2/A1", "d2/A5"]
    page3 = get(http, base_url, "/exposures", "ops-1",
                params={"as_of": 1, "limit": 2, "after": "d2/A5"})
    assert page3.status_code == 200
    assert page3.json()["has_more"] is False
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in page3.json()["exposures"]] == ["d3/A2"]
    page4 = get(http, base_url, "/exposures", "ops-1",
                params={"as_of": 1, "limit": 1, "after": "d3/A2"})
    assert page4.status_code == 200
    assert page4.json()["has_more"] is False
    assert page4.json()["exposures"] == []

    combined = get(http, base_url, "/exposures", "ops-1",
                   params={"as_of": 1, "ecosystem": "wren", "limit": 2,
                           "after": "d1/A5"})
    assert combined.status_code == 200
    assert combined.json()["has_more"] is False
    assert [r["deployment_id"] + "/" + r["advisory_id"]
            for r in combined.json()["exposures"]] == ["d2/A1", "d2/A5"]
    team_combined = get(http, base_url, "/exposures", "team-1",
                        params={"as_of": 1, "ecosystem": "wren",
                                "deployment_id": "d1", "limit": 1})
    assert team_combined.status_code == 200
    assert team_combined.json()["has_more"] is True
    assert [r["advisory_id"] for r in team_combined.json()["exposures"]] == ["A1"]
    team_combined2 = get(http, base_url, "/exposures", "team-1",
                         params={"as_of": 1, "ecosystem": "wren",
                                 "deployment_id": "d1", "limit": 1,
                                 "after": "d1/A1"})
    assert team_combined2.status_code == 200
    assert team_combined2.json()["has_more"] is False
    assert [r["advisory_id"] for r in team_combined2.json()["exposures"]] == ["A5"]

    for bad in [-1, 10, 99, "x", "1.5", "", "2abc"]:
        resp = get(http, base_url, "/exposures", "ops-1", params={"as_of": bad})
        assert resp.status_code == 422
        assert err_code(resp) == "validation_failed"
    for params in [
        {"as_of": 99, "limit": 0},
        {"as_of": 99, "limit": 501},
        {"as_of": 99, "limit": "x"},
        {"as_of": 99, "after": "bad"},
        {"as_of": 99, "after": "d1/A1/extra"},
        {"as_of": 1, "ecosystem": "bogus"},
        {"as_of": 99, "ecosystem": "bogus"},
        {"as_of": 1, "limit": 0},
        {"as_of": 1, "limit": 501},
        {"as_of": 1, "after": "d1"},
    ]:
        resp = get(http, base_url, "/exposures", "ops-1", params=params)
        assert resp.status_code == 422
        assert err_code(resp) == "validation_failed"


@pytest.mark.req("REQ-39")
def test_req39_summary_as_of_successive_days_weights_auth_and_invalid(http, base_url):
    deployments = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
    ]
    assert reset(http, base_url, base_reset(deployments)).status_code == 204

    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "liba", v, 0, "plain").status_code == 201
        assert release(http, base_url, "libb", v, 0, "plain").status_code == 201
    assert advisory(http, base_url, "S1", "liba",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "plain", 80, 0).status_code == 201
    assert advisory(http, base_url, "S2", "libb",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], "plain", 95, 0).status_code == 201

    assert scan(http, base_url, "d1", 1, [
        ("plain", "liba", "1.0.0"), ("plain", "libb", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "liba", "1.0.0")]).status_code == 200
    assert exploit(http, base_url, "S2", 2).status_code == 200
    assert scan(http, base_url, "d2", 2, [
        ("plain", "liba", "1.0.0"), ("plain", "libb", "1.0.0")]).status_code == 200
    assert exploit(http, base_url, "S1", 3).status_code == 200
    assert change(http, base_url, "d1", {"day": 3, "criticality": 4}).status_code == 200
    assert scan(http, base_url, "d1", 4, [
        ("plain", "liba", "1.0.0"), ("plain", "libb", "2.0.0")]).status_code == 200
    assert change(http, base_url, "d2", {"day": 6, "criticality": 5}).status_code == 200
    assert scan(http, base_url, "d2", 9, [
        ("plain", "liba", "2.0.0"), ("plain", "libb", "1.0.0")]).status_code == 200
    assert change(http, base_url, "d1", {"day": 10, "criticality": 5}).status_code == 200

    expected = {
        0: {"day": 0, "open_exposures": 0, "overdue": 0, "exploited_open": 0, "risk": 0},
        1: {"day": 1, "open_exposures": 3, "overdue": 0, "exploited_open": 0, "risk": 685},
        2: {"day": 2, "open_exposures": 4, "overdue": 0, "exploited_open": 2,
            "risk": 5150},
        3: {"day": 3, "open_exposures": 4, "overdue": 0, "exploited_open": 4,
            "risk": 10500},
        4: {"day": 4, "open_exposures": 3, "overdue": 0, "exploited_open": 3,
            "risk": 6700},
        5: {"day": 5, "open_exposures": 3, "overdue": 0, "exploited_open": 3,
            "risk": 6700},
        6: {"day": 6, "open_exposures": 3, "overdue": 0, "exploited_open": 3,
            "risk": 11950},
        7: {"day": 7, "open_exposures": 3, "overdue": 0, "exploited_open": 3,
            "risk": 11950},
        8: {"day": 8, "open_exposures": 3, "overdue": 0, "exploited_open": 3,
            "risk": 11950},
        9: {"day": 9, "open_exposures": 2, "overdue": 0, "exploited_open": 2,
            "risk": 7950},
        10: {"day": 10, "open_exposures": 2, "overdue": 1, "exploited_open": 2,
             "risk": 27750},
    }

    for day, want in expected.items():
        resp = get(http, base_url, "/summary", "ops-1", params={"as_of": day})
        assert resp.status_code == 200
        got = resp.json()
        for field, value in want.items():
            assert got[field] == value

    current = get(http, base_url, "/summary", "ops-1")
    assert current.status_code == 200
    for field, value in expected[10].items():
        assert current.json()[field] == value

    for token in ["team-1", "team-2", "feed-1", "scan-1"]:
        resp = get(http, base_url, "/summary", token, params={"as_of": 5})
        assert resp.status_code == 403
        assert err_code(resp) == "forbidden"
        current_resp = get(http, base_url, "/summary", token)
        assert current_resp.status_code == 403
        assert err_code(current_resp) == "forbidden"

    for bad in [-1, 11, 99, "x", "2.5", "", "1x"]:
        resp = get(http, base_url, "/summary", "ops-1", params={"as_of": bad})
        assert resp.status_code == 422
        assert err_code(resp) == "validation_failed"
