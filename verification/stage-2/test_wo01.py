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
    if key is not False:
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


def yank(http, base_url, body, key=None):
    return post(http, base_url, "/yanks", "feed-1", body, key=key)


def freeze(http, base_url, token, body, key=None):
    return post(http, base_url, "/freezes", token, body, key=key)


def exposures(http, base_url, token="ops-1", params=None):
    r = get(http, base_url, "/exposures", token, params=params)
    assert r.status_code == 200
    return r.json()["exposures"]


@pytest.mark.req("REQ-46")
def test_req46_ecosystem_identity_defaults_and_validation(http, base_url):
    setup(http, base_url)
    r = release(http, base_url, "libz", "1.2.0", 0, "wren")
    assert r.status_code == 201
    rel = r.json()["release"]
    assert {k: rel[k] for k in ("ecosystem", "package", "version", "day")} == {
        "ecosystem": "wren", "package": "libz", "version": "1.2.0", "day": 0}
    assert release(http, base_url, "libz", "1.2.0", 0, "crane").status_code == 201
    r_plain = release(http, base_url, "libz", "1.2.0", 0)
    assert r_plain.status_code == 201
    assert {k: r_plain.json()["release"][k] for k in ("ecosystem", "package", "version", "day")} == {
        "ecosystem": "plain", "package": "libz", "version": "1.2.0", "day": 0}
    dup = release(http, base_url, "libz", "1.2.0", 0)
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"
    dup_wren = release(http, base_url, "libz", "1.2.0", 0, "wren")
    assert dup_wren.status_code == 409
    assert err_code(dup_wren) == "already_released"

    rng = [{"introduced": "1.0.0", "fixed": "2.0.0"}]
    r_a1 = advisory(http, base_url, "A1", "libz", rng, 50, 0, "wren")
    assert r_a1.status_code == 201
    assert {k: r_a1.json()["advisory"][k] for k in ("advisory_id", "ecosystem", "package")} == {
        "advisory_id": "A1", "ecosystem": "wren", "package": "libz"}
    assert advisory(http, base_url, "A2", "libz", rng, 50, 0, "crane").status_code == 201
    assert advisory(http, base_url, "A3", "libz", rng, 50, 0).status_code == 201

    for bad in ["npm", "", "Plain", "WREN", None, 5, True]:
        rb = {"package": "badrel", "version": "1.0.0", "day": 0, "ecosystem": bad}
        rr = post(http, base_url, "/releases", "feed-1", rb)
        assert rr.status_code == 422, repr(bad)
        assert err_code(rr) == "validation_failed"
        ab = {"advisory_id": "BADX", "package": "libz", "ranges": rng,
              "severity": 50, "likelihood": 10, "day": 0, "ecosystem": bad}
        ra = post(http, base_url, "/advisories", "feed-1", ab)
        assert ra.status_code == 422, repr(bad)
        assert err_code(ra) == "validation_failed"

    for bad in ["npm", "", "Plain", None, 7]:
        entry = {"package": "libz", "version": "1.2.0", "ecosystem": bad}
        rs = post(http, base_url, "/deployments/d1/scans", "scan-1",
                  {"day": 1, "packages": [entry]})
        assert rs.status_code == 422, repr(bad)
        assert err_code(rs) == "validation_failed"

    r_scan = scan(http, base_url, "d1", 2,
                  [("libz", "1.2.0", "wren"), ("libz", "1.2.0", "crane"), ("libz", "1.2.0")])
    assert r_scan.status_code == 200
    pkgs = r_scan.json()["deployment"]["packages"]
    assert len(pkgs) == 3
    assert [p["ecosystem"] for p in pkgs] == ["crane", "plain", "wren"]
    rows = [e for e in exposures(http, base_url) if e["deployment_id"] == "d1"]
    assert len(rows) == 3
    by_adv = {e["advisory_id"]: e for e in rows}
    assert by_adv["A1"]["ecosystem"] == "wren"
    assert by_adv["A2"]["ecosystem"] == "crane"
    assert by_adv["A3"]["ecosystem"] == "plain"
    assert all(e["package"] == "libz" for e in rows)

    dup_scan = scan(http, base_url, "d1", 3,
                    [("libz", "1.2.0", "wren"), ("libz", "1.2.0", "wren")])
    assert dup_scan.status_code == 422
    assert err_code(dup_scan) == "validation_failed"


