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


def post_no_key(http, base_url, path, token, body):
    headers = auth(token) if token is not None else {}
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


def err_code(resp):
    body = resp.json()
    return body["error"]["code"]


def setup(http, base_url):
    resp = reset(http, base_url, base_reset())
    assert resp.status_code == 204


@pytest.mark.req("REQ-14")
def test_req14_health_ready_without_auth(http, base_url):
    resp = http.get(base_url + "/health")
    assert resp.status_code == 200
    resp2 = http.get(base_url + "/health", headers=auth("definitely-unknown"))
    assert resp2.status_code == 200
    resp3 = http.get(base_url + "/health")
    assert resp3.status_code == 200


@pytest.mark.req("REQ-17")
def test_req17_reset_replaces_state_and_invalid_preserves(http, base_url):
    setup(http, base_url)
    r1 = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": 0})
    assert r1.status_code == 201
    marker = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "KEEP1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0})
    assert marker.status_code == 201

    invalid_bodies = [
        None,
        {},
        {"teams": [], "deployments": []},
        {"teams": [{"team_id": "t1", "token": "team-1"}], "deployments": [], "feed_token": "f", "scanner_token": "s"},
        {"teams": "nope", "deployments": [], "feed_token": "f", "scanner_token": "s", "ops_token": "o"},
    ]
    for bad in invalid_bodies:
        r = reset(http, base_url, bad)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"
    malformed = http.post(base_url + "/_test/reset", data="{bad json",
                          headers={"Content-Type": "application/json"}, timeout=10)
    assert malformed.status_code == 422
    assert err_code(malformed) == "validation_failed"

    still = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": 0})
    assert still.status_code == 409
    assert err_code(still) == "already_released"
    kept = get(http, base_url, "/advisories/KEEP1", "ops-1")
    assert kept.status_code == 200
    assert kept.json()["advisory"]["advisory_id"] == "KEEP1"

    fresh = {
        "teams": [{"team_id": "t9", "token": "team-9"}],
        "deployments": [{"deployment_id": "d9", "team_id": "t9", "criticality": 1, "windows": [0]}],
        "feed_token": "feed-9",
        "scanner_token": "scan-9",
        "ops_token": "ops-9",
    }
    r = reset(http, base_url, fresh)
    assert r.status_code == 204
    assert r.content == b""
    old_feed = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": 0})
    assert old_feed.status_code == 401
    assert err_code(old_feed) == "unauthenticated"
    old_ops = get(http, base_url, "/advisories/KEEP1", "ops-1")
    assert old_ops.status_code == 401
    assert err_code(old_ops) == "unauthenticated"
    old_team = get(http, base_url, "/deployments/d1", "team-1")
    assert old_team.status_code == 401
    assert err_code(old_team) == "unauthenticated"
    new_feed = post(http, base_url, "/releases", "feed-9", {"package": "libz", "version": "1.0.0", "day": 0})
    assert new_feed.status_code == 201
    gone = get(http, base_url, "/advisories/KEEP1", "ops-9")
    assert gone.status_code == 404
    assert err_code(gone) == "not_found"
    new_team = get(http, base_url, "/deployments/d9", "team-9")
    assert new_team.status_code == 200
    assert new_team.json()["deployment"]["deployment_id"] == "d9"


