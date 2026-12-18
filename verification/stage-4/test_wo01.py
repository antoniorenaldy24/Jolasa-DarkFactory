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
    if body is None:
        headers["Content-Type"] = "application/json"
        kwargs = {"data": "null", "headers": headers}
    else:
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


def release(http, base_url, pkg, version, day=0, ecosystem=None, requires=None, key=None):
    body = {"package": pkg, "version": version, "day": day}
    if ecosystem is not None:
        body["ecosystem"] = ecosystem
    if requires is not None:
        body["requires"] = requires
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


def plan(http, base_url, day, slots, key=None):
    return post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots}, key=key)


def err_code(resp):
    return resp.json()["error"]["code"]


def adv_fields(adv, names):
    return {k: adv[k] for k in names}


def ranges_view(adv):
    return [(r["introduced"], r["fixed"]) for r in adv["ranges"]]


def dep_packages(resp):
    return [(p["ecosystem"], p["package"], p["version"])
            for p in resp.json()["deployment"]["packages"]]


@pytest.mark.req("REQ-09")
def test_req09_high_water_scan_allowance_and_idempotent_replay(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", day=0).status_code == 201

    assert scan(http, base_url, "d1", 10, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 24, [("plain", "libz", "1.0.0")]).status_code == 200
    ok_late = scan(http, base_url, "d1", 10, [("plain", "libz", "2.0.0")], key="s4-scan-ok")
    assert ok_late.status_code == 200
    ok_late_body = ok_late.json()
    too_low = scan(http, base_url, "d1", 9, [("plain", "libz", "1.0.0")])
    assert too_low.status_code == 409
    assert err_code(too_low) == "stale_time"
    dep = get(http, base_url, "/deployments/d1", "ops-1")
    assert dep_packages(dep) == [("plain", "libz", "1.0.0")]
    assert dep.json()["deployment"]["last_scan_day"] == 24

    assert change(http, base_url, "d1", {"day": 30, "criticality": 5}).status_code == 200
    assert scan(http, base_url, "d1", 16, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d1", 15, [("plain", "libz", "1.0.0")]).status_code == 409
    assert err_code(scan(http, base_url, "d1", 15, [])) == "stale_time"

    assert release(http, base_url, "late-pkg", "1.0.0", 29).status_code == 409
    assert err_code(release(http, base_url, "late-pkg", "1.0.0", 29)) == "stale_time"
    stale_amend = amend(http, base_url, "A1", {"day": 29, "severity": 60})
    assert stale_amend.status_code == 409
    assert err_code(stale_amend) == "stale_time"
    stale_withdraw = withdraw(http, base_url, "A1", {"day": 29})
    assert stale_withdraw.status_code == 409
    assert err_code(stale_withdraw) == "stale_time"
    stale_plan = plan(http, base_url, 29, 0)
    assert stale_plan.status_code == 409
    assert err_code(stale_plan) == "stale_time"
    stale_change = change(http, base_url, "d1", {"day": 29, "criticality": 1})
    assert stale_change.status_code == 409
    assert err_code(stale_change) == "stale_time"
    stale_accept = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                           "until": 40, "day": 29}, token="ops-1")
    assert stale_accept.status_code == 409
    assert err_code(stale_accept) == "stale_time"

    replay = scan(http, base_url, "d1", 10, [("plain", "libz", "2.0.0")], key="s4-scan-ok")
    assert replay.status_code == 200
    assert replay.json() == ok_late_body
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 30
    assert get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["criticality"] == 5
    assert withdraw(http, base_url, "A1", {"day": 30}).status_code == 200


@pytest.mark.req("REQ-20")
def test_req20_new_operation_role_matrix_and_cross_team_concealment(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    for aid in ["A1", "A2", "A3"]:
        assert advisory(http, base_url, aid, "libz", day=0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "libz", "1.0.0")]).status_code == 200

    for token in ["scan-1", "team-1", "team-2", "ops-1"]:
        denied = amend(http, base_url, "A1", {"day": 2, "severity": 60}, token=token)
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"
        denied_w = withdraw(http, base_url, "A1", {"day": 2}, token=token)
        assert denied_w.status_code == 403
        assert err_code(denied_w) == "forbidden"
        denied_f = exploit(http, base_url, "A1", {"day": 2}, token=token)
        assert denied_f.status_code == 403
        assert err_code(denied_f) == "forbidden"
    assert amend(http, base_url, "ghost", {"day": 2, "severity": 60},
                 token="team-1").status_code == 403
    assert withdraw(http, base_url, "ghost", {"day": 2}, token="ops-1").status_code == 403

    for token in ["feed-1", "scan-1"]:
        denied = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                         "until": 10, "day": 1}, token=token)
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"
    cross = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                    "until": 10, "day": 1}, token="team-2")
    assert cross.status_code == 404
    assert err_code(cross) == "not_found"
    cross2 = accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                     "until": 10, "day": 1}, token="team-1")
    assert cross2.status_code == 404
    assert err_code(cross2) == "not_found"

    adv = get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]
    assert adv["severity"] == 50
    assert adv["amended_day"] is None
    assert adv["withdrawn_day"] is None
    assert adv["exploited_day"] is None

    assert amend(http, base_url, "A1", {"day": 2, "severity": 60}).status_code == 200
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 10, "day": 2}, token="team-1").status_code == 201
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                   "until": 10, "day": 2}, token="ops-1").status_code == 201
    assert withdraw(http, base_url, "A3", {"day": 2}).status_code == 200
    assert exploit(http, base_url, "A2", {"day": 2}).status_code == 200
    assert get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]["severity"] == 60
    assert get(http, base_url, "/advisories/A3", "ops-1").json()["advisory"]["withdrawn_day"] == 2
    assert get(http, base_url, "/advisories/A2", "ops-1").json()["advisory"]["exploited_day"] == 2