@pytest.mark.req("REQ-47")
def test_req47_every_package_record_carries_ecosystem(http, base_url):
    setup(http, base_url)
    r_rel = release(http, base_url, "libz", "1.9", 0, "heron")
    assert r_rel.status_code == 201
    assert {k: r_rel.json()["release"][k] for k in ("ecosystem", "package", "version", "day")} == {
        "ecosystem": "heron", "package": "libz", "version": "1.9", "day": 0}
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert release(http, base_url, "plainpkg", "1.0.0", 0).status_code == 201

    r_adv = advisory(http, base_url, "A1", "libz",
                     [{"introduced": "1.9", "fixed": "2.0"}], 50, 0, "heron")
    assert r_adv.status_code == 201
    adv = r_adv.json()["advisory"]
    assert {k: adv[k] for k in ("advisory_id", "ecosystem", "package", "ranges",
                                "severity", "likelihood", "published_day", "exploited_day")} == {
        "advisory_id": "A1", "ecosystem": "heron", "package": "libz",
        "ranges": [{"introduced": "1.9", "fixed": "2.0"}],
        "severity": 50, "likelihood": 10, "published_day": 0, "exploited_day": None}

    r_scan = scan(http, base_url, "d1", 1, [("libz", "1.9", "heron"),
                                            ("plainpkg", "1.0.0")])
    assert r_scan.status_code == 200
    dep = r_scan.json()["deployment"]
    assert {k: dep[k] for k in ("deployment_id", "team_id", "criticality",
                                "windows", "last_scan_day")} == {
        "deployment_id": "d1", "team_id": "t1", "criticality": 3,
        "windows": [0, 1, 2, 3, 4, 5, 6], "last_scan_day": 1}
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in dep["packages"]] == [
        {"ecosystem": "heron", "package": "libz", "version": "1.9"},
        {"ecosystem": "plain", "package": "plainpkg", "version": "1.0.0"}]

    r_get = get(http, base_url, "/deployments/d1", "team-1")
    assert r_get.status_code == 200
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in r_get.json()["deployment"]["packages"]] == [
        {"ecosystem": "heron", "package": "libz", "version": "1.9"},
        {"ecosystem": "plain", "package": "plainpkg", "version": "1.0.0"}]

    rows = [e for e in exposures(http, base_url) if e["deployment_id"] == "d1"
            and e["advisory_id"] == "A1"]
    assert len(rows) == 1
    assert {k: rows[0][k] for k in ("deployment_id", "advisory_id", "ecosystem",
                                    "package", "version", "opened_day", "fix_by",
                                    "exploited", "overdue")} == {
        "deployment_id": "d1", "advisory_id": "A1", "ecosystem": "heron",
        "package": "libz", "version": "1.9", "opened_day": 1, "fix_by": 91,
        "exploited": False, "overdue": False}

    r_plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 1})
    assert r_plan.status_code == 201
    ups = [u for u in r_plan.json()["plan"]["upgrades"] if u["deployment_id"] == "d1"]
    assert len(ups) == 1
    assert {k: ups[0][k] for k in ("deployment_id", "ecosystem", "package", "version")} == {
        "deployment_id": "d1", "ecosystem": "heron", "package": "libz", "version": "2.0"}


@pytest.mark.req("REQ-02")
def test_req02_latest_scan_only_with_ecosystem_entries(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.1.0", 0).status_code == 201
    assert release(http, base_url, "other", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "wrenpkg", "1.0.0", 0, "wren").status_code == 201
    assert advisory(http, base_url, "ADV", "libz",
                    [{"introduced": "1.0.0", "fixed": "1.1.0"}], 50, 0).status_code == 201

    r = scan(http, base_url, "d1", 1, [("libz", "1.0.0")])
    assert r.status_code == 200
    sp = r.json()["deployment"]["packages"]
    assert len(sp) == 1
    assert {k: sp[0][k] for k in ("ecosystem", "package", "version")} == {
        "ecosystem": "plain", "package": "libz", "version": "1.0.0"}
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    assert dep.status_code == 200
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in dep.json()["deployment"]["packages"]] == [
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    rows = [e for e in exposures(http, base_url)
            if e["deployment_id"] == "d1" and e["advisory_id"] == "ADV"]
    assert len(rows) == 1
    assert rows[0]["ecosystem"] == "plain"
    assert rows[0]["version"] == "1.0.0"

    plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5})
    assert plan.status_code == 201
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in dep.json()["deployment"]["packages"]] == [
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]

    r = scan(http, base_url, "d1", 3, [("libz", "1.1.0"), ("other", "1.0.0"),
                                       ("wrenpkg", "1.0.0", "wren")])
    assert r.status_code == 200
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    assert [{k: p[k] for k in ("ecosystem", "package", "version")}
            for p in dep.json()["deployment"]["packages"]] == [
        {"ecosystem": "plain", "package": "libz", "version": "1.1.0"},
        {"ecosystem": "plain", "package": "other", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "wrenpkg", "version": "1.0.0"}]
    assert not any(e["deployment_id"] == "d1" and e["advisory_id"] == "ADV"
                   for e in exposures(http, base_url))

    r = scan(http, base_url, "d1", 4, [])
    assert r.status_code == 200
    assert get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["packages"] == []
    assert not any(e["deployment_id"] == "d1" for e in exposures(http, base_url))

    r = scan(http, base_url, "d1", 5, [("libz", "1.0.0")])
    assert r.status_code == 200
    rp = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["packages"]
    assert len(rp) == 1
    assert {k: rp[0][k] for k in ("ecosystem", "package", "version")} == {
        "ecosystem": "plain", "package": "libz", "version": "1.0.0"}
    assert any(e["deployment_id"] == "d1" and e["advisory_id"] == "ADV"
               for e in exposures(http, base_url))


