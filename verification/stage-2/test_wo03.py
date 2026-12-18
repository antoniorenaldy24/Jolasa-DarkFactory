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
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1",
        "scanner_token": "scan-1",
        "ops_token": "ops-1",
    }


def setup(http, base_url, deployments=None):
    resp = reset(http, base_url, base_reset(deployments))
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


def plan(http, base_url, day, slots, token="ops-1"):
    r = post(http, base_url, "/plans", token, {"day": day, "slots": slots})
    assert r.status_code == 201
    return r.json()["plan"]


def yank(http, base_url, body, key=None):
    return post(http, base_url, "/yanks", "feed-1", body, key=key)


def freeze(http, base_url, token, body, key=None):
    return post(http, base_url, "/freezes", token, body, key=key)


def exposures(http, base_url, token="ops-1", params=None):
    r = get(http, base_url, "/exposures", token, params=params)
    assert r.status_code == 200
    return r.json()["exposures"]


def upgrade_set(plan_body):
    return {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in plan_body["upgrades"]}


def slot_groups(plan_body):
    groups = set()
    for u in plan_body["upgrades"]:
        if u["ecosystem"] == "plain":
            groups.add(("plain", u["deployment_id"], u["package"], u["version"]))
        else:
            groups.add((u["ecosystem"], u["package"], u["version"]))
    return groups


def deps(ids, windows=None):
    return [{"deployment_id": did, "team_id": "t1", "criticality": 3,
             "windows": windows or [0, 1, 2, 3, 4, 5, 6]} for did in ids]