@pytest.mark.req("REQ-26")
def test_req26_advisory_current_values_metadata_and_restart_durability(http, base_url, df_restart):
    assert reset(http, base_url, base_reset()).status_code == 204
    pub = advisory(http, base_url, "A1", "libz",
                   [{"introduced": "1.0.0", "fixed": "1.5.0"}], severity=50, day=2,
                   ecosystem="wren", likelihood=120)
    assert pub.status_code == 201
    adv = pub.json()["advisory"]
    want_pub = {
        "advisory_id": "A1", "ecosystem": "wren", "package": "libz",
        "severity": 50, "likelihood": 120, "published_day": 2,
        "exploited_day": None, "amended_day": None, "withdrawn_day": None,
    }
    assert adv_fields(adv, want_pub) == want_pub
    assert ranges_view(adv) == [("1.0.0", "1.5.0")]

    a1 = amend(http, base_url, "A1", {"day": 4, "ranges": [
        {"introduced": "1.0.0", "fixed": "2.0.0"}]})
    assert a1.status_code == 200
    adv1 = a1.json()["advisory"]
    want_amended = {**want_pub, "amended_day": 4}
    assert adv_fields(adv1, want_amended) == want_amended
    assert ranges_view(adv1) == [("1.0.0", "2.0.0")]
    assert adv1["severity"] == 50

    a2 = amend(http, base_url, "A1", {"day": 6, "severity": 80})
    assert a2.status_code == 200
    adv2 = a2.json()["advisory"]
    assert adv2["severity"] == 80
    assert ranges_view(adv2) == [("1.0.0", "2.0.0")]
    assert adv2["amended_day"] == 6
    assert adv2["withdrawn_day"] is None
    assert adv2["published_day"] == 2
    assert adv2["likelihood"] == 120

    a3 = amend(http, base_url, "A1", {"day": 7, "ranges": [
        {"introduced": "1.1.0", "fixed": None}], "severity": 95})
    assert a3.status_code == 200
    adv3 = a3.json()["advisory"]
    assert ranges_view(adv3) == [("1.1.0", None)]
    assert adv3["severity"] == 95
    assert adv3["amended_day"] == 7
    assert adv3["withdrawn_day"] is None

    fl = exploit(http, base_url, "A1", {"day": 9})
    assert fl.status_code == 200
    adv4 = fl.json()["advisory"]
    assert adv4["exploited_day"] == 9
    assert adv4["amended_day"] == 7
    assert adv4["withdrawn_day"] is None
    assert adv4["published_day"] == 2
    assert adv4["likelihood"] == 120
    assert adv4["severity"] == 95

    wd = withdraw(http, base_url, "A1", {"day": 12})
    assert wd.status_code == 200
    adv5 = wd.json()["advisory"]
    want_final = {
        "advisory_id": "A1", "ecosystem": "wren", "package": "libz",
        "severity": 95, "likelihood": 120, "published_day": 2,
        "exploited_day": 9, "amended_day": 7, "withdrawn_day": 12,
    }
    assert adv_fields(adv5, want_final) == want_final
    assert ranges_view(adv5) == [("1.1.0", None)]

    got = get(http, base_url, "/advisories/A1", "ops-1")
    assert got.status_code == 200
    assert adv_fields(got.json()["advisory"], want_final) == want_final
    assert ranges_view(got.json()["advisory"]) == [("1.1.0", None)]

    df_restart()
    after = get(http, base_url, "/advisories/A1", "ops-1")
    assert after.status_code == 200
    assert adv_fields(after.json()["advisory"], want_final) == want_final
    assert ranges_view(after.json()["advisory"]) == [("1.1.0", None)]


@pytest.mark.req("REQ-27")
def test_req27_exploited_since_validation_replay_and_exposure_flag(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", day=5).status_code == 201
    assert advisory(http, base_url, "A2", "libz", day=5).status_code == 201
    assert advisory(http, base_url, "A3", "libz", day=5).status_code == 201
    assert scan(http, base_url, "d1", 6, [("plain", "libz", "1.0.0")]).status_code == 200

    bads = [
        {"day": 6, "since": -1},
        {"day": 6, "since": 7},
        {"day": 6, "since": "5"},
        {"day": 6, "since": 5.5},
        {"day": 6, "since": True},
        {"day": 6, "since": None},
    ]
    for body in bads:
        bad = exploit(http, base_url, "A1", body)
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"
    assert get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]["exploited_day"] is None

    before = exploit(http, base_url, "A1", {"day": 6, "since": 4})
    assert before.status_code == 409
    assert err_code(before) == "before_publication"
    assert get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]["exploited_day"] is None

    key = "s4-exploit-" + uuid.uuid4().hex
    ok = exploit(http, base_url, "A1", {"day": 6, "since": 5}, key=key)
    assert ok.status_code == 200
    adv = ok.json()["advisory"]
    assert adv["advisory_id"] == "A1"
    assert adv["exploited_day"] == 5
    assert adv["published_day"] == 5
    ok_body = ok.json()
    assert exploit(http, base_url, "A1", {"day": 6, "since": 5}, key=key).json() == ok_body
    reuse = exploit(http, base_url, "A1", {"day": 6, "since": 5}, key=key)
    assert reuse.json() == ok_body
    diff = exploit(http, base_url, "A1", {"day": 6}, key=key)
    assert diff.status_code == 409
    assert err_code(diff) == "idempotency_key_reuse"
    dup = exploit(http, base_url, "A1", {"day": 6})
    assert dup.status_code == 409
    assert err_code(dup) == "already_exploited"

    omitted = exploit(http, base_url, "A2", {"day": 6})
    assert omitted.status_code == 200
    assert omitted.json()["advisory"]["exploited_day"] == 6

    rows = get(http, base_url, "/exposures", "ops-1")
    assert rows.status_code == 200
    by_key = {(e["deployment_id"], e["advisory_id"]): e for e in rows.json()["exposures"]}
    assert by_key[("d1", "A1")]["exploited"] is True
    assert by_key[("d1", "A2")]["exploited"] is True
    hist = get(http, base_url, "/exposures", "ops-1", params={"as_of": 6})
    assert hist.status_code == 200
    hist_by_key = {(e["deployment_id"], e["advisory_id"]): e
                   for e in hist.json()["exposures"]}
    assert hist_by_key[("d1", "A1")]["exploited"] is True
    assert hist_by_key[("d1", "A1")]["version"] == "1.0.0"

    assert withdraw(http, base_url, "A3", {"day": 6}).status_code == 200
    for body in [{"day": 6}, {"day": 6, "since": 5}]:
        denied = exploit(http, base_url, "A3", body)
        assert denied.status_code == 409
        assert err_code(denied) == "withdrawn"