@pytest.mark.req("REQ-11")
def test_req11_version_syntax_all_positions_and_overlong(http, base_url):
    setup(http, base_url)
    rng = [{"introduced": "1.0.0", "fixed": "2.0.0"}]
    for bad in ["1.2", "1.2.3.4", "01.2.3", "1.2.03", "1.2.3-rc1", "1.2.3+b",
                "1234567890.0.0", "1.2.-1", "1.2.3 ", "", " 1.2.3", "1.2.3\n"]:
        r = release(http, base_url, "badpkg", bad, 0)
        assert r.status_code == 422, repr(bad)
        assert err_code(r) == "validation_failed"
    for bad in [None, True, False, 123, ["1.2.3"], {"v": "1.2.3"}]:
        r = release(http, base_url, "badpkg", bad, 0)
        assert r.status_code == 422, repr(bad)
        assert err_code(r) == "validation_failed"

    long_wren = "1.0.0+" + "a" * 59
    assert len(long_wren) == 65
    r_long = release(http, base_url, "libz", long_wren, 0, "wren")
    assert r_long.status_code == 422
    assert err_code(r_long) == "validation_failed"
    r_long_ok = release(http, base_url, "libz", "1.0.0+" + "a" * 58, 0, "wren")
    assert r_long_ok.status_code == 201

    dup_w = release(http, base_url, "libz", "1.0.0", 0, "wren")
    assert dup_w.status_code == 409
    assert err_code(dup_w) == "already_released"
    r_bad_range = advisory(http, base_url, "BR", "libz",
                           [{"introduced": "1.0", "fixed": "2.0.0"}], 50, 0, "wren")
    assert r_bad_range.status_code == 422
    assert err_code(r_bad_range) == "validation_failed"
    r_long_range = advisory(http, base_url, "LR", "libz",
                            [{"introduced": "1.0.0", "fixed": long_wren}], 50, 0, "wren")
    assert r_long_range.status_code == 422
    assert err_code(r_long_range) == "validation_failed"
    r_bad_scan = scan(http, base_url, "d1", 1, [("libz", long_wren, "wren")])
    assert r_bad_scan.status_code == 422
    assert err_code(r_bad_scan) == "validation_failed"
    r_bad_scan2 = scan(http, base_url, "d1", 1, [("libz", "1.2", "wren")])
    assert r_bad_scan2.status_code == 422
    assert err_code(r_bad_scan2) == "validation_failed"


@pytest.mark.req("REQ-11")
def test_req11_ecosystem_equivalence_preserves_text_through_records(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.4.0-rc.1", 0, "wren").status_code == 201
    r_rel = release(http, base_url, "libz", "1.4.0+exp.1", 0, "wren")
    assert r_rel.status_code == 201
    assert r_rel.json()["release"]["version"] == "1.4.0+exp.1"
    for alt in ["1.4.0+exp.2", "1.4.0"]:
        dup = release(http, base_url, "libz", alt, 0, "wren")
        assert dup.status_code == 409, alt
        assert err_code(dup) == "already_released"
    r_adv = advisory(http, base_url, "AW", "libz",
                     [{"introduced": "1.4.0-rc.1", "fixed": "1.4.0"}], 50, 0, "wren")
    assert r_adv.status_code == 201
    assert [(r["introduced"], r["fixed"]) for r in r_adv.json()["advisory"]["ranges"]] == [
        ("1.4.0-rc.1", "1.4.0")]
    assert scan(http, base_url, "d1", 1, [("libz", "1.4.0-rc.1+build.9", "wren")]).status_code == 200
    dep = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    assert dep["packages"][0]["version"] == "1.4.0-rc.1+build.9"
    row = [e for e in exposures(http, base_url) if e["advisory_id"] == "AW"][0]
    assert row["version"] == "1.4.0-rc.1+build.9"
    plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5})
    assert plan.status_code == 201
    ups = [u for u in plan.json()["plan"]["upgrades"] if u["package"] == "libz"]
    assert len(ups) == 1
    assert ups[0]["version"] == "1.4.0+exp.1"

    setup(http, base_url)
    assert release(http, base_url, "libz", "1.0", 0, "heron").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert advisory(http, base_url, "AH", "libz",
                    [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, "heron").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.0.0", "heron")]).status_code == 200
    row = [e for e in exposures(http, base_url) if e["advisory_id"] == "AH"][0]
    assert row["version"] == "1.0.0"
    plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5})
    assert plan.status_code == 201
    ups = [u for u in plan.json()["plan"]["upgrades"] if u["package"] == "libz"]
    assert len(ups) == 1
    assert ups[0]["version"] == "2.0"

    setup(http, base_url)
    assert release(http, base_url, "libz", "1.2", 0, "crane").status_code == 201
    for alt in ["1.2-0", "1.02"]:
        dup = release(http, base_url, "libz", alt, 0, "crane")
        assert dup.status_code == 409, alt
        assert err_code(dup) == "already_released"
    assert release(http, base_url, "libz", "1.3", 0, "crane").status_code == 201
    assert advisory(http, base_url, "AC", "libz",
                    [{"introduced": "1.2", "fixed": "1.3"}], 50, 0, "crane").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.2-0", "crane")]).status_code == 200
    row = [e for e in exposures(http, base_url) if e["advisory_id"] == "AC"][0]
    assert row["version"] == "1.2-0"
    plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5})
    assert plan.status_code == 201
    ups = [u for u in plan.json()["plan"]["upgrades"] if u["package"] == "libz"]
    assert len(ups) == 1
    assert ups[0]["version"] == "1.3"