@pytest.mark.req("REQ-19")
def test_req19_bearer_auth_required_exact_statuses(http, base_url):
    setup(http, base_url)
    post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": 0})
    post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0})

    routes = [
        ("POST", "/tokens", {"team_id": "t1", "token": "n1", "day": 1}, "ops-1", "team-1"),
        ("POST", "/releases", {"package": "p2", "version": "1.0.0", "day": 1}, "feed-1", "ops-1"),
        ("POST", "/advisories", {"advisory_id": "A9", "package": "libz",
                                  "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                                  "severity": 10, "likelihood": 1, "day": 1}, "feed-1", "scan-1"),
        ("POST", "/advisories/A1/exploited", {"day": 1}, "feed-1", "team-1"),
        ("POST", "/deployments/d1/scans", {"day": 1, "packages": []}, "scan-1", "feed-1"),
        ("POST", "/deployments/d1/changes", {"day": 1, "criticality": 4}, "ops-1", "team-1"),
        ("POST", "/plans", {"day": 1, "slots": 0}, "ops-1", "scan-1"),
        ("GET", "/advisories/A1", None, "ops-1", "feed-1"),
    ]
    for method, path, body, good, wrong in routes:
        if method == "POST":
            r = post_no_key(http, base_url, path, None, body)
            assert r.status_code == 401
            assert err_code(r) == "unauthenticated"
            r = post_no_key(http, base_url, path, "no-such-token", body)
            assert r.status_code == 401
            assert err_code(r) == "unauthenticated"
            r = post_no_key(http, base_url, path, wrong, body)
            assert r.status_code == 403
            assert err_code(r) == "forbidden"
        else:
            r = get(http, base_url, path, None)
            assert r.status_code == 401
            assert err_code(r) == "unauthenticated"
            r = get(http, base_url, path, "no-such-token")
            assert r.status_code == 401
            assert err_code(r) == "unauthenticated"
            r = get(http, base_url, path, wrong)
            assert r.status_code == 403
            assert err_code(r) == "forbidden"

    bad_scheme = http.post(base_url + "/plans", json={"day": 1, "slots": 0},
                           headers={"Authorization": "Basic abc", "Idempotency-Key": "k-scheme"})
    assert bad_scheme.status_code == 401
    assert err_code(bad_scheme) == "unauthenticated"
    empty_bearer = http.post(base_url + "/plans", json={"day": 1, "slots": 0},
                             headers={"Authorization": "Bearer ", "Idempotency-Key": "k-empty"})
    assert empty_bearer.status_code == 401
    assert err_code(empty_bearer) == "unauthenticated"


@pytest.mark.req("REQ-09")
def test_req09_day_validation_stale_time_and_high_water(http, base_url):
    setup(http, base_url)
    bad_days = [None, -1, -100, True, False, 1.5, "0", [], {}]
    for bad in bad_days:
        body = {"package": "pbad", "version": "1.0.0"}
        if bad is not None:
            body["day"] = bad
        r = post(http, base_url, "/releases", "feed-1", body)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    r = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": 0})
    assert r.status_code == 201
    assert r.json()["release"]["day"] == 0

    r = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.1.0", "day": 10})
    assert r.status_code == 201
    assert r.json()["release"]["day"] == 10

    stale = post(http, base_url, "/releases", "feed-1", {"package": "newpkg", "version": "1.0.0", "day": 9})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"
    eq = post(http, base_url, "/releases", "feed-1", {"package": "newpkg", "version": "1.0.0", "day": 10})
    assert eq.status_code == 201

    failed_high = post(http, base_url, "/releases", "feed-1", {"package": "BAD NAME", "version": "1.0.0", "day": 100})
    assert failed_high.status_code == 422
    failed_high2 = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": 100})
    assert failed_high2.status_code == 409
    assert err_code(failed_high2) == "already_released"
    nextok = post(http, base_url, "/releases", "feed-1", {"package": "afterfail", "version": "1.0.0", "day": 11})
    assert nextok.status_code == 201

    adv = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 11})
    assert adv.status_code == 201

    post(http, base_url, "/releases", "feed-1", {"package": "tick", "version": "1.0.0", "day": 20})

    checks = [
        ("/releases", "feed-1", {"package": "stale1", "version": "1.0.0", "day": 19}),
        ("/advisories", "feed-1", {"advisory_id": "A2", "package": "libz",
                                   "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                                   "severity": 50, "likelihood": 10, "day": 19}),
        ("/advisories/A1/exploited", "feed-1", {"day": 19}),
        ("/deployments/d1/scans", "scan-1", {"day": 19, "packages": []}),
        ("/deployments/d1/changes", "ops-1", {"day": 19, "criticality": 4}),
        ("/tokens", "ops-1", {"team_id": "t1", "token": "stale-tok", "day": 19}),
        ("/plans", "ops-1", {"day": 19, "slots": 0}),
    ]
    for path, tok, body in checks:
        r = post(http, base_url, path, tok, body)
        assert r.status_code == 409
        assert err_code(r) == "stale_time"

    unchanged = post(http, base_url, "/releases", "feed-1", {"package": "stale1", "version": "1.0.0", "day": 20})
    assert unchanged.status_code == 201
    still_null = get(http, base_url, "/advisories/A1", "ops-1")
    assert still_null.json()["advisory"]["exploited_day"] is None


@pytest.mark.req("REQ-11")
def test_req11_version_syntax_and_numeric_ordering(http, base_url):
    setup(http, base_url)
    valid = ["0.0.0", "1.2.3", "1.10.0", "999999999.999999999.999999999", "0.0.999999999"]
    for i, v in enumerate(valid):
        r = post(http, base_url, "/releases", "feed-1", {"package": f"vp{i}", "version": v, "day": 0})
        assert r.status_code == 201
        assert r.json()["release"]["version"] == v

    invalid = ["01.0.0", "1.02.0", "1.0.00", "1000000000.0.0", "1.0", "1.0.0.0",
               "a.0.0", " 1.0.0", "1.0.0 ", "", "-1.0.0", "1.-2.0", "1.0.0\n", 1, None, "1..0"]
    for i, v in enumerate(invalid):
        r = post(http, base_url, "/releases", "feed-1", {"package": f"vx{i}", "version": v, "day": 0})
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    numeric = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "NUM1", "package": "libz",
        "ranges": [{"introduced": "1.9.0", "fixed": "1.10.0"}],
        "severity": 50, "likelihood": 10, "day": 0})
    assert numeric.status_code == 201
    rs = numeric.json()["advisory"]["ranges"]
    assert len(rs) == 1
    assert rs[0]["introduced"] == "1.9.0"
    assert rs[0]["fixed"] == "1.10.0"
    r1 = post(http, base_url, "/releases", "feed-1", {"package": "ord", "version": "1.10.0", "day": 0})
    r2 = post(http, base_url, "/releases", "feed-1", {"package": "ord", "version": "1.9.0", "day": 0})
    assert r1.status_code == 201
    assert r2.status_code == 201