@pytest.mark.req("REQ-28")
def test_req28_late_scans_intervals_highest_last_scan_day_and_validation(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0", "3.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert release(http, base_url, "alpha", "1.0.0", 0).status_code == 201

    assert scan(http, base_url, "d1", 20, [("plain", "libz", "1.0.0")]).status_code == 200
    late = scan(http, base_url, "d1", 10, [("plain", "libz", "2.0.0")])
    assert late.status_code == 200
    earlier = scan(http, base_url, "d1", 6, [("plain", "alpha", "1.0.0")], key="s4-early")
    assert earlier.status_code == 200
    earlier_body = earlier.json()

    cur = get(http, base_url, "/deployments/d1", "ops-1")
    assert cur.status_code == 200
    assert cur.json()["deployment"]["last_scan_day"] == 20
    assert dep_packages(cur) == [("plain", "libz", "1.0.0")]
    at6 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 6})
    assert at6.status_code == 200
    assert at6.json()["deployment"]["last_scan_day"] == 6
    assert dep_packages(at6) == [("plain", "alpha", "1.0.0")]
    at10 = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 10})
    assert at10.status_code == 200
    assert at10.json()["deployment"]["last_scan_day"] == 10
    assert dep_packages(at10) == [("plain", "libz", "2.0.0")]

    equal = scan(http, base_url, "d1", 10, [("plain", "libz", "3.0.0")])
    assert equal.status_code == 200
    at10b = get(http, base_url, "/deployments/d1", "ops-1", params={"as_of": 10})
    assert dep_packages(at10b) == [("plain", "libz", "3.0.0")]
    cur2 = get(http, base_url, "/deployments/d1", "ops-1")
    assert cur2.json()["deployment"]["last_scan_day"] == 20
    assert dep_packages(cur2) == [("plain", "libz", "1.0.0")]

    too_low = scan(http, base_url, "d1", 5, [("plain", "alpha", "1.0.0")])
    assert too_low.status_code == 409
    assert err_code(too_low) == "stale_time"
    assert dep_packages(get(http, base_url, "/deployments/d1", "ops-1",
                            params={"as_of": 6})) == [("plain", "alpha", "1.0.0")]

    dup = scan(http, base_url, "d1", 20, [("plain", "libz", "1.0.0"),
                                          ("plain", "libz", "1.0.0")])
    assert dup.status_code == 422
    assert err_code(dup) == "validation_failed"
    unknown = scan(http, base_url, "d1", 20, [("plain", "libz", "9.9.9")])
    assert unknown.status_code == 409
    assert err_code(unknown) == "unknown_release"
    for token in ["feed-1", "team-1", "ops-1"]:
        denied = post(http, base_url, "/deployments/d1/scans", token,
                      {"day": 20, "packages": []})
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"

    replay = scan(http, base_url, "d1", 6, [("plain", "alpha", "1.0.0")], key="s4-early")
    assert replay.status_code == 200
    assert replay.json() == earlier_body