@pytest.mark.req("REQ-11")
def test_req11_plain_ordering_and_range_bounds(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "1.9.0", 0).status_code == 201
    assert release(http, base_url, "libz", "1.10.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.9.0", "fixed": "1.10.0"}], 50, 0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.9.0")]).status_code == 200
    assert any(e["advisory_id"] == "A1" for e in exposures(http, base_url))
    assert scan(http, base_url, "d1", 2, [("libz", "1.10.0")]).status_code == 200
    assert not any(e["advisory_id"] == "A1" for e in exposures(http, base_url))
    assert scan(http, base_url, "d1", 3, [("libz", "1.9.0")]).status_code == 200
    plan = post(http, base_url, "/plans", "ops-1", {"day": 4, "slots": 5})
    assert plan.status_code == 201
    ups = [u for u in plan.json()["plan"]["upgrades"] if u["deployment_id"] == "d1"]
    assert len(ups) == 1
    assert ups[0]["version"] == "1.10.0"
    bad = advisory(http, base_url, "BADR", "libz",
                   [{"introduced": "1.10.0", "fixed": "1.9.0"}], 50, 0)
    assert bad.status_code == 422
    assert err_code(bad) == "validation_failed"


@pytest.mark.req("REQ-48")
def test_req48_wren_version_grammar(http, base_url):
    setup(http, base_url)
    valid = ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7",
             "0.0.0", "1.0.0-0", "1.0.0-alpha-1", "10.20.30-a.b-c.9+exp.7"]
    for i, v in enumerate(valid):
        r = release(http, base_url, f"ok{i}", v, 0, "wren")
        assert r.status_code == 201, v
        assert r.json()["release"]["version"] == v
    invalid = ["1.4", "1.4.0.1", "01.4.0", "1.04.0", "1.4.00", "1.4.0-", "1.4.0+",
               "1.4.0-rc..1", "1.4.0+exp..1", "1.4.0-rc_1", "1.4.0+exp_1",
               "1.4.0-01", "1.4.0-rc.01", "1.4.0-rc.2+exp.7+more", "v1.4.0",
               "1.4.0-rc 1", "1.4.0.", "1.4.0-rc.2+", "1.4.0-rc.", "1.4.0+."]
    for v in invalid:
        r = release(http, base_url, "badwren", v, 0, "wren")
        assert r.status_code == 422, v
        assert err_code(r) == "validation_failed"
    assert release(http, base_url, "libz", "1.4.0", 0, "wren").status_code == 201
    bad_range = advisory(http, base_url, "BW", "libz",
                         [{"introduced": "1.0", "fixed": "1.4.0"}], 50, 0, "wren")
    assert bad_range.status_code == 422
    assert err_code(bad_range) == "validation_failed"
    bad_scan = scan(http, base_url, "d1", 1, [("libz", "1.4", "wren")])
    assert bad_scan.status_code == 422
    assert err_code(bad_scan) == "validation_failed"


@pytest.mark.req("REQ-49")
def test_req49_wren_ordering_range_membership_and_equivalence(http, base_url):
    setup(http, base_url)
    chain = ["1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta",
             "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0-1",
             "1.0.0-1.alpha", "1.0.0-1.1", "1.0.0-2", "1.0.0-11",
             "1.0.0+b1", "1.9.0", "1.10.0"]
    for v in chain:
        r = release(http, base_url, "libz", v, 0, "wren")
        assert r.status_code == 201, v
    dup = release(http, base_url, "libz", "1.0.0+b2", 0, "wren")
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"
    for i in range(len(chain) - 1):
        r = advisory(http, base_url, f"R{i:02d}", "libz",
                     [{"introduced": chain[i], "fixed": chain[i + 1]}], 50, 0, "wren")
        assert r.status_code == 201, (chain[i], chain[i + 1])
    r_build = advisory(http, base_url, "RB", "libz",
                       [{"introduced": "1.0.0-alpha", "fixed": "1.0.0+b1"}], 50, 0, "wren")
    assert r_build.status_code == 201
    rev = advisory(http, base_url, "RREV", "libz",
                   [{"introduced": "1.0.0-alpha.1", "fixed": "1.0.0-alpha.beta"}], 50, 0, "wren")
    assert rev.status_code == 422
    assert err_code(rev) == "validation_failed"

    day = 1
    for i in range(len(chain) - 1):
        lo, hi = chain[i], chain[i + 1]
        assert scan(http, base_url, "d1", day, [("libz", lo, "wren")]).status_code == 200
        day += 1
        ids = {e["advisory_id"] for e in exposures(http, base_url)
               if e["deployment_id"] == "d1"}
        assert f"R{i:02d}" in ids, (lo, hi)
        assert scan(http, base_url, "d1", day, [("libz", hi, "wren")]).status_code == 200
        day += 1
        ids = {e["advisory_id"] for e in exposures(http, base_url)
               if e["deployment_id"] == "d1"}
        assert f"R{i:02d}" not in ids, (lo, hi)

    assert scan(http, base_url, "d1", day, [("libz", "1.0.0-11", "wren")]).status_code == 200
    assert any(e["advisory_id"] == "RB" for e in exposures(http, base_url))
    assert scan(http, base_url, "d1", day + 1, [("libz", "1.0.0+b2", "wren")]).status_code == 200
    assert not any(e["advisory_id"] == "RB" for e in exposures(http, base_url))
    assert scan(http, base_url, "d1", day + 2, [("libz", "1.9.0", "wren")]).status_code == 200
    plan = post(http, base_url, "/plans", "ops-1", {"day": day + 3, "slots": 1})
    assert plan.status_code == 201
    ups = [u for u in plan.json()["plan"]["upgrades"] if u["deployment_id"] == "d1"]
    assert len(ups) == 1
    assert ups[0]["version"] == "1.10.0"