@pytest.mark.req("REQ-22")
def test_req22_issue_tokens_each_kind_exact_fields(http, base_url):
    setup(http, base_url)
    r = post(http, base_url, "/tokens", "ops-1", {"team_id": "t1", "token": "team-1-new", "day": 12})
    assert r.status_code == 200
    body = r.json()
    assert body["token"]["team_id"] == "t1"
    assert body["token"]["day"] == 12
    assert "token" not in body["token"]
    assert "team-1-new" not in r.text

    for role, newtok, path, payload in [
        ("feed", "feed-2", "/releases", {"package": "feedpkg", "version": "1.0.0", "day": 12}),
        ("scanner", "scan-2", "/deployments/d1/scans", {"day": 12, "packages": []}),
    ]:
        r = post(http, base_url, "/tokens", "ops-1", {"role": role, "token": newtok, "day": 12})
        assert r.status_code == 200
        tb = r.json()["token"]
        assert tb["day"] == 12
        assert newtok not in r.text
        assert "token" not in tb
        used = post(http, base_url, path, newtok, payload)
        assert used.status_code in (200, 201)

    used_team = get(http, base_url, "/deployments/d1", "team-1-new")
    assert used_team.status_code == 200


@pytest.mark.req("REQ-25")
def test_req25_release_create_duplicate_and_boundaries(http, base_url):
    setup(http, base_url)
    r = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.2.0", "day": 0})
    assert r.status_code == 201
    rel = r.json()["release"]
    assert rel["package"] == "libz"
    assert rel["version"] == "1.2.0"
    assert rel["day"] == 0

    r2 = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.3.0", "day": 0})
    assert r2.status_code == 201
    assert r2.json()["release"]["version"] == "1.3.0"

    dup = post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.2.0", "day": 0})
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"

    name64 = "a" + "b" * 63
    ok = post(http, base_url, "/releases", "feed-1", {"package": name64, "version": "1.0.0", "day": 0})
    assert ok.status_code == 201
    assert ok.json()["release"]["package"] == name64
    for bad_pkg in ["A" + "b" * 63, "a" + "b" * 64, "-abc", "a_b", "lib.z", ""]:
        bad = post(http, base_url, "/releases", "feed-1", {"package": bad_pkg, "version": "1.0.0", "day": 0})
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"

    denied = post(http, base_url, "/releases", "ops-1", {"package": "denied", "version": "1.0.0", "day": 0})
    assert denied.status_code == 403
    assert err_code(denied) == "forbidden"