@pytest.mark.req("REQ-41")
def test_req41_new_mutations_idempotency_keys_replays_rotation_stale_restart(
        http, base_url, df_restart):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "libz", "2.0.0", 0).status_code == 201
    for aid in ["A1", "A2", "A3"]:
        assert advisory(http, base_url, aid, "libz", day=0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "libz", "1.0.0")]).status_code == 200

    missing_calls = [
        ("/advisories/A1/amendments", "feed-1", {"day": 1, "severity": 60}),
        ("/advisories/A1/withdrawal", "feed-1", {"day": 1}),
        ("/acceptances", "team-1", {"deployment_id": "d1", "advisory_id": "A1",
                                    "until": 10, "day": 1}),
    ]
    for path, token, body in missing_calls:
        for key in [None, "", "x" * 201]:
            if key is None:
                r = post_no_key(http, base_url, path, token, body)
            else:
                r = post(http, base_url, path, token, body, key=key)
            assert r.status_code == 422
            assert err_code(r) == "validation_failed"

    k1 = "s4-amend-" + uuid.uuid4().hex
    am1 = amend(http, base_url, "A1", {"day": 2, "severity": 60}, key=k1)
    assert am1.status_code == 200
    am1_body = am1.json()
    am2 = amend(http, base_url, "A1", {"day": 2, "severity": 60}, key=k1)
    assert am2.status_code == 200
    assert am2.json() == am1_body
    am_reuse = amend(http, base_url, "A1", {"day": 2, "severity": 70}, key=k1)
    assert am_reuse.status_code == 409
    assert err_code(am_reuse) == "idempotency_key_reuse"
    am_path = withdraw(http, base_url, "A1", {"day": 2}, key=k1)
    assert am_path.status_code == 409
    assert err_code(am_path) == "idempotency_key_reuse"

    k2 = "s4-withdraw-" + uuid.uuid4().hex
    wd1 = withdraw(http, base_url, "A2", {"day": 2}, key=k2)
    assert wd1.status_code == 200
    wd1_body = wd1.json()
    assert withdraw(http, base_url, "A2", {"day": 2}, key=k2).json() == wd1_body
    wd_reuse = withdraw(http, base_url, "A2", {"day": 3}, key=k2)
    assert wd_reuse.status_code == 409
    assert err_code(wd_reuse) == "idempotency_key_reuse"

    k3 = "s4-accept-" + uuid.uuid4().hex
    ac1 = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                  "until": 10, "day": 2}, key=k3)
    assert ac1.status_code == 201
    ac1_body = ac1.json()
    ac2 = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                  "until": 10, "day": 2}, key=k3)
    assert ac2.status_code == 201
    assert ac2.json() == ac1_body
    ac_reuse = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                       "until": 11, "day": 2}, key=k3)
    assert ac_reuse.status_code == 409
    assert err_code(ac_reuse) == "idempotency_key_reuse"
    feed_cross = amend(http, base_url, "A3", {"day": 2, "severity": 55}, key=k3)
    assert feed_cross.status_code == 200
    feed_cross_body = feed_cross.json()
    feed_cross_replay = amend(http, base_url, "A3", {"day": 2, "severity": 55}, key=k3)
    assert feed_cross_replay.status_code == 200
    assert feed_cross_replay.json() == feed_cross_body
    feed_reuse = amend(http, base_url, "A3", {"day": 2, "severity": 56}, key=k3)
    assert feed_reuse.status_code == 409
    assert err_code(feed_reuse) == "idempotency_key_reuse"
    team_replay = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                          "until": 10, "day": 2}, token="team-1", key=k3)
    assert team_replay.status_code == 201
    assert team_replay.json() == ac1_body
    ops_cross = accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                        "until": 15, "day": 2}, token="ops-1", key=k3)
    assert ops_cross.status_code == 201

    assert amend(http, base_url, "A3", {"day": 2, "severity": 55}, key="a").status_code == 200
    assert accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                   "until": 10, "day": 2}, token="ops-1",
                  key="b" * 200).status_code == 201
    assert amend(http, base_url, "A3", {"day": 2, "severity": 56}, key="c" * 200).status_code == 200
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 12, "day": 2}, token="team-1",
                  key="f").status_code == 201
    assert advisory(http, base_url, "A4", "libz", day=2).status_code == 201
    assert withdraw(http, base_url, "A4", {"day": 2}, key="d" * 200).status_code == 200
    assert advisory(http, base_url, "A5", "libz", day=2).status_code == 201
    wd_short = withdraw(http, base_url, "A5", {"day": 2}, key="e")
    assert wd_short.status_code == 200
    wd_short_body = wd_short.json()
    wd_short_replay = withdraw(http, base_url, "A5", {"day": 2}, key="e")
    assert wd_short_replay.status_code == 200
    assert wd_short_replay.json() == wd_short_body

    ref_am_key = "s4-ref-am-" + uuid.uuid4().hex
    ref_am = amend(http, base_url, "A4", {"day": 2, "severity": 70}, key=ref_am_key)
    assert ref_am.status_code == 409
    assert err_code(ref_am) == "withdrawn"
    ref_am_body = ref_am.json()
    ref_am_replay = amend(http, base_url, "A4", {"day": 2, "severity": 70}, key=ref_am_key)
    assert ref_am_replay.status_code == 409
    assert ref_am_replay.json() == ref_am_body
    ref_am_reuse = amend(http, base_url, "A4", {"day": 2, "severity": 71}, key=ref_am_key)
    assert ref_am_reuse.status_code == 409
    assert err_code(ref_am_reuse) == "idempotency_key_reuse"

    ref_wd_key = "s4-ref-wd-" + uuid.uuid4().hex
    ref_wd = withdraw(http, base_url, "A4", {"day": 2}, key=ref_wd_key)
    assert ref_wd.status_code == 409
    assert err_code(ref_wd) == "withdrawn"
    ref_wd_body = ref_wd.json()
    ref_wd_replay = withdraw(http, base_url, "A4", {"day": 2}, key=ref_wd_key)
    assert ref_wd_replay.status_code == 409
    assert ref_wd_replay.json() == ref_wd_body
    ref_wd_reuse = withdraw(http, base_url, "A4", {"day": 3}, key=ref_wd_key)
    assert ref_wd_reuse.status_code == 409
    assert err_code(ref_wd_reuse) == "idempotency_key_reuse"

    ref_ac_key = "s4-ref-ac-" + uuid.uuid4().hex
    ref_ac = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                     "until": 10, "day": 2}, token="team-1",
                    key=ref_ac_key)
    assert ref_ac.status_code == 409
    assert err_code(ref_ac) == "not_exposed"
    ref_ac_body = ref_ac.json()
    ref_ac_replay = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                            "until": 10, "day": 2}, token="team-1",
                           key=ref_ac_key)
    assert ref_ac_replay.status_code == 409
    assert ref_ac_replay.json() == ref_ac_body
    ref_ac_reuse = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                           "until": 11, "day": 2}, token="team-1",
                          key=ref_ac_key)
    assert ref_ac_reuse.status_code == 409
    assert err_code(ref_ac_reuse) == "idempotency_key_reuse"

    assert change(http, base_url, "d1", {"day": 5, "criticality": 4}).status_code == 200
    reuse_after = amend(http, base_url, "A3", {"day": 5, "severity": 57}, key=k1)
    assert reuse_after.status_code == 409
    assert err_code(reuse_after) == "idempotency_key_reuse"
    stale = amend(http, base_url, "A3", {"day": 2, "severity": 58})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"
    replay_stale = amend(http, base_url, "A1", {"day": 2, "severity": 60}, key=k1)
    assert replay_stale.status_code == 200
    assert replay_stale.json() == am1_body
    replay_stale_wd = withdraw(http, base_url, "A2", {"day": 2}, key=k2)
    assert replay_stale_wd.status_code == 200
    assert replay_stale_wd.json() == wd1_body
    replay_stale_ac = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                              "until": 10, "day": 2}, token="team-1", key=k3)
    assert replay_stale_ac.status_code == 201
    assert replay_stale_ac.json() == ac1_body
    replay_stale_ref = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                               "until": 10, "day": 2}, token="team-1",
                              key=ref_ac_key)
    assert replay_stale_ref.status_code == 409
    assert replay_stale_ref.json() == ref_ac_body

    assert post(http, base_url, "/tokens", "ops-1",
                {"role": "feed", "token": "feed-rot", "day": 5}).status_code == 200
    rotated = amend(http, base_url, "A1", {"day": 2, "severity": 60}, token="feed-rot", key=k1)
    assert rotated.status_code == 200
    assert rotated.json() == am1_body
    rot_reuse = amend(http, base_url, "A1", {"day": 2, "severity": 61},
                      token="feed-rot", key=k1)
    assert rot_reuse.status_code == 409
    assert err_code(rot_reuse) == "idempotency_key_reuse"
    rot_wd = withdraw(http, base_url, "A2", {"day": 2}, token="feed-rot", key=k2)
    assert rot_wd.status_code == 200
    assert rot_wd.json() == wd1_body
    rot_cross = amend(http, base_url, "A3", {"day": 2, "severity": 55},
                      token="feed-rot", key=k3)
    assert rot_cross.status_code == 200
    assert rot_cross.json() == feed_cross_body
    rot_accept = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                         "until": 10, "day": 2}, token="team-1", key=k3)
    assert rot_accept.status_code == 201
    assert rot_accept.json() == ac1_body

    df_restart()
    after_am = amend(http, base_url, "A1", {"day": 2, "severity": 60}, token="feed-rot", key=k1)
    assert after_am.status_code == 200
    assert after_am.json() == am1_body
    after_wd = withdraw(http, base_url, "A2", {"day": 2}, token="feed-rot", key=k2)
    assert after_wd.status_code == 200
    assert after_wd.json() == wd1_body
    after_ac = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                       "until": 10, "day": 2}, token="team-1", key=k3)
    assert after_ac.status_code == 201
    assert after_ac.json() == ac1_body
    after_reuse = amend(http, base_url, "A1", {"day": 2, "severity": 62},
                        token="feed-rot", key=k1)
    assert after_reuse.status_code == 409
    assert err_code(after_reuse) == "idempotency_key_reuse"
    after_ref = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                        "until": 10, "day": 2}, token="team-1",
                       key=ref_ac_key)
    assert after_ref.status_code == 409
    assert after_ref.json() == ref_ac_body
    after_cross = amend(http, base_url, "A3", {"day": 2, "severity": 55},
                        token="feed-rot", key=k3)
    assert after_cross.status_code == 200
    assert after_cross.json() == feed_cross_body
    after_wd_short = withdraw(http, base_url, "A5", {"day": 2}, token="feed-rot", key="e")
    assert after_wd_short.status_code == 200
    assert after_wd_short.json() == wd_short_body