@pytest.mark.req("REQ-50")
def test_req50_heron_version_grammar(http, base_url):
    setup(http, base_url)
    valid = ["2", "2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0",
             "1.2.3.4.5", "2.0a1", "2.0b12", "2.0rc0", "2.0.post0",
             "2.0.dev0", "123456789!1.2"]
    for i, v in enumerate(valid):
        r = release(http, base_url, f"ok{i}", v, 0, "heron")
        assert r.status_code == 201, v
        assert r.json()["release"]["version"] == v
    invalid = ["1.2.3.4.5.6", "2.0rc", "2.0.post", "2.0.dev",
               "2.0rc1.post2", "2.0a1b2", "2.0.alpha1", "!2.0", "01!2.0",
               "2.0-rc1", "2.0c1", "2.0post1", "2.0rc01", "2.0a01",
               "2.0b01", "2.0.post01", "2.0.dev01", "2.01", "2.0.01",
               "2.0.1.2.3.4", "2.0RC1", "2.0.Post1", "2..0",
               "2.0.", "v2.0", "2.0+1", "1!2.0!", "2.0!", "2!"]
    for v in invalid:
        r = release(http, base_url, "badheron", v, 0, "heron")
        assert r.status_code == 422, v
        assert err_code(r) == "validation_failed"
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    dup1 = release(http, base_url, "libz", "0!2.0", 0, "heron")
    assert dup1.status_code == 409
    assert err_code(dup1) == "already_released"
    assert release(http, base_url, "libz", "1!0.3", 0, "heron").status_code == 201
    dup2 = release(http, base_url, "libz", "1!0.3.0", 0, "heron")
    assert dup2.status_code == 409
    assert err_code(dup2) == "already_released"
    bad_range = advisory(http, base_url, "BH", "libz",
                         [{"introduced": "1.2.3.4.5.6", "fixed": "2.0"}], 50, 0, "heron")
    assert bad_range.status_code == 422
    assert err_code(bad_range) == "validation_failed"
    bad_scan = scan(http, base_url, "d1", 1, [("libz", "2.0rc", "heron")])
    assert bad_scan.status_code == 422
    assert err_code(bad_scan) == "validation_failed"