@pytest.mark.req("REQ-26")
def test_req26_advisory_create_bounds_unreleased_duplicate(http, base_url):
    setup(http, base_url)
    r = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
        "severity": 75, "likelihood": 120, "day": 3})
    assert r.status_code == 201
    adv = r.json()["advisory"]
    assert adv["advisory_id"] == "A1"
    assert adv["package"] == "libz"
    assert len(adv["ranges"]) == 1
    assert adv["ranges"][0]["introduced"] == "1.0.0"
    assert adv["ranges"][0]["fixed"] == "1.2.0"
    assert adv["severity"] == 75
    assert adv["likelihood"] == 120
    assert adv["published_day"] == 3
    assert adv["exploited_day"] is None

    unreleased = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A-UNREL", "package": "never-released-pkg",
        "ranges": [{"introduced": None, "fixed": "1.0.0"}],
        "severity": 0, "likelihood": 0, "day": 3})
    assert unreleased.status_code == 201
    assert unreleased.json()["advisory"]["package"] == "never-released-pkg"
    assert unreleased.json()["advisory"]["ranges"][0]["introduced"] is None

    maxed = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A-MAX", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": None} for _ in range(10)],
        "severity": 100, "likelihood": 1000, "day": 3})
    assert maxed.status_code == 201
    assert len(maxed.json()["advisory"]["ranges"]) == 10
    assert maxed.json()["advisory"]["ranges"][0]["fixed"] is None

    dup = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A1", "package": "other",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 10, "likelihood": 10, "day": 3})
    assert dup.status_code == 409
    assert err_code(dup) == "already_exists"

    bads = [
        {"advisory_id": "B1", "package": "libz", "ranges": [], "severity": 10, "likelihood": 10, "day": 3},
        {"advisory_id": "B2", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"} for _ in range(11)],
         "severity": 10, "likelihood": 10, "day": 3},
        {"advisory_id": "B3", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": -1, "likelihood": 10, "day": 3},
        {"advisory_id": "B4", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 101, "likelihood": 10, "day": 3},
        {"advisory_id": "B5", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 10, "likelihood": -1, "day": 3},
        {"advisory_id": "B6", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 10, "likelihood": 1001, "day": 3},
        {"advisory_id": "B7", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": True, "likelihood": 10, "day": 3},
        {"advisory_id": "B8", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 10, "likelihood": False, "day": 3},
        {"advisory_id": "B9", "package": "libz",
         "ranges": [{"introduced": "1.0.0", "fixed": "2.0"}], "severity": 10, "likelihood": 10, "day": 3},
    ]
    for bad in bads:
        r = post(http, base_url, "/advisories", "feed-1", bad)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"


@pytest.mark.req("REQ-27")
def test_req27_flag_exploited_and_get_advisory(http, base_url):
    setup(http, base_url)
    r = post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
        "severity": 75, "likelihood": 120, "day": 3})
    assert r.status_code == 201

    flagged = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 9})
    assert flagged.status_code == 200
    adv = flagged.json()["advisory"]
    assert adv["advisory_id"] == "A1"
    assert adv["exploited_day"] == 9
    assert adv["published_day"] == 3
    assert adv["severity"] == 75

    again = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 10})
    assert again.status_code == 409
    assert err_code(again) == "already_exploited"

    got = get(http, base_url, "/advisories/A1", "ops-1")
    assert got.status_code == 200
    g = got.json()["advisory"]
    assert g["advisory_id"] == "A1"
    assert g["package"] == "libz"
    assert len(g["ranges"]) == 1
    assert g["ranges"][0]["introduced"] == "1.0.0"
    assert g["ranges"][0]["fixed"] == "1.2.0"
    assert g["severity"] == 75
    assert g["likelihood"] == 120
    assert g["published_day"] == 3
    assert g["exploited_day"] == 9

    for tok in ["feed-1", "scan-1", "team-1"]:
        denied = get(http, base_url, "/advisories/A1", tok)
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"


@pytest.mark.req("REQ-28")
def test_req28_scans_replace_validate_duplicates_unknown_release(http, base_url):
    setup(http, base_url)
    assert post(http, base_url, "/releases", "feed-1", {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert post(http, base_url, "/releases", "feed-1", {"package": "alpha", "version": "2.0.0", "day": 0}).status_code == 201

    r = post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 4, "packages": [{"package": "libz", "version": "1.0.0"}]})
    assert r.status_code == 200
    dep = r.json()["deployment"]
    assert dep["deployment_id"] == "d1"
    assert len(dep["packages"]) == 1
    assert dep["packages"][0]["package"] == "libz"
    assert dep["packages"][0]["version"] == "1.0.0"

    r2 = post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 5, "packages": [{"package": "alpha", "version": "2.0.0"}]})
    assert r2.status_code == 200
    p2 = r2.json()["deployment"]["packages"]
    assert len(p2) == 1
    assert p2[0]["package"] == "alpha"
    assert p2[0]["version"] == "2.0.0"

    empty = post(http, base_url, "/deployments/d1/scans", "scan-1", {"day": 6, "packages": []})
    assert empty.status_code == 200
    assert empty.json()["deployment"]["packages"] == []

    dup = post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 7, "packages": [{"package": "libz", "version": "1.0.0"},
                               {"package": "libz", "version": "1.0.0"}]})
    assert dup.status_code == 422
    assert err_code(dup) == "validation_failed"

    unknown_ver = post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 7, "packages": [{"package": "libz", "version": "9.9.9"}]})
    assert unknown_ver.status_code == 409
    assert err_code(unknown_ver) == "unknown_release"

    unknown_pkg = post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 7, "packages": [{"package": "nosuchpkg", "version": "1.0.0"}]})
    assert unknown_pkg.status_code == 409
    assert err_code(unknown_pkg) == "unknown_release"

    for tok in ["feed-1", "team-1", "ops-1"]:
        denied = post(http, base_url, "/deployments/d1/scans", tok, {"day": 7, "packages": []})
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"