@pytest.mark.req("REQ-04")
def test_req04_shared_slots_distinct_groups_ecosystems_and_plain(http, base_url):
    setup(http, base_url, deps(["d1", "d2", "d3", "d4", "d5"]))
    for pkg, vers in [
        ("liba", ["1.0", "2.0"]),
        ("libb", ["1.0", "2.1"]),
        ("libc", ["1.0", "2.0"]),
    ]:
        for v in vers:
            assert release(http, base_url, pkg, v, 0, "heron").status_code == 201
    assert release(http, base_url, "libc", "1.0", 0, "crane").status_code == 201
    assert release(http, base_url, "libc", "2.0", 0, "crane").status_code == 201
    assert advisory(http, base_url, "A1", "liba",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "A2", "libb",
                    [{"introduced": "1.0", "fixed": "2.1"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "A3", "libc",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "crane").status_code == 201
    assert scan(http, base_url, "d1", 1, [("liba", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("liba", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d3", 1, [("liba", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d4", 1, [("libb", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d5", 1, [("libc", "1.0", "crane")]).status_code == 200

    want = {
        ("d1", "heron", "liba", "2.0"),
        ("d2", "heron", "liba", "2.0"),
        ("d3", "heron", "liba", "2.0"),
        ("d4", "heron", "libb", "2.1"),
        ("d5", "crane", "libc", "2.0"),
    }
    p4 = plan(http, base_url, 7, 4)
    assert upgrade_set(p4) == want
    assert len(slot_groups(p4)) == 3
    assert len(slot_groups(p4)) <= 4
    assert len(p4["upgrades"]) == 5

    p2 = plan(http, base_url, 14, 2)
    assert len(slot_groups(p2)) == 2
    assert slot_groups(p2) <= {
        ("heron", "liba", "2.0"), ("heron", "libb", "2.1"), ("crane", "libc", "2.0")}
    assert upgrade_set(p2) <= want
    assert len(p2["upgrades"]) >= 2

    p1 = plan(http, base_url, 21, 1)
    assert len(slot_groups(p1)) == 1
    assert upgrade_set(p1) <= want
    assert len(p1["upgrades"]) >= 1

    p0 = plan(http, base_url, 28, 0)
    assert p0["upgrades"] == []


@pytest.mark.req("REQ-04")
def test_req04_plain_per_upgrade_slots_and_same_name_ecosystem_independence(http, base_url):
    setup(http, base_url, deps(["d1", "d2", "d3"]))
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "AP", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    for did in ("d1", "d2", "d3"):
        assert scan(http, base_url, did, 1, [("libz", "1.0.0")]).status_code == 200

    p1 = plan(http, base_url, 7, 1)
    assert len(p1["upgrades"]) == 1
    assert p1["upgrades"][0]["package"] == "libz"
    assert p1["upgrades"][0]["ecosystem"] == "plain"
    assert p1["upgrades"][0]["version"] == "2.0.0"
    assert p1["upgrades"][0]["deployment_id"] in {"d1", "d2", "d3"}

    p2 = plan(http, base_url, 14, 2)
    assert len(p2["upgrades"]) == 2
    assert len({u["deployment_id"] for u in p2["upgrades"]}) == 2
    assert all(u["version"] == "2.0.0" for u in p2["upgrades"])
    assert len(slot_groups(p2)) == 2

    p5 = plan(http, base_url, 21, 5)
    assert {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
            for u in p5["upgrades"]} == {
        ("d1", "plain", "libz", "2.0.0"),
        ("d2", "plain", "libz", "2.0.0"),
        ("d3", "plain", "libz", "2.0.0"),
    }
    assert len(slot_groups(p5)) == 3
    assert len(slot_groups(p5)) <= 5

    setup(http, base_url, deps(["d1", "d2"]))
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "1.0", 0, "crane").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "crane").status_code == 201
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "AH", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "AC", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "crane").status_code == 201
    assert advisory(http, base_url, "AP", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [
        ("libz", "1.0", "heron"), ("libz", "1.0", "crane"), ("libz", "1.0.0")]).status_code == 200
    p = plan(http, base_url, 7, 10)
    assert upgrade_set(p) == {
        ("d1", "heron", "libz", "2.0"),
        ("d1", "crane", "libz", "2.0"),
        ("d1", "plain", "libz", "2.0.0"),
    }
    assert len(slot_groups(p)) == 3
    assert len(slot_groups(p)) <= 10

    p2b = plan(http, base_url, 14, 2)
    assert len(slot_groups(p2b)) == 2
    assert upgrade_set(p2b) <= {
        ("d1", "heron", "libz", "2.0"),
        ("d1", "crane", "libz", "2.0"),
        ("d1", "plain", "libz", "2.0.0"),
    }

    setup(http, base_url, deps(["d1", "d2", "d3"]))
    assert release(http, base_url, "libd", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libd", "2.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libd", "2.1", 0, "heron").status_code == 201
    assert advisory(http, base_url, "D1", "libd",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "D2", "libd",
                    [{"introduced": "2.0", "fixed": "2.1"}], 50, 0, "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libd", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libd", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d3", 1, [("libd", "2.0", "heron")]).status_code == 200
    p = plan(http, base_url, 7, 1)
    assert len(slot_groups(p)) == 1
    assert upgrade_set(p) <= {
        ("d1", "heron", "libd", "2.0"),
        ("d2", "heron", "libd", "2.0"),
        ("d1", "heron", "libd", "2.1"),
        ("d2", "heron", "libd", "2.1"),
        ("d3", "heron", "libd", "2.1"),
    }
    assert len(p["upgrades"]) <= 2
    p = plan(http, base_url, 14, 2)
    assert {u["deployment_id"] for u in p["upgrades"]} == {"d1", "d2", "d3"}
    assert len(slot_groups(p)) <= 2
    assert upgrade_set(p) <= {
        ("d1", "heron", "libd", "2.0"),
        ("d2", "heron", "libd", "2.0"),
        ("d3", "heron", "libd", "2.1"),
    } or upgrade_set(p) == {
        ("d1", "heron", "libd", "2.1"),
        ("d2", "heron", "libd", "2.1"),
        ("d3", "heron", "libd", "2.1"),
    }


@pytest.mark.req("REQ-04")
def test_req04_equivalent_spellings_share_slot_and_keep_release_text(http, base_url):
    setup(http, base_url, deps(["d1", "d2"]))
    assert release(http, base_url, "libz", "1.0.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "heron").status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0.0", "heron")]).status_code == 200
    rows = exposures(http, base_url)
    assert {e["deployment_id"] for e in rows} == {"d1", "d2"}
    assert {e["version"] for e in rows} == {"1.0", "1.0.0"}

    p = plan(http, base_url, 7, 1)
    assert upgrade_set(p) == {
        ("d1", "heron", "libz", "2.0.0"),
        ("d2", "heron", "libz", "2.0.0"),
    }
    assert len(slot_groups(p)) == 1
    assert len(slot_groups(p)) <= 1


@pytest.mark.req("REQ-05")
def test_req05_fullness_counts_shared_slots_not_upgrade_count(http, base_url):
    setup(http, base_url, deps(["d1", "d2", "d3", "d4", "d5", "d6"]))
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    for i in range(1, 7):
        assert scan(http, base_url, f"d{i}", 1, [("libz", "1.0", "heron")]).status_code == 200

    p2 = plan(http, base_url, 7, 2)
    assert len(p2["upgrades"]) == 6
    assert len(slot_groups(p2)) == 1
    assert len(slot_groups(p2)) < 2
    assert upgrade_set(p2) == {
        (f"d{i}", "heron", "libz", "2.0") for i in range(1, 7)}

    p1 = plan(http, base_url, 14, 1)
    assert len(slot_groups(p1)) == 1
    assert 1 <= len(p1["upgrades"]) <= 6
    assert all(u["version"] == "2.0" and u["package"] == "libz" for u in p1["upgrades"])


@pytest.mark.req("REQ-05")
def test_req05_fullness_mixed_groups_plain_and_nothing_left_to_close(http, base_url):
    setup(http, base_url, deps(["d1", "d2", "d3", "d4", "d5"]))
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert release(http, base_url, "other", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "other", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "AH", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "AP", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert advisory(http, base_url, "AO", "other",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d3", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d4", 1, [("libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d5", 1, [("other", "1.0.0")]).status_code == 200

    want = {
        ("d1", "heron", "libz", "2.0"),
        ("d2", "heron", "libz", "2.0"),
        ("d3", "heron", "libz", "2.0"),
        ("d4", "plain", "libz", "2.0.0"),
        ("d5", "plain", "other", "2.0.0"),
    }
    p4 = plan(http, base_url, 7, 4)
    assert upgrade_set(p4) == want
    assert len(slot_groups(p4)) == 3
    assert len(slot_groups(p4)) < 4

    p2 = plan(http, base_url, 14, 2)
    assert len(slot_groups(p2)) == 2
    assert upgrade_set(p2) <= want

    p1 = plan(http, base_url, 21, 1)
    assert len(slot_groups(p1)) == 1
    assert upgrade_set(p1) <= want

    p0 = plan(http, base_url, 28, 0)
    assert p0["upgrades"] == []

    setup(http, base_url, deps(["d1", "d2", "d3"]))
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert release(http, base_url, "done", "1.0", 0, "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("done", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d3", 1, [("libz", "1.0", "heron"), ("done", "1.0", "heron")]).status_code == 200
    p = plan(http, base_url, 7, 10)
    assert upgrade_set(p) == {
        ("d1", "heron", "libz", "2.0"),
        ("d3", "heron", "libz", "2.0"),
    }
    assert len(slot_groups(p)) == 1
    assert len(slot_groups(p)) < 10


@pytest.mark.req("REQ-55")
def test_req55_yanked_release_excluded_from_plans_but_scan_allowed(http, base_url):
    setup(http, base_url, deps(["d1", "d2"]))
    for v in ("1.0", "2.0", "3.0"):
        assert release(http, base_url, "libz", v, 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert advisory(http, base_url, "AH", "libz",
                    [{"introduced": "1.0", "fixed": "3.0"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "AW", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0, "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0.0", "wren")]).status_code == 200

    r_yank = yank(http, base_url, {"ecosystem": "heron", "package": "libz",
                                   "version": "2.0.0", "day": 2})
    assert r_yank.status_code == 200
    assert {k: r_yank.json()["yank"][k] for k in ("ecosystem", "package", "version", "day")} == {
        "ecosystem": "heron", "package": "libz", "version": "2.0", "day": 2}

    p7 = plan(http, base_url, 7, 2)
    ups = {(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
           for u in p7["upgrades"]}
    assert ("d1", "heron", "libz", "3.0") in ups
    assert not any(u["deployment_id"] == "d1" and u["ecosystem"] == "heron"
                   and u["version"] == "2.0" for u in p7["upgrades"])
    assert ("d2", "wren", "libz", "2.0.0") in ups
    assert len(slot_groups(p7)) == 2

    r_scan = scan(http, base_url, "d1", 8, [("libz", "2.0", "heron")])
    assert r_scan.status_code == 200
    assert r_scan.json()["deployment"]["packages"][0]["version"] == "2.0"
    rows = [e for e in exposures(http, base_url) if e["deployment_id"] == "d1"]
    assert len(rows) == 1
    assert rows[0]["version"] == "2.0"

    r_scan2 = scan(http, base_url, "d1", 9, [("libz", "2.0.0", "heron")])
    assert r_scan2.status_code == 200
    assert r_scan2.json()["deployment"]["packages"][0]["version"] == "2.0.0"

    p14 = plan(http, base_url, 14, 2)
    assert ("d1", "heron", "libz", "3.0") in upgrade_set(p14)
    assert not any(u["deployment_id"] == "d1" and u["ecosystem"] == "heron"
                   and u["version"] == "2.0" for u in p14["upgrades"])
    assert ("d2", "wren", "libz", "2.0.0") in upgrade_set(p14)


@pytest.mark.req("REQ-55")
def test_req55_yank_timing_and_other_ecosystem_unaffected(http, base_url):
    setup(http, base_url, deps(["d1"]))
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "A2", "libz",
                    [{"introduced": "1.0", "fixed": "3.0"}], 50, 0, "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200

    p7 = plan(http, base_url, 7, 1)
    assert upgrade_set(p7) == {("d1", "heron", "libz", "2.0")}

    assert yank(http, base_url, {"ecosystem": "heron", "package": "libz",
                                 "version": "2.0", "day": 20}).status_code == 200
    assert release(http, base_url, "libz", "3.0", 20, "heron").status_code == 201
    p21 = plan(http, base_url, 21, 1)
    assert upgrade_set(p21) == {("d1", "heron", "libz", "3.0")}
    assert not any(u["version"] == "2.0" for u in p21["upgrades"])

    setup(http, base_url, deps(["d1"]))
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "1.0.0", 0, "wren").status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0, "wren").status_code == 201
    assert advisory(http, base_url, "AH", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert advisory(http, base_url, "AW", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0, "wren").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert yank(http, base_url, {"ecosystem": "heron", "package": "libz",
                                 "version": "2.0", "day": 2}).status_code == 200
    p = plan(http, base_url, 7, 2)
    assert not any(u["ecosystem"] == "heron" and u["version"] == "2.0"
                   for u in p["upgrades"])
    assert scan(http, base_url, "d1", 8, [
        ("libz", "1.0", "heron"), ("libz", "1.0.0", "wren")]).status_code == 200
    p14 = plan(http, base_url, 14, 2)
    assert upgrade_set(p14) == {("d1", "wren", "libz", "2.0.0")}


@pytest.mark.req("REQ-57")
def test_req57_freeze_inclusive_overlapping_and_windows(http, base_url):
    setup(http, base_url, [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [0]},
    ])
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0", "heron")]).status_code == 200

    for tok, body in [
        ("ops-1", {"deployment_id": "d1", "from": 12, "until": 15, "day": 1}),
        ("ops-1", {"deployment_id": "d1", "from": 14, "until": 18, "day": 1}),
        ("team-1", {"deployment_id": "d1", "from": 20, "until": 20, "day": 1}),
        ("ops-1", {"deployment_id": "d2", "from": 14, "until": 18, "day": 1}),
    ]:
        r = freeze(http, base_url, tok, body)
        assert r.status_code == 201
        assert {k: r.json()["freeze"][k] for k in ("deployment_id", "from", "until", "day")} == {
            "deployment_id": body["deployment_id"], "from": body["from"],
            "until": body["until"], "day": 1}

    expect_d1 = {7: True, 11: True, 12: False, 13: False, 14: False, 15: False,
                 16: False, 18: False, 19: True, 20: False, 21: True}
    expect_d2 = {7: True, 11: False, 12: False, 13: False, 14: False, 15: False,
                 16: False, 18: False, 19: False, 20: False, 21: True}
    for day in sorted(expect_d1):
        p = plan(http, base_url, day, 2)
        ids = {u["deployment_id"] for u in p["upgrades"]}
        assert ("d1" in ids) is expect_d1[day], day
        assert ("d2" in ids) is expect_d2[day], day
        if expect_d1[day]:
            assert any(u["deployment_id"] == "d1" and u["version"] == "2.0"
                       for u in p["upgrades"])
        if expect_d2[day]:
            assert any(u["deployment_id"] == "d2" and u["version"] == "2.0"
                       for u in p["upgrades"])

    r = freeze(http, base_url, "team-1",
               {"deployment_id": "d1", "from": 25, "until": 26, "day": 25})
    assert r.status_code == 201
    p25 = plan(http, base_url, 25, 2)
    assert "d1" not in {u["deployment_id"] for u in p25["upgrades"]}
    p27 = plan(http, base_url, 27, 2)
    assert "d1" in {u["deployment_id"] for u in p27["upgrades"]}


@pytest.mark.req("REQ-57")
def test_req57_single_day_freezes_and_freeze_created_after_earlier_plan(http, base_url):
    setup(http, base_url, deps(["d1", "d2"]))
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0", "heron")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("libz", "1.0", "heron")]).status_code == 200

    p9 = plan(http, base_url, 9, 2)
    assert {u["deployment_id"] for u in p9["upgrades"]} == {"d1", "d2"}

    assert freeze(http, base_url, "ops-1",
                  {"deployment_id": "d1", "from": 10, "until": 10, "day": 10}).status_code == 201
    p10 = plan(http, base_url, 10, 2)
    assert {u["deployment_id"] for u in p10["upgrades"]} == {"d2"}

    assert freeze(http, base_url, "team-2",
                  {"deployment_id": "d2", "from": 11, "until": 11, "day": 11}).status_code == 201
    p11 = plan(http, base_url, 11, 2)
    assert {u["deployment_id"] for u in p11["upgrades"]} == {"d1"}

    p12 = plan(http, base_url, 12, 2)
    assert {u["deployment_id"] for u in p12["upgrades"]} == {"d1", "d2"}