@pytest.mark.req("REQ-65")
def test_req65_amendments_validation_behavior_history_and_withdrawn(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "1.2.0", "1.5.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], severity=50, day=2).status_code == 201
    assert scan(http, base_url, "d1", 2, [("plain", "libz", "1.5.0")]).status_code == 200

    bads = [
        {"severity": 60},
        {"day": -1, "severity": 60},
        {"day": True, "severity": 60},
        {"day": 3},
        {"day": 3, "severity": None},
        {"day": 3, "severity": -1},
        {"day": 3, "severity": 101},
        {"day": 3, "severity": True},
        {"day": 3, "severity": "50"},
        {"day": 3, "ranges": []},
        {"day": 3, "ranges": [{"introduced": "1.0", "fixed": "2.0.0"}]},
        {"day": 3, "ranges": "nope"},
        {"day": 3, "severity": 60, "unknown": 1},
        None,
    ]
    for body in bads:
        bad = amend(http, base_url, "A1", body)
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"
    assert amend(http, base_url, "A1", {"day": 3, "severity": 60},
                 key="").status_code == 422
    for token in ["scan-1", "team-1", "ops-1"]:
        denied = amend(http, base_url, "A1", {"day": 3, "severity": 60}, token=token)
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"
    ghost = amend(http, base_url, "A404", {"day": 3, "severity": 60})
    assert ghost.status_code == 404
    assert err_code(ghost) == "not_found"
    unchanged = get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]
    assert unchanged["severity"] == 50
    assert unchanged["amended_day"] is None

    key = "s4-am-" + uuid.uuid4().hex
    r_ranges = amend(http, base_url, "A1", {"day": 5, "ranges": [
        {"introduced": "1.0.0", "fixed": "1.5.0"}]}, key=key)
    assert r_ranges.status_code == 200
    body1 = r_ranges.json()
    assert ranges_view(body1["advisory"]) == [("1.0.0", "1.5.0")]
    assert body1["advisory"]["severity"] == 50
    assert body1["advisory"]["amended_day"] == 5
    assert body1["advisory"]["withdrawn_day"] is None
    assert amend(http, base_url, "A1", {"day": 5, "ranges": [
        {"introduced": "1.0.0", "fixed": "1.5.0"}]}, key=key).json() == body1
    reuse = amend(http, base_url, "A1", {"day": 5, "severity": 70}, key=key)
    assert reuse.status_code == 409
    assert err_code(reuse) == "idempotency_key_reuse"

    r_sev = amend(http, base_url, "A1", {"day": 6, "severity": 85})
    assert r_sev.status_code == 200
    assert r_sev.json()["advisory"]["severity"] == 85
    assert ranges_view(r_sev.json()["advisory"]) == [("1.0.0", "1.5.0")]
    assert r_sev.json()["advisory"]["amended_day"] == 6
    stale = amend(http, base_url, "A1", {"day": 5, "severity": 70})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"
    assert get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]["severity"] == 85

    r_both = amend(http, base_url, "A1", {"day": 7, "ranges": [
        {"introduced": "1.0.0", "fixed": "2.0.0"}], "severity": 40})
    assert r_both.status_code == 200
    assert r_both.json()["advisory"]["severity"] == 40
    assert ranges_view(r_both.json()["advisory"]) == [("1.0.0", "2.0.0")]
    assert r_both.json()["advisory"]["amended_day"] == 7

    before = get(http, base_url, "/exposures", "ops-1", params={"as_of": 4})
    assert before.status_code == 200
    rows4 = {(e["deployment_id"], e["advisory_id"]): e for e in before.json()["exposures"]}
    assert ("d1", "A1") in rows4
    assert rows4[("d1", "A1")]["opened_day"] == 2
    closed = get(http, base_url, "/exposures", "ops-1", params={"as_of": 5})
    assert closed.status_code == 200
    assert ("d1", "A1") not in {(e["deployment_id"], e["advisory_id"])
                                for e in closed.json()["exposures"]}
    still = get(http, base_url, "/exposures", "ops-1", params={"as_of": 6})
    assert ("d1", "A1") not in {(e["deployment_id"], e["advisory_id"])
                                for e in still.json()["exposures"]}
    reopened = get(http, base_url, "/exposures", "ops-1", params={"as_of": 7})
    assert reopened.status_code == 200
    rows7 = {(e["deployment_id"], e["advisory_id"]): e for e in reopened.json()["exposures"]}
    assert ("d1", "A1") in rows7
    assert rows7[("d1", "A1")]["opened_day"] == 7
    cur = get(http, base_url, "/exposures", "ops-1")
    cur_rows = {(e["deployment_id"], e["advisory_id"]): e for e in cur.json()["exposures"]}
    assert cur_rows[("d1", "A1")]["opened_day"] == 7

    assert advisory(http, base_url, "A2", "libz", day=7).status_code == 201
    assert withdraw(http, base_url, "A2", {"day": 7}).status_code == 200
    wd_amend = amend(http, base_url, "A2", {"day": 7, "severity": 10})
    assert wd_amend.status_code == 409
    assert err_code(wd_amend) == "withdrawn"


