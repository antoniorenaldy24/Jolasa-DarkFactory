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
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.1.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.2.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.3.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "2.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {
        "package": "app", "version": "1.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p1 = plan(http, base_url, {"day": 7, "slots": 1})
    assert p1.status_code == 201
    ups1 = p1.json()["plan"]["upgrades"]
    assert len(ups1) == 1
    assert ups1[0]["deployment_id"] == "d1"
    assert ups1[0]["ecosystem"] == "plain"
    assert ups1[0]["package"] == "libz"
    assert ups1[0]["version"] == "1.2.0"

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.1.0", "day": 0}).status_code == 201
    assert release(http, base_url, {
        "package": "app", "version": "1.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p2 = plan(http, base_url, {"day": 7, "slots": 1})
    assert p2.status_code == 201
    assert p2.json()["plan"]["upgrades"] == []

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "2.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "2.1.0", "day": 0}).status_code == 201
    assert release(http, base_url, {
        "package": "app", "version": "1.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p3 = plan(http, base_url, {"day": 7, "slots": 1})
    assert p3.status_code == 201
    assert p3.json()["plan"]["upgrades"] == []

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {
        "package": "app", "version": "2.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.3.0", "day": 0}).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "app",
        "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
    ]}).status_code == 200
    p4 = plan(http, base_url, {"day": 7, "slots": 1})
    assert p4.status_code == 201
    assert p4.json()["plan"]["upgrades"] == []
    assert scan(http, base_url, "d1", {"day": 8, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"package": "libz", "version": "1.3.0"},
    ]}).status_code == 200
    p4b = plan(http, base_url, {"day": 9, "slots": 1})
    assert p4b.status_code == 201
    ups4b = p4b.json()["plan"]["upgrades"]
    assert len(ups4b) == 1
    assert ups4b[0]["deployment_id"] == "d1"
    assert ups4b[0]["ecosystem"] == "plain"
    assert ups4b[0]["package"] == "app"
    assert ups4b[0]["version"] == "2.0.0"

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.1.0", "day": 0}).status_code == 201
    assert release(http, base_url, {
        "package": "app", "version": "1.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert release(http, base_url, {"package": "app", "version": "1.1.0", "day": 0}).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.1.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p5 = plan(http, base_url, {"day": 7, "slots": 1})
    assert p5.status_code == 201
    ups5 = p5.json()["plan"]["upgrades"]
    assert len(ups5) == 1
    assert ups5[0]["deployment_id"] == "d1"
    assert ups5[0]["ecosystem"] == "plain"
    assert ups5[0]["package"] == "libz"
    assert ups5[0]["version"] == "1.1.0"

    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "libz", "version": "1.2.0", "day": 0}).status_code == 201
    assert release(http, base_url, {"package": "app", "version": "1.0.0", "day": 0}).status_code == 201
    assert release(http, base_url, {
        "package": "app", "version": "2.0.0", "day": 0,
        "requires": [{"package": "libz",
                      "range": {"introduced": "1.2.0", "fixed": "2.0.0"}}],
    }).status_code == 201
    assert advisory(http, base_url, {
        "advisory_id": "A1", "package": "app",
        "ranges": [{"introduced": "1.0.0", "fixed": "3.0.0"}],
        "severity": 50, "likelihood": 10, "day": 0}).status_code == 201
    assert scan(http, base_url, "d1", {"day": 1, "packages": [
        {"package": "app", "version": "1.0.0"},
        {"package": "libz", "version": "1.0.0"},
    ]}).status_code == 200
    p6 = plan(http, base_url, {"day": 7, "slots": 2})
    assert p6.status_code == 201
    ups6 = p6.json()["plan"]["upgrades"]
    assert {(u["deployment_id"], u["ecosystem"], u["package"], u["version"]) for u in ups6} == {
        ("d1", "plain", "app", "2.0.0"),
        ("d1", "plain", "libz", "1.2.0"),
    }
    assert len(ups6) == 2