@pytest.mark.req("REQ-51")
def test_req51_heron_ordering_and_equivalence(http, base_url):
    setup(http, base_url)
    chain = ["1.0.dev0", "1.0a1", "1.0a2", "1.0b1", "1.0rc1", "1.0",
             "1.0.post1", "1.0.post2", "1.0.1", "1.1", "2.0", "1!0.2",
             "1!0.3", "1!0.4"]
    for v in chain:
        r = release(http, base_url, "libz", v, 0, "heron")
        assert r.status_code == 201, v
    for alt in ["2.0.0", "2.0.0.0.0", "0!2.0", "1!0.3.0"]:
        dup = release(http, base_url, "libz", alt, 0, "heron")
        assert dup.status_code == 409, alt
        assert err_code(dup) == "already_released"
    assert release(http, base_url, "eq", "1.0a1", 0, "heron").status_code == 201
    dup_eq = release(http, base_url, "eq", "1.0.0a1", 0, "heron")
    assert dup_eq.status_code == 409
    assert err_code(dup_eq) == "already_released"
    for i in range(len(chain) - 1):
        r = advisory(http, base_url, f"H{i:02d}", "libz",
                     [{"introduced": chain[i], "fixed": chain[i + 1]}], 50, 0, "heron")
        assert r.status_code == 201, (chain[i], chain[i + 1])
    for aid, lo, hi in [("HREV1", "1!0.3", "1.0a1"),
                        ("HREV2", "1!0.3", "2.0"),
                        ("HREV3", "1.0.post1", "1.0")]:
        rev = advisory(http, base_url, aid, "libz",
                       [{"introduced": lo, "fixed": hi}], 50, 0, "heron")
        assert rev.status_code == 422, (lo, hi)
        assert err_code(rev) == "validation_failed"
    hep = advisory(http, base_url, "HEP", "libz",
                   [{"introduced": "2.0", "fixed": "1!0.3"}], 50, 0, "heron")
    assert hep.status_code == 201
    day = 1
    for i in range(len(chain) - 1):
        lo, hi = chain[i], chain[i + 1]
        assert scan(http, base_url, "d1", day, [("libz", lo, "heron")]).status_code == 200
        day += 1
        ids = {e["advisory_id"] for e in exposures(http, base_url)
               if e["deployment_id"] == "d1"}
        assert f"H{i:02d}" in ids, (lo, hi)
        assert scan(http, base_url, "d1", day, [("libz", hi, "heron")]).status_code == 200
        day += 1
        ids = {e["advisory_id"] for e in exposures(http, base_url)
               if e["deployment_id"] == "d1"}
        assert f"H{i:02d}" not in ids, (lo, hi)
    assert scan(http, base_url, "d1", day, [("libz", "1!0.2", "heron")]).status_code == 200
    day += 1
    ids = {e["advisory_id"] for e in exposures(http, base_url)
           if e["deployment_id"] == "d1"}
    assert "HEP" in ids
    assert scan(http, base_url, "d1", day, [("libz", "1!0.3.0", "heron")]).status_code == 200
    day += 1
    ids = {e["advisory_id"] for e in exposures(http, base_url)
           if e["deployment_id"] == "d1"}
    assert "HEP" not in ids
    assert scan(http, base_url, "d1", day, [("libz", "1.0.1", "heron")]).status_code == 200
    day += 1
    ids = {e["advisory_id"] for e in exposures(http, base_url)
           if e["deployment_id"] == "d1"}
    assert "HEP" not in ids
    assert scan(http, base_url, "d1", day, [("libz", "2.0", "heron")]).status_code == 200
    day += 1
    ids = {e["advisory_id"] for e in exposures(http, base_url)
           if e["deployment_id"] == "d1"}
    assert "HEP" in ids
    assert scan(http, base_url, "d1", day, [("libz", "1!0.3", "heron")]).status_code == 200
    day += 1
    ids = {e["advisory_id"] for e in exposures(http, base_url)
           if e["deployment_id"] == "d1"}
    assert "HEP" not in ids
    assert scan(http, base_url, "d1", day, [("libz", "1!0.2", "heron")]).status_code == 200
    day += 1
    ids = {e["advisory_id"] for e in exposures(http, base_url)
           if e["deployment_id"] == "d1"}
    assert "HEP" in ids
    assert scan(http, base_url, "d1", day, [("libz", "1.0a1", "heron")]).status_code == 200
    plan = post(http, base_url, "/plans", "ops-1", {"day": day + 1, "slots": 1})
    assert plan.status_code == 201
    ups = [u for u in plan.json()["plan"]["upgrades"] if u["deployment_id"] == "d1"]
    assert len(ups) == 1
    assert {k: ups[0][k] for k in ("deployment_id", "ecosystem", "package")} == {
        "deployment_id": "d1", "ecosystem": "heron", "package": "libz"}
    assert ups[0]["version"] in set(chain[2:])
    assert scan(http, base_url, "d1", day + 2,
                [("libz", ups[0]["version"], "heron")]).status_code == 200
    ids = {e["advisory_id"] for e in exposures(http, base_url)
           if e["deployment_id"] == "d1"}
    assert "H01" not in ids


@pytest.mark.req("REQ-52")
def test_req52_crane_version_grammar(http, base_url):
    setup(http, base_url)
    valid = ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "1.002-01",
             "1.2-0", "1:1", "1.2~rc1", "1.2a", "1.2.", "1.2+",
             "1.2-rc.1", "1.2-1a", "1.123456789-123456789"]
    for i, v in enumerate(valid):
        r = release(http, base_url, f"ok{i}", v, 0, "crane")
        assert r.status_code == 201, v
        assert r.json()["release"]["version"] == v
    invalid = ["a1.2", ":1.2", "02:1.2", "1.2-", "1.2-3-4", "1.2_3",
               "1.2 3", "1.1234567890", "1.2-1234567890", "1.2:3",
               "1.2+3:4", "1.2!", "-1.2", "1.2/3", "1.2,3",
               "1.2-3:4", "v1.2", "2:", "1.2\t"]
    for v in invalid:
        r = release(http, base_url, "badcrane", v, 0, "crane")
        assert r.status_code == 422, v
        assert err_code(r) == "validation_failed"
    assert release(http, base_url, "libz", "1.2", 0, "crane").status_code == 201
    for alt in ["0:1.2", "1.2-0", "1.02", "1.2-00"]:
        dup = release(http, base_url, "libz", alt, 0, "crane")
        assert dup.status_code == 409, alt
        assert err_code(dup) == "already_released"
    assert release(http, base_url, "libz", "1.2-1", 0, "crane").status_code == 201
    dup_rev = release(http, base_url, "libz", "1.2-01", 0, "crane")
    assert dup_rev.status_code == 409
    assert err_code(dup_rev) == "already_released"
    bad_range = advisory(http, base_url, "BC", "libz",
                         [{"introduced": "1.2", "fixed": "1.2-3-4"}], 50, 0, "crane")
    assert bad_range.status_code == 422
    assert err_code(bad_range) == "validation_failed"
    bad_scan = scan(http, base_url, "d1", 1, [("libz", "1.1234567890", "crane")])
    assert bad_scan.status_code == 422
    assert err_code(bad_scan) == "validation_failed"