@pytest.mark.req("REQ-66")
def test_req66_withdrawal_validation_membership_history_and_repeat(http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    for v in ["1.0.0", "2.0.0"]:
        assert release(http, base_url, "libz", v, 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz",
                    [{"introduced": "1.0.0", "fixed": "2.0.0"}], severity=50, day=2).status_code == 201
    assert scan(http, base_url, "d1", 2, [("plain", "libz", "1.0.0")]).status_code == 200

    bads = [
        {},
        {"x": 1},
        {"day": 3, "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}]},
        {"day": 3, "severity": 50},
        {"day": -1},
        {"day": True},
        {"day": "3"},
        {"day": 3, "unknown": 1},
        None,
    ]
    for body in bads:
        bad = withdraw(http, base_url, "A1", body)
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"
    assert withdraw(http, base_url, "A1", {"day": 3}, key="").status_code == 422
    for token in ["scan-1", "team-1", "ops-1"]:
        denied = withdraw(http, base_url, "A1", {"day": 3}, token=token)
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"
    ghost = withdraw(http, base_url, "A404", {"day": 3})
    assert ghost.status_code == 404
    assert err_code(ghost) == "not_found"
    before = get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]
    assert before["withdrawn_day"] is None

    key = "s4-wd-" + uuid.uuid4().hex
    wd = withdraw(http, base_url, "A1", {"day": 4}, key=key)
    assert wd.status_code == 200
    adv = wd.json()["advisory"]
    want = {
        "advisory_id": "A1", "package": "libz", "severity": 50,
        "published_day": 2, "amended_day": None, "withdrawn_day": 4,
        "exploited_day": None,
    }
    assert adv_fields(adv, want) == want
    assert ranges_view(adv) == [("1.0.0", "2.0.0")]
    replay = withdraw(http, base_url, "A1", {"day": 4}, key=key)
    assert replay.status_code == 200
    assert replay.json() == wd.json()

    hist = get(http, base_url, "/exposures", "ops-1", params={"as_of": 3})
    assert hist.status_code == 200
    rows3 = {(e["deployment_id"], e["advisory_id"]): e for e in hist.json()["exposures"]}
    assert ("d1", "A1") in rows3
    assert rows3[("d1", "A1")]["opened_day"] == 2
    assert rows3[("d1", "A1")]["fix_by"] == 92
    assert rows3[("d1", "A1")]["version"] == "1.0.0"
    after = get(http, base_url, "/exposures", "ops-1", params={"as_of": 4})
    assert after.status_code == 200
    assert ("d1", "A1") not in {(e["deployment_id"], e["advisory_id"])
                                for e in after.json()["exposures"]}
    cur = get(http, base_url, "/exposures", "ops-1")
    assert ("d1", "A1") not in {(e["deployment_id"], e["advisory_id"])
                                for e in cur.json()["exposures"]}
    repeat = withdraw(http, base_url, "A1", {"day": 4})
    assert repeat.status_code == 409
    assert err_code(repeat) == "withdrawn"

    assert advisory(http, base_url, "A2", "libz", day=4).status_code == 201
    same_day = withdraw(http, base_url, "A2", {"day": 4})
    assert same_day.status_code == 200
    assert same_day.json()["advisory"]["withdrawn_day"] == 4
    assert same_day.json()["advisory"]["amended_day"] is None
    hist4 = get(http, base_url, "/exposures", "ops-1", params={"as_of": 4})
    assert ("d1", "A2") not in {(e["deployment_id"], e["advisory_id"])
                                for e in hist4.json()["exposures"]}
    stale = withdraw(http, base_url, "A2", {"day": 3})
    assert stale.status_code == 409
    assert err_code(stale) == "stale_time"


@pytest.mark.req("REQ-68")
def test_req68_acceptance_creation_roles_validation_idempotency_and_restart(
        http, base_url, df_restart):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert release(http, base_url, "other", "1.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", day=0).status_code == 201
    assert advisory(http, base_url, "A2", "other", day=0).status_code == 201
    assert scan(http, base_url, "d1", 1, [("plain", "libz", "1.0.0")]).status_code == 200
    assert scan(http, base_url, "d2", 1, [("plain", "libz", "1.0.0")]).status_code == 200

    key = "s4-acc-" + uuid.uuid4().hex
    created = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                      "until": 40, "day": 1}, token="team-1", key=key)
    assert created.status_code == 201
    acc = created.json()["acceptance"]
    want = {"deployment_id": "d1", "advisory_id": "A1", "from": 1, "until": 40}
    assert {k: acc[k] for k in want} == want
    created_body = created.json()
    replay = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                     "until": 40, "day": 1}, token="team-1", key=key)
    assert replay.status_code == 201
    assert replay.json() == created_body
    reuse = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                    "until": 41, "day": 1}, token="team-1", key=key)
    assert reuse.status_code == 409
    assert err_code(reuse) == "idempotency_key_reuse"
    cross_path = post(http, base_url, "/freezes", "team-1",
                      {"deployment_id": "d1", "from": 5, "until": 10, "day": 1},
                      key=key)
    assert cross_path.status_code == 409
    assert err_code(cross_path) == "idempotency_key_reuse"

    k_ops = "h" * 200
    ops_created = accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                          "until": 30, "day": 2}, token="ops-1",
                         key=k_ops)
    assert ops_created.status_code == 201
    ops_acc = ops_created.json()["acceptance"]
    want_ops = {"deployment_id": "d2", "advisory_id": "A1", "from": 2, "until": 30}
    assert {k: ops_acc[k] for k in want_ops} == want_ops
    ops_body = ops_created.json()
    ops_replay = accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                         "until": 30, "day": 2}, token="ops-1",
                        key=k_ops)
    assert ops_replay.status_code == 201
    assert ops_replay.json() == ops_body
    ops_reuse = accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                        "until": 31, "day": 2}, token="ops-1",
                       key=k_ops)
    assert ops_reuse.status_code == 409
    assert err_code(ops_reuse) == "idempotency_key_reuse"

    k_feed = "s4-feed-" + uuid.uuid4().hex
    feed_amend = amend(http, base_url, "A1", {"day": 2, "severity": 55}, key=k_feed)
    assert feed_amend.status_code == 200
    feed_denied = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                          "until": 40, "day": 2}, token="feed-1",
                         key=key)
    assert feed_denied.status_code == 403
    assert err_code(feed_denied) == "forbidden"
    scan_denied = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                          "until": 40, "day": 2}, token="scan-1",
                         key=key)
    assert scan_denied.status_code == 403
    assert err_code(scan_denied) == "forbidden"
    own_key_denied = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                             "until": 40, "day": 2}, token="feed-1",
                            key=k_feed)
    assert own_key_denied.status_code == 403
    assert err_code(own_key_denied) == "forbidden"
    team_feed_key = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                            "until": 45, "day": 2}, token="team-1",
                           key=k_feed)
    assert team_feed_key.status_code == 201

    k_one = "g"
    boundary_one = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                           "until": 2, "day": 2}, token="team-1",
                          key=k_one)
    assert boundary_one.status_code == 201
    boundary_acc = boundary_one.json()["acceptance"]
    want_boundary = {"deployment_id": "d1", "advisory_id": "A1", "from": 2, "until": 2}
    assert {k: boundary_acc[k] for k in want_boundary} == want_boundary
    boundary_body = boundary_one.json()

    bads = [
        {"deployment_id": "d1", "advisory_id": "A1", "until": 1, "day": 2},
        {"deployment_id": "d1", "advisory_id": "A1", "until": 2, "day": 3},
        {"deployment_id": "d1", "advisory_id": "A1", "until": True, "day": 2},
        {"deployment_id": "d1", "advisory_id": "A1", "until": -1, "day": 2},
        {"deployment_id": "d1", "advisory_id": "A1", "until": "40", "day": 2},
        {"deployment_id": "d1", "advisory_id": "A1", "day": 2},
        {"deployment_id": "d1", "advisory_id": "A1", "until": 40},
        {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": True},
        {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": -1},
        {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 2,
         "unknown": 1},
        None,
    ]
    for body in bads:
        bad = accept(http, base_url, body, token="ops-1")
        assert bad.status_code == 422
        assert err_code(bad) == "validation_failed"
    malformed = http.post(base_url + "/acceptances", data="{not-json",
                          headers={**auth("ops-1"), **ikey(),
                                   "Content-Type": "application/json"})
    assert malformed.status_code == 422
    assert err_code(malformed) == "validation_failed"
    for token in ["feed-1", "scan-1"]:
        denied = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                         "until": 40, "day": 2}, token=token)
        assert denied.status_code == 403
        assert err_code(denied) == "forbidden"
    for token, dep in [("team-1", "d2"), ("team-2", "d1")]:
        hidden = accept(http, base_url, {"deployment_id": dep, "advisory_id": "A1",
                                         "until": 40, "day": 2}, token=token)
        assert hidden.status_code == 404
        assert err_code(hidden) == "not_found"
    hidden_used_key = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                              "until": 40, "day": 2}, token="team-2",
                             key=key)
    assert hidden_used_key.status_code == 404
    assert err_code(hidden_used_key) == "not_found"
    unknown_dep = accept(http, base_url, {"deployment_id": "ghost", "advisory_id": "A1",
                                          "until": 40, "day": 2}, token="ops-1")
    assert unknown_dep.status_code == 404
    assert err_code(unknown_dep) == "not_found"
    unknown_adv = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A999",
                                          "until": 40, "day": 2}, token="ops-1")
    assert unknown_adv.status_code == 409
    assert err_code(unknown_adv) == "not_exposed"
    not_exposed = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A2",
                                          "until": 40, "day": 2}, token="ops-1")
    assert not_exposed.status_code == 409
    assert err_code(not_exposed) == "not_exposed"
    missing_key = post_no_key(http, base_url, "/acceptances", "ops-1",
                              {"deployment_id": "d1", "advisory_id": "A1",
                               "until": 40, "day": 2})
    assert missing_key.status_code == 422
    assert err_code(missing_key) == "validation_failed"

    assert advisory(http, base_url, "A3", "libz", day=2).status_code == 201
    assert withdraw(http, base_url, "A3", {"day": 2}).status_code == 200
    withdrawn = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A3",
                                        "until": 40, "day": 2}, token="ops-1")
    assert withdrawn.status_code == 409
    assert err_code(withdrawn) == "not_exposed"

    df_restart()
    after = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                    "until": 40, "day": 1}, token="team-1", key=key)
    assert after.status_code == 201
    assert after.json() == created_body
    after_reuse = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                          "until": 42, "day": 1}, token="team-1", key=key)
    assert after_reuse.status_code == 409
    assert err_code(after_reuse) == "idempotency_key_reuse"
    after_ops = accept(http, base_url, {"deployment_id": "d2", "advisory_id": "A1",
                                        "until": 30, "day": 2}, token="ops-1",
                       key=k_ops)
    assert after_ops.status_code == 201
    assert after_ops.json() == ops_body
    after_boundary = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                             "until": 2, "day": 2}, token="team-1",
                            key=k_one)
    assert after_boundary.status_code == 201
    assert after_boundary.json() == boundary_body
    assert accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                   "until": 50, "day": 2}, token="ops-1").status_code == 201