@pytest.mark.req("REQ-30")
def test_req30_deployment_changes_fields_validation_roles(http, base_url):
    setup(http, base_url)
    r = post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 5, "criticality": 5})
    assert r.status_code == 200
    dep = r.json()["deployment"]
    assert dep["deployment_id"] == "d1"
    assert dep["criticality"] == 5
    assert dep["windows"] == [0, 1, 2, 3, 4, 5, 6]

    r2 = post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 6, "windows": [1, 4]})
    assert r2.status_code == 200
    d2 = r2.json()["deployment"]
    assert d2["windows"] == [1, 4]
    assert d2["criticality"] == 5

    r3 = post(http, base_url, "/deployments/d1/changes", "ops-1",
              {"day": 7, "criticality": 1, "windows": [0, 3]})
    assert r3.status_code == 200
    assert r3.json()["deployment"]["criticality"] == 1
    assert r3.json()["deployment"]["windows"] == [0, 3]

    bad_bodies = [
        {"day": 8},
        {"day": 8, "criticality": 0},
        {"day": 8, "criticality": 6},
        {"day": 8, "criticality": True},
        {"day": 8, "criticality": "4"},
        {"day": 8, "windows": []},
        {"day": 8, "windows": [7]},
        {"day": 8, "windows": [1, 1]},
        {"day": 8, "windows": ["1"]},
        {"day": -1, "criticality": 3},
        {"criticality": 3},
    ]
    for bad in bad_bodies:
        r = post(http, base_url, "/deployments/d1/changes", "ops-1", bad)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    stale = post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 4, "criticality": 2})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"

    for tok in ["feed-1", "scan-1", "team-1"]:
        denied = post(http, base_url, "/deployments/d1/changes", tok, {"day": 9, "criticality": 2})
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"


@pytest.mark.req("REQ-36")
def test_req36_plan_shape_slots_bounds_repeat_day(http, base_url):
    setup(http, base_url)
    r = post(http, base_url, "/plans", "ops-1", {"day": 7, "slots": 12})
    assert r.status_code == 201
    plan = r.json()["plan"]
    assert plan["day"] == 7
    assert plan["slots"] == 12
    assert isinstance(plan["upgrades"], list)
    for up in plan["upgrades"]:
        assert isinstance(up, dict)
        assert isinstance(up["deployment_id"], str)
        assert isinstance(up["package"], str)
        assert isinstance(up["version"], str)

    zero = post(http, base_url, "/plans", "ops-1", {"day": 8, "slots": 0})
    assert zero.status_code == 201
    assert zero.json()["plan"]["slots"] == 0
    assert zero.json()["plan"]["upgrades"] == []

    thousand = post(http, base_url, "/plans", "ops-1", {"day": 9, "slots": 1000})
    assert thousand.status_code == 201
    assert thousand.json()["plan"]["slots"] == 1000

    repeat = post(http, base_url, "/plans", "ops-1", {"day": 9, "slots": 3})
    assert repeat.status_code == 409
    assert err_code(repeat) == "already_planned"

    stale_repeat = post(http, base_url, "/plans", "ops-1", {"day": 7, "slots": 3})
    assert stale_repeat.status_code == 409
    assert err_code(stale_repeat) == "stale_time"

    stale = post(http, base_url, "/plans", "ops-1", {"day": 6, "slots": 1})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"

    bads = [
        {"day": 10, "slots": -1},
        {"day": 10, "slots": 1001},
        {"day": 10, "slots": True},
        {"day": 10, "slots": False},
        {"day": 10, "slots": "1"},
        {"day": 10},
        {"slots": 1},
        {"day": -1, "slots": 1},
    ]
    for bad in bads:
        r = post(http, base_url, "/plans", "ops-1", bad)
        assert r.status_code == 422
        assert err_code(r) == "validation_failed"

    for tok in ["feed-1", "scan-1", "team-1"]:
        denied = post(http, base_url, "/plans", tok, {"day": 11, "slots": 1})
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"