@pytest.mark.req("REQ-53")
def test_req53_crane_ordering_and_same_version(http, base_url):
    setup(http, base_url)
    chain = ["1.0~rc1", "1.0", "1.0a", "1.0b", "1.0.", "1.0.1", "1.0+",
             "1.2", "1.2-1~rc1", "1.2-1", "1.2-1a", "1.2-2", "1.2-10",
             "1.2.1", "1.10", "2.0", "1:0.1"]
    for v in chain:
        r = release(http, base_url, "libz", v, 0, "crane")
        assert r.status_code == 201, v
    for alt in ["1.02", "1.2-0", "0:1.2"]:
        dup = release(http, base_url, "libz", alt, 0, "crane")
        assert dup.status_code == 409, alt
        assert err_code(dup) == "already_released"
    for i in range(len(chain) - 1):
        r = advisory(http, base_url, f"C{i:02d}", "libz",
                     [{"introduced": chain[i], "fixed": chain[i + 1]}], 50, 0, "crane")
        assert r.status_code == 201, (chain[i], chain[i + 1])
    day = 1
    for i in range(len(chain) - 1):
        lo, hi = chain[i], chain[i + 1]
        assert scan(http, base_url, "d1", day, [("libz", lo, "crane")]).status_code == 200
        day += 1
        ids = {e["advisory_id"] for e in exposures(http, base_url)
               if e["deployment_id"] == "d1"}
        assert f"C{i:02d}" in ids, (lo, hi)
        assert scan(http, base_url, "d1", day, [("libz", hi, "crane")]).status_code == 200
        day += 1
        ids = {e["advisory_id"] for e in exposures(http, base_url)
               if e["deployment_id"] == "d1"}
        assert f"C{i:02d}" not in ids, (lo, hi)

    setup(http, base_url)
    assert release(http, base_url, "libz", "1.2", 0, "crane").status_code == 201
    assert release(http, base_url, "libz", "2.0", 0, "crane").status_code == 201
    assert advisory(http, base_url, "CP", "libz",
                    [{"introduced": "1.2", "fixed": "2.0"}], 50, 0, "crane").status_code == 201
    assert scan(http, base_url, "d1", 1, [("libz", "1.2", "crane")]).status_code == 200
    plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 1})
    assert plan.status_code == 201
    ups = [u for u in plan.json()["plan"]["upgrades"] if u["deployment_id"] == "d1"]
    assert len(ups) == 1
    assert ups[0]["version"] == "2.0"