@pytest.mark.req("REQ-16")
def test_req16_validation_order_scan_allowance_and_permission_before_key(
        http, base_url):
    assert reset(http, base_url, base_reset()).status_code == 204
    assert release(http, base_url, "libz", "1.0.0", 0).status_code == 201
    assert advisory(http, base_url, "A1", "libz", day=0).status_code == 201
    assert release(http, base_url, "tick", "1.0.0", 30).status_code == 201
    assert scan(http, base_url, "d1", 30, [("plain", "libz", "1.0.0")]).status_code == 200

    no_tok = post(http, base_url, "/deployments/GHOST/scans", None,
                  {"day": "bad"}, key="req16-no-token")
    assert no_tok.status_code == 401
    assert err_code(no_tok) == "unauthenticated"
    bad_tok = post(http, base_url, "/deployments/GHOST/scans", "bogus",
                   {"day": "bad"}, key="req16-bad-token")
    assert bad_tok.status_code == 401
    assert err_code(bad_tok) == "unauthenticated"

    feed_bad = post(http, base_url, "/deployments/GHOST/changes", "feed-1",
                    {"day": "bad"}, key="req16-feed-bad")
    assert feed_bad.status_code == 403
    assert err_code(feed_bad) == "forbidden"

    k_feed = "req16-feed-" + uuid.uuid4().hex
    feed_amend = amend(http, base_url, "A1", {"day": 30, "severity": 55}, key=k_feed)
    assert feed_amend.status_code == 200
    feed_amend_body = feed_amend.json()
    feed_permission_first = accept(http, base_url,
                                   {"deployment_id": "d1", "advisory_id": "A1",
                                    "until": 40, "day": 30},
                                   token="feed-1", key=k_feed)
    assert feed_permission_first.status_code == 403
    assert err_code(feed_permission_first) == "forbidden"

    k_scan = "req16-scan-" + uuid.uuid4().hex
    scan_ok = scan(http, base_url, "d2", 30, [("plain", "libz", "1.0.0")], key=k_scan)
    assert scan_ok.status_code == 200
    scan_permission_first = accept(http, base_url,
                                   {"deployment_id": "d1", "advisory_id": "A1",
                                    "until": 40, "day": 30},
                                   token="scan-1", key=k_scan)
    assert scan_permission_first.status_code == 403
    assert err_code(scan_permission_first) == "forbidden"

    k_used = "req16-acc-" + uuid.uuid4().hex
    created = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                      "until": 40, "day": 30}, token="team-1",
                     key=k_used)
    assert created.status_code == 201
    created_body = created.json()

    ghost_amend = amend(http, base_url, "GHOST", {"day": "bad"})
    assert ghost_amend.status_code == 404
    assert err_code(ghost_amend) == "not_found"
    ghost_withdraw = withdraw(http, base_url, "GHOST", {"day": "bad"})
    assert ghost_withdraw.status_code == 404
    assert err_code(ghost_withdraw) == "not_found"
    ghost_scan = post(http, base_url, "/deployments/GHOST/scans", "scan-1",
                      {"day": "bad"}, key="req16-ghost-scan")
    assert ghost_scan.status_code == 404
    assert err_code(ghost_scan) == "not_found"
    ghost_change = post(http, base_url, "/deployments/GHOST/changes", "ops-1",
                        {"day": "bad"}, key="req16-ghost-change")
    assert ghost_change.status_code == 404
    assert err_code(ghost_change) == "not_found"

    body_before_key = accept(http, base_url,
                             {"deployment_id": "d1", "advisory_id": "A1",
                              "until": 29, "day": 30}, token="team-1", key=k_used)
    assert body_before_key.status_code == 422
    assert err_code(body_before_key) == "validation_failed"
    amend_body_before_key = amend(http, base_url, "A1", {"day": 30}, key=k_feed)
    assert amend_body_before_key.status_code == 422
    assert err_code(amend_body_before_key) == "validation_failed"
    wd_body_before_key = withdraw(http, base_url, "A1", {"day": 30, "extra": 1},
                                  key=k_feed)
    assert wd_body_before_key.status_code == 422
    assert err_code(wd_body_before_key) == "validation_failed"

    assert release(http, base_url, "tick2", "1.0.0", 40).status_code == 201
    replay_stale = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                           "until": 40, "day": 30}, token="team-1",
                          key=k_used)
    assert replay_stale.status_code == 201
    assert replay_stale.json() == created_body
    reuse_stale = accept(http, base_url, {"deployment_id": "d1", "advisory_id": "A1",
                                          "until": 41, "day": 30}, token="team-1",
                         key=k_used)
    assert reuse_stale.status_code == 409
    assert err_code(reuse_stale) == "idempotency_key_reuse"
    replay_feed = amend(http, base_url, "A1", {"day": 30, "severity": 55}, key=k_feed)
    assert replay_feed.status_code == 200
    assert replay_feed.json() == feed_amend_body

    scan_stale_state = scan(http, base_url, "d1", 25,
                            [("plain", "libz", "9.9.9")])
    assert scan_stale_state.status_code == 409
    assert err_code(scan_stale_state) == "stale_time"
    scan_boundary_state = scan(http, base_url, "d1", 26,
                               [("plain", "libz", "9.9.9")])
    assert scan_boundary_state.status_code == 409
    assert err_code(scan_boundary_state) == "unknown_release"
    scan_current_state = scan(http, base_url, "d1", 40,
                              [("plain", "libz", "9.9.9")])
    assert scan_current_state.status_code == 409
    assert err_code(scan_current_state) == "unknown_release"

    assert advisory(http, base_url, "A2", "libz", day=40).status_code == 201
    assert withdraw(http, base_url, "A2", {"day": 40}).status_code == 200
    stale_vs_withdrawn = amend(http, base_url, "A2", {"day": 30, "severity": 60})
    assert stale_vs_withdrawn.status_code == 409
    assert err_code(stale_vs_withdrawn) == "stale_time"
    withdrawn_state = amend(http, base_url, "A2", {"day": 40, "severity": 60})
    assert withdrawn_state.status_code == 409
    assert err_code(withdrawn_state) == "withdrawn"

    k_ops = "req16-ops-" + uuid.uuid4().hex
    ops_change = change(http, base_url, "d1", {"day": 40, "criticality": 4}, key=k_ops)
    assert ops_change.status_code == 200
    ops_permission_first = post(http, base_url, "/releases", "ops-1",
                                {"package": "pnew", "version": "1.0.0", "day": 40},
                                key=k_ops)
    assert ops_permission_first.status_code == 403
    assert err_code(ops_permission_first) == "forbidden"
