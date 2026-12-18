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


@pytest.mark.req("REQ-25")
def test_req25_release_requires_representation_validation_and_prior_behavior(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204

    omitted = release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0})
    assert omitted.status_code == 201
    omitted_rel = omitted.json()["release"]
    assert omitted_rel["ecosystem"] == "plain"
    assert omitted_rel["package"] == "app"
    assert omitted_rel["version"] == "1.0.0"
    assert omitted_rel["day"] == 0
    assert omitted_rel["requires"] == []

    empty = release(http, base_url, {"package": "app", "version": "1.1.0", "day": 0,
                                     "requires": []})
    assert empty.status_code == 201
    assert empty.json()["release"]["requires"] == []

    populated = release(http, base_url, {
        "package": "app", "version": "2.1.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }, ecosystem="wren")
    assert populated.status_code == 201
    pop_rel = populated.json()["release"]
    assert pop_rel["ecosystem"] == "wren"
    assert pop_rel["package"] == "app"
    assert pop_rel["version"] == "2.1.0"
    assert pop_rel["day"] == 0
    pop_reqs = pop_rel["requires"]
    assert len(pop_reqs) == 1
    assert pop_reqs[0]["package"] == "libz"
    assert pop_reqs[0]["range"]["introduced"] == "1.2.0"
    assert pop_reqs[0]["range"]["fixed"] == "2.0.0"

    ten = [{"package": f"dep-{i}", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}
           for i in range(10)]
    maxed = release(http, base_url, {"package": "big", "version": "1.0.0", "day": 0,
                                     "requires": ten})
    assert maxed.status_code == 201
    maxed_reqs = maxed.json()["release"]["requires"]
    assert len(maxed_reqs) == 10
    assert {r["package"] for r in maxed_reqs} == {f"dep-{i}" for i in range(10)}

    eleven = [{"package": f"dep-{i}", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}
              for i in range(11)]
    over = release(http, base_url, {"package": "over", "version": "1.0.0", "day": 0,
                                    "requires": eleven})
    assert over.status_code == 422
    assert err_code(over) == "validation_failed"

    bads = [
        {"package": "selfy", "version": "1.0.0", "day": 0,
         "requires": [{"package": "selfy",
                       "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]},
        {"package": "dupe", "version": "1.0.0", "day": 0,
         "requires": [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}},
                      {"package": "libz", "range": {"introduced": "2.0.0", "fixed": "3.0.0"}}]},
        {"package": "badname", "version": "1.0.0", "day": 0,
         "requires": [{"package": "Bad", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]},
        {"package": "nopkg", "version": "1.0.0", "day": 0,
         "requires": [{"range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]},
        {"package": "norange", "version": "1.0.0", "day": 0,
         "requires": [{"package": "libz"}]},
        {"package": "reversed", "version": "1.0.0", "day": 0,
         "requires": [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "1.0.0"}}]},
        {"package": "equal", "version": "1.0.0", "day": 0,
         "requires": [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "2.0.0"}}]},
        {"package": "badver", "version": "1.0.0", "day": 0,
         "requires": [{"package": "libz", "range": {"introduced": "1.0", "fixed": "2.0.0"}}]},
        {"package": "extrarange", "version": "1.0.0", "day": 0,
         "requires": [{"package": "libz",
                       "range": {"introduced": "1.0.0", "fixed": "2.0.0", "extra": 1}}]},
        {"package": "cross", "version": "1.0.0", "day": 0,
         "requires": [{"package": "libz", "ecosystem": "plain",
                       "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]},
        {"package": "notlist", "version": "1.0.0", "day": 0,
         "requires": {"package": "libz",
                      "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}},
        {"package": "notobj", "version": "1.0.0", "day": 0, "requires": ["libz"]},
    ]
    for bad in bads:
        resp = release(http, base_url, bad)
        assert resp.status_code == 422, repr(bad)
        assert err_code(resp) == "validation_failed"

    wren_reversed = release(http, base_url, {
        "package": "wapp", "version": "1.0.0", "day": 0,
        "requires": [{"package": "wlib", "range": {"introduced": "2.0.0", "fixed": "1.2.0"}}],
    }, ecosystem="wren")
    assert wren_reversed.status_code == 422
    assert err_code(wren_reversed) == "validation_failed"

    unknown_top = release(http, base_url, {"package": "unknown", "version": "1.0.0", "day": 0,
                                           "extra": True})
    assert unknown_top.status_code == 422
    assert err_code(unknown_top) == "validation_failed"

    bad_eco = release(http, base_url, {"package": "bad-eco", "version": "1.0.0", "day": 0},
                      ecosystem="npm")
    assert bad_eco.status_code == 422
    assert err_code(bad_eco) == "validation_failed"

    bad_version = release(http, base_url, {"package": "bad-ver", "version": "1.0", "day": 0})
    assert bad_version.status_code == 422
    assert err_code(bad_version) == "validation_failed"

    denied = release(http, base_url, {"package": "denied", "version": "1.0.0", "day": 0},
                     token="ops-1")
    assert denied.status_code == 403
    assert err_code(denied) == "forbidden"

    keyed_body = {"package": "app", "version": "3.0.0", "day": 0,
                  "requires": [{"package": "libz",
                                "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]}
    first = release(http, base_url, keyed_body, key="req-key-1")
    assert first.status_code == 201
    first_body = first.json()
    assert first_body["release"]["requires"][0]["package"] == "libz"
    replay = release(http, base_url, keyed_body, key="req-key-1")
    assert replay.status_code == 201
    assert replay.json() == first_body

    reuse = release(http, base_url, {"package": "other", "version": "1.0.0", "day": 0},
                    key="req-key-1")
    assert reuse.status_code == 409

    dup = release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0})
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"

    assert release(http, base_url, {"package": "late", "version": "1.0.0", "day": 5},
                   key="stale-key").status_code == 201
    stale = release(http, base_url, {"package": "later", "version": "1.0.0", "day": 0})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"


@pytest.mark.req("REQ-64")
def test_req64_requirement_holds_absent_bounds_installed_release_and_plan_eligibility(http, base_url):
    # Part 1: requirements of the upgraded package itself. app 2.0.0 requires libz in
    # [1.2.0, 2.0.0); its upgrade closes app's exposure exactly when libz is run in range.
    part1_cases = [
        (None, False),
        ("1.1.0", False),
        ("1.2.0", True),
        ("1.3.0", True),
        ("2.0.0", False),
        ("2.1.0", False),
    ]
    for b_version, holds in part1_cases:
        assert reset(http, base_url, base_reset()).status_code == 204
        assert release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0}).status_code == 201
        assert release(http, base_url, {
            "package": "app", "version": "2.0.0", "day": 0,
            "requires": [{"package": "libz",
                          "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
        }).status_code == 201
        packages = [{"package": "app", "version": "1.0.0"}]
        if b_version is not None:
            assert release(http, base_url, {"package": "libz", "version": b_version, "day": 0}).status_code == 201
            packages.append({"package": "libz", "version": b_version})
        assert advisory(http, base_url, {
            "advisory_id": "A1", "package": "app",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
        assert scan(http, base_url, "d1", {"day": 1, "packages": packages}).status_code == 200
        p = plan(http, base_url, {"day": 7, "slots": 1})
        assert p.status_code == 201
        plan_body = p.json()["plan"]
        assert plan_body["day"] == 7
        assert plan_body["slots"] == 1
        ups = plan_body["upgrades"]
        if holds:
            assert len(ups) == 1, (b_version, ups)
            assert {k: ups[0][k] for k in ("deployment_id", "ecosystem", "package", "version")} == {
                "deployment_id": "d1", "ecosystem": "plain", "package": "app", "version": "2.0.0"}
        else:
            assert ups == [], (b_version, ups)

    # Part 2: requirements imposed on the upgraded package by another installed package.
    # app 1.0.0 requires libz in [1.2.0, 2.0.0); upgrading libz to close its exposure is
    # allowed only when the target version is inside that range.
    part2_cases = [
        ("1.1.0", False),
        ("1.2.0", True),
        ("1.5.0", True),
        ("2.0.0", False),
        ("2.1.0", False),
    ]
    for target, holds in part2_cases:
        assert reset(http, base_url, base_reset()).status_code == 204
        assert release(http, base_url, {
            "package": "app", "version": "1.0.0", "day": 0,
            "requires": [{"package": "libz",
                          "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
        }).status_code == 201
        assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
        assert release(http, base_url, {"package": "libz", "version": target, "day": 0}).status_code == 201
        assert advisory(http, base_url, {
            "advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.1.0"}],
            "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
        assert scan(http, base_url, "d1", {"day": 1, "packages": [
            {"package": "app", "version": "1.0.0"},
            {"package": "libz", "version": "1.0.0"},
        ]}).status_code == 200
        p = plan(http, base_url, {"day": 7, "slots": 1})
        assert p.status_code == 201
        ups = p.json()["plan"]["upgrades"]
        if holds:
            assert len(ups) == 1, (target, ups)
            assert {k: ups[0][k] for k in ("deployment_id", "ecosystem", "package", "version")} == {
                "deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": target}
        else:
            assert ups == [], (target, ups)

    # Part 3a: change the requiring package's installed release from one that requires libz
    # to one that requires nothing.
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {
        "package": "app", "version": "1.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.1.0", "day": 0}).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "1.1.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p_old = plan(http, base_url, {"day": 7, "slots": 1})
    assert p_old.status_code == 201
    assert p_old.json()["plan"]["upgrades"] == []
    assert release(http, base_url, {"package": "app", "version": "1.5.0", "day": 8}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 8, "packages": [
        {"package": "app", "version": "1.5.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p_new = plan(http, base_url, {"day": 9, "slots": 1})
    assert p_new.status_code == 201
    ups_new = p_new.json()["plan"]["upgrades"]
    assert len(ups_new) == 1, ups_new
    assert {k: ups_new[0][k] for k in ("deployment_id", "ecosystem", "package", "version")} == {
        "deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.1.0"}

    # Part 3b: a released but not installed requiring version imposes nothing; installing it
    # does impose its requirements.
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.1.0", "day": 0}).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "1.1.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p_before = plan(http, base_url, {"day": 7, "slots": 1})
    assert p_before.status_code == 201
    ups_before = p_before.json()["plan"]["upgrades"]
    assert len(ups_before) == 1, ups_before
    assert {k: ups_before[0][k] for k in ("deployment_id", "ecosystem", "package", "version")} == {
        "deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.1.0"}
    assert release(http, base_url, {
        "package": "app", "version": "1.1.0", "day": 8,
        "requires": [{"package": "libz",
                      "range": {"introduced": "2.0.0", "fixed": "3.0.0"}}],
    }).status_code == 201
    assert scan(http, base_url, "d1", {"day": 8, "packages": [
        {"package": "app", "version": "1.1.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p_after = plan(http, base_url, {"day": 9, "slots": 1})
    assert p_after.status_code == 201
    assert p_after.json()["plan"]["upgrades"] == []

    # Part 4: the requirement names the package in the requiring package's ecosystem; a
    # same-named package in another ecosystem does not satisfy it.
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {
        "package": "app", "version": "2.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.3.0", "day": 0},
                   ecosystem="wren").status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.3.0", "day": 0}).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "app",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "libz", "version": "1.3.0"},
    ]}).status_code == 200
    p_wrong_eco = plan(http, base_url, {"day": 7, "slots": 1})
    assert p_wrong_eco.status_code == 201
    assert p_wrong_eco.json()["plan"]["upgrades"] == []
    assert scan(http, base_url, "d1", {"day": 8, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "libz", "version": "1.3.0"},
        {"package": "libz", "version": "1.3.0"},
    ]}).status_code == 200
    p_right_eco = plan(http, base_url, {"day": 9, "slots": 1})
    assert p_right_eco.status_code == 201
    ups_eco = p_right_eco.json()["plan"]["upgrades"]
    assert len(ups_eco) == 1, ups_eco
    assert {k: ups_eco[0][k] for k in ("deployment_id", "ecosystem", "package", "version")} == {
        "deployment_id": "d1", "ecosystem": "plain", "package": "app", "version": "2.0.0"}

    # Part 5: nullable range bounds in requirements.
    nullable_cases = [
        ({"introduced": None, "fixed": "2.0.0"}, "1.9.9", True),
        ({"introduced": None, "fixed": "2.0.0"}, "2.0.0", False),
        ({"introduced": "1.2.0", "fixed": None}, "1.2.0", True),
        ({"introduced": "1.2.0", "fixed": None}, "1.1.0", False),
    ]
    for req_range, b_version, holds in nullable_cases:
        assert reset(http, base_url, base_reset()).status_code == 204
        assert release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0}).status_code == 201
        assert release(http, base_url, {
            "package": "app", "version": "2.0.0", "day": 0,
            "requires": [{"package": "libz", "range": req_range}],
        }).status_code == 201
        assert release(http, base_url, {"package": "libz", "version": b_version, "day": 0}).status_code == 201
        assert advisory(http, base_url, {
            "advisory_id": "A1", "package": "app",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
        assert scan(http, base_url, "d1", {"day": 1, "packages": [
            {"package": "app", "version": "1.0.0"},
            {"package": "libz", "version": b_version},
        ]}).status_code == 200
        p_null = plan(http, base_url, {"day": 7, "slots": 1})
        assert p_null.status_code == 201
        ups_null = p_null.json()["plan"]["upgrades"]
        if holds:
            assert len(ups_null) == 1, (req_range, b_version, ups_null)
            assert {k: ups_null[0][k] for k in ("deployment_id", "ecosystem", "package", "version")} == {
                "deployment_id": "d1", "ecosystem": "plain", "package": "app", "version": "2.0.0"}
        else:
            assert ups_null == [], (req_range, b_version, ups_null)