@pytest.mark.req("REQ-54")
def test_req54_yanks_route_validation_auth_idempotency(http, base_url):
    setup(http, base_url)
    assert release(http, base_url, "libz", "2.0", 0, "heron").status_code == 201
    assert release(http, base_url, "plainpkg", "1.0.0", 0).status_code == 201

    body = {"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 5}
    key = "yank-" + uuid.uuid4().hex
    r = yank(http, base_url, body, key=key)
    assert r.status_code == 200
    assert {k: r.json()["yank"][k] for k in ("ecosystem", "package", "version", "day")} == {
        "ecosystem": "heron", "package": "libz", "version": "2.0", "day": 5}
    first_body = r.json()
    r_again = yank(http, base_url, body, key=key)
    assert r_again.status_code == 200
    assert r_again.json() == first_body
    r_reuse = yank(http, base_url, {"ecosystem": "heron", "package": "libz",
                                    "version": "2.0.0", "day": 6}, key=key)
    assert r_reuse.status_code == 409
    assert err_code(r_reuse) == "idempotency_key_reuse"

    r_dup = yank(http, base_url, {"ecosystem": "heron", "package": "libz",
                                  "version": "2.0", "day": 7})
    assert r_dup.status_code == 409
    assert err_code(r_dup) == "already_yanked"
    r_unknown = yank(http, base_url, {"ecosystem": "heron", "package": "libz",
                                      "version": "9.9", "day": 8})
    assert r_unknown.status_code == 409
    assert err_code(r_unknown) == "unknown_release"
    r_unknown_pkg = yank(http, base_url, {"ecosystem": "wren", "package": "libz",
                                          "version": "2.0.0", "day": 8})
    assert r_unknown_pkg.status_code == 409
    assert err_code(r_unknown_pkg) == "unknown_release"

    r_plain = yank(http, base_url, {"package": "plainpkg", "version": "1.0.0", "day": 9})
    assert r_plain.status_code == 200
    assert {k: r_plain.json()["yank"][k] for k in ("ecosystem", "package", "version", "day")} == {
        "ecosystem": "plain", "package": "plainpkg", "version": "1.0.0", "day": 9}

    for bad in ["npm", "", "Heron", None, 3]:
        rb = {"ecosystem": bad, "package": "libz", "version": "2.0", "day": 10}
        r_bad = yank(http, base_url, rb)
        assert r_bad.status_code == 422, repr(bad)
        assert err_code(r_bad) == "validation_failed"

    r_nokey = post(http, base_url, "/yanks", "feed-1",
                   {"package": "plainpkg", "version": "1.0.0", "day": 10}, key=False)
    assert r_nokey.status_code == 422
    assert err_code(r_nokey) == "validation_failed"
    r_longkey = yank(http, base_url, {"package": "plainpkg", "version": "1.0.0", "day": 10},
                     key="k" * 201)
    assert r_longkey.status_code == 422
    assert err_code(r_longkey) == "validation_failed"

    for token in ["team-1", "ops-1", "scan-1"]:
        r_forbidden = post(http, base_url, "/yanks", token,
                           {"package": "plainpkg", "version": "1.0.0", "day": 10})
        assert r_forbidden.status_code == 403, token
        assert err_code(r_forbidden) == "forbidden"
    for token in [None, "no-such-token"]:
        r_unauth = post(http, base_url, "/yanks", token,
                        {"package": "plainpkg", "version": "1.0.0", "day": 10})
        assert r_unauth.status_code == 401
        assert err_code(r_unauth) == "unauthenticated"


@pytest.mark.req("REQ-56")
def test_req56_freezes_roles_bounds_errors_and_idempotency(http, base_url):
    setup(http, base_url)
    key = "freeze-" + uuid.uuid4().hex
    body = {"deployment_id": "d1", "from": 12, "until": 15, "day": 10}
    r = freeze(http, base_url, "team-1", body, key=key)
    assert r.status_code == 201
    want = {"deployment_id": "d1", "from": 12, "until": 15, "day": 10}
    assert {k: r.json()["freeze"][k] for k in want} == want
    first = r.json()
    r_again = freeze(http, base_url, "team-1", body, key=key)
    assert r_again.status_code == 201
    assert r_again.json() == first
    r_reuse = freeze(http, base_url, "team-1",
                     {"deployment_id": "d1", "from": 13, "until": 15, "day": 10}, key=key)
    assert r_reuse.status_code == 409
    assert err_code(r_reuse) == "idempotency_key_reuse"

    r_ops = freeze(http, base_url, "ops-1",
                   {"deployment_id": "d2", "from": 10, "until": 10, "day": 10})
    assert r_ops.status_code == 201
    assert {k: r_ops.json()["freeze"][k] for k in
            ("deployment_id", "from", "until", "day")} == {
        "deployment_id": "d2", "from": 10, "until": 10, "day": 10}
    r_ops_own = freeze(http, base_url, "ops-1",
                       {"deployment_id": "d1", "from": 20, "until": 21, "day": 10})
    assert r_ops_own.status_code == 201
    r_team_own = freeze(http, base_url, "team-1",
                        {"deployment_id": "d1", "from": 11, "until": 11, "day": 10})
    assert r_team_own.status_code == 201
    assert {k: r_team_own.json()["freeze"][k] for k in
            ("deployment_id", "from", "until", "day")} == {
        "deployment_id": "d1", "from": 11, "until": 11, "day": 10}

    r_other = freeze(http, base_url, "team-1",
                     {"deployment_id": "d2", "from": 12, "until": 15, "day": 10})
    assert r_other.status_code == 404
    assert err_code(r_other) == "not_found"
    r_unknown = freeze(http, base_url, "ops-1",
                       {"deployment_id": "ghost", "from": 12, "until": 15, "day": 10})
    assert r_unknown.status_code == 404
    assert err_code(r_unknown) == "not_found"

    for bad in [
        {"deployment_id": "d1", "from": 9, "until": 12, "day": 10},
        {"deployment_id": "d1", "from": 12, "until": 11, "day": 10},
        {"deployment_id": "d1", "from": True, "until": 12, "day": 10},
        {"deployment_id": "d1", "from": 12, "until": 15, "day": -1},
        {"deployment_id": "d1", "from": 12, "until": 15},
        {"deployment_id": "d1", "from": 12, "day": 10},
        {"deployment_id": "d1", "from": "12", "until": 15, "day": 10},
        {"deployment_id": "d1", "from": 12, "until": 15, "day": 10, "extra": 1},
    ]:
        r_bad = freeze(http, base_url, "ops-1", bad)
        assert r_bad.status_code == 422, bad
        assert err_code(r_bad) == "validation_failed"

    r_nokey = post(http, base_url, "/freezes", "ops-1",
                   {"deployment_id": "d1", "from": 12, "until": 15, "day": 10}, key=False)
    assert r_nokey.status_code == 422
    assert err_code(r_nokey) == "validation_failed"
    r_longkey = freeze(http, base_url, "ops-1",
                       {"deployment_id": "d1", "from": 12, "until": 15, "day": 10},
                       key="k" * 201)
    assert r_longkey.status_code == 422
    assert err_code(r_longkey) == "validation_failed"

    for token in ["feed-1", "scan-1"]:
        r_forbidden = post(http, base_url, "/freezes", token,
                           {"deployment_id": "d1", "from": 12, "until": 15, "day": 10})
        assert r_forbidden.status_code == 403, token
        assert err_code(r_forbidden) == "forbidden"
    for token in [None, "no-such-token"]:
        r_unauth = post(http, base_url, "/freezes", token,
                        {"deployment_id": "d1", "from": 12, "until": 15, "day": 10})
        assert r_unauth.status_code == 401
        assert err_code(r_unauth) == "unauthenticated"
