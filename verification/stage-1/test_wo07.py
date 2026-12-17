import copy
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
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [0, 1, 2]},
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


def export_doc(http, base_url):
    r = http.get(base_url + "/_test/export", timeout=10)
    assert r.status_code == 200
    return r.json()


def do_import(http, base_url, doc):
    return http.post(base_url + "/_test/import", json=doc, timeout=10)


@pytest.mark.req("REQ-44")
def test_req44_export_import_roundtrip_and_foreign_rejection(http, base_url):
    setup(http, base_url)
    assert post(http, base_url, "/releases", "feed-1",
                {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 201
    assert post(http, base_url, "/releases", "feed-1",
                {"package": "libz", "version": "2.0.0", "day": 0}).status_code == 201
    assert post(http, base_url, "/releases", "feed-1",
                {"package": "other", "version": "1.0.0", "day": 0}).status_code == 201
    k1 = "k1-" + uuid.uuid4().hex
    r_idem = post(http, base_url, "/releases", "feed-1",
                  {"package": "p-idem", "version": "1.0.0", "day": 0}, key=k1)
    assert r_idem.status_code == 201
    r_idem_body = r_idem.json()
    k2 = "k2-" + uuid.uuid4().hex
    r_ref = post(http, base_url, "/releases", "feed-1",
                 {"package": "libz", "version": "1.0.0", "day": 0}, key=k2)
    assert r_ref.status_code == 409
    assert err_code(r_ref) == "already_released"
    r_ref_body = r_ref.json()
    assert post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 80, "likelihood": 10, "day": 0}).status_code == 201
    assert post(http, base_url, "/advisories", "feed-1", {
        "advisory_id": "A2", "package": "other",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 40, "likelihood": 10, "day": 0}).status_code == 201
    assert post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 0, "packages": [{"package": "libz", "version": "1.0.0"},
                               {"package": "other", "version": "1.0.0"}]}).status_code == 200
    assert post(http, base_url, "/deployments/d2/scans", "scan-1", {
        "day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}).status_code == 200

    k5 = "k5-" + uuid.uuid4().hex
    r_expl = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 1}, key=k5)
    assert r_expl.status_code == 200
    r_expl_body = r_expl.json()
    k4 = "k4-" + uuid.uuid4().hex
    r_chg = post(http, base_url, "/deployments/d1/changes", "ops-1",
                 {"day": 1, "criticality": 5}, key=k4)
    assert r_chg.status_code == 200
    r_chg_body = r_chg.json()
    k7 = "k7-" + uuid.uuid4().hex
    r_tok = post(http, base_url, "/tokens", "ops-1",
                 {"role": "feed", "token": "feed-n", "day": 1}, key=k7)
    assert r_tok.status_code == 200
    r_tok_body = r_tok.json()
    assert post(http, base_url, "/tokens", "ops-1",
                {"role": "scanner", "token": "scan-n", "day": 1}).status_code == 200

    k3 = "k3-" + uuid.uuid4().hex
    r_plan = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5}, key=k3)
    assert r_plan.status_code == 201
    r_plan_body = r_plan.json()
    k6 = "k6-" + uuid.uuid4().hex
    scan_body = {"day": 2, "packages": [{"package": "libz", "version": "2.0.0"},
                                        {"package": "other", "version": "1.0.0"}]}
    r_scan = post(http, base_url, "/deployments/d1/scans", "scan-n", scan_body, key=k6)
    assert r_scan.status_code == 200
    r_scan_body = r_scan.json()

    src_exp = get(http, base_url, "/exposures", "ops-1").json()
    src_sum = get(http, base_url, "/summary", "ops-1").json()
    src_d1 = get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]
    src_d1_team = get(http, base_url, "/deployments/d1", "team-1").json()["deployment"]
    src_a1 = get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"]
    assert src_sum["day"] == 2

    doc = export_doc(http, base_url)
    assert isinstance(doc, (dict, list))
    assert doc
    doc_copy = copy.deepcopy(doc)

    other = {
        "teams": [{"team_id": "zt", "token": "z-team"}],
        "deployments": [{"deployment_id": "zd", "team_id": "zt", "criticality": 2, "windows": [0]}],
        "feed_token": "z-feed", "scanner_token": "z-scan", "ops_token": "z-ops",
    }
    setup(http, base_url, other)
    assert post(http, base_url, "/releases", "z-feed",
                {"package": "zpkg", "version": "1.0.0", "day": 0}).status_code == 201
    assert post(http, base_url, "/deployments/zd/scans", "z-scan",
                {"day": 0, "packages": [{"package": "zpkg", "version": "1.0.0"}]}).status_code == 200
    assert get(http, base_url, "/summary", "z-ops").json()["open_exposures"] == 0
    assert get(http, base_url, "/summary", "ops-1").status_code == 401

    imp = do_import(http, base_url, doc_copy)
    assert imp.status_code == 204

    assert get(http, base_url, "/summary", "z-ops").status_code == 401
    assert get(http, base_url, "/deployments/zd", "z-team").status_code == 401
    assert get(http, base_url, "/summary", "ops-1").json() == src_sum
    assert get(http, base_url, "/exposures", "ops-1").json() == src_exp
    assert get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"] == src_d1
    assert get(http, base_url, "/deployments/d1", "team-1").json()["deployment"] == src_d1_team
    assert get(http, base_url, "/advisories/A1", "ops-1").json()["advisory"] == src_a1
    assert get(http, base_url, "/advisories/A2", "ops-1").status_code == 200
    assert get(http, base_url, "/deployments/d2", "team-2").status_code == 200
    assert get(http, base_url, "/deployments/d1", "feed-1").status_code == 401
    assert get(http, base_url, "/deployments/d1", "feed-n").status_code == 403
    assert get(http, base_url, "/deployments/d1", "scan-1").status_code == 401
    assert get(http, base_url, "/deployments/d1", "scan-n").status_code == 403

    dup = post(http, base_url, "/releases", "feed-n",
               {"package": "libz", "version": "1.0.0", "day": 2})
    assert dup.status_code == 409
    assert err_code(dup) == "already_released"
    dup2 = post(http, base_url, "/advisories", "feed-n", {
        "advisory_id": "A1", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 80, "likelihood": 10, "day": 2})
    assert dup2.status_code == 409
    assert err_code(dup2) == "already_exists"
    assert post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5}).status_code == 409
    assert err_code(post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5})) == "already_planned"
    stale_plan = post(http, base_url, "/plans", "ops-1", {"day": 1, "slots": 5})
    assert stale_plan.status_code == 409
    assert err_code(stale_plan) == "stale_time"

    r = post(http, base_url, "/releases", "feed-n",
             {"package": "p-idem", "version": "1.0.0", "day": 0}, key=k1)
    assert r.status_code == 201
    assert r.json() == r_idem_body
    r = post(http, base_url, "/releases", "feed-n",
             {"package": "libz", "version": "1.0.0", "day": 0}, key=k2)
    assert r.status_code == 409
    assert r.json() == r_ref_body
    r = post(http, base_url, "/plans", "ops-1", {"day": 2, "slots": 5}, key=k3)
    assert r.status_code == 201
    assert r.json() == r_plan_body
    r = post(http, base_url, "/deployments/d1/changes", "ops-1",
             {"day": 1, "criticality": 5}, key=k4)
    assert r.status_code == 200
    assert r.json() == r_chg_body
    r = post(http, base_url, "/advisories/A1/exploited", "feed-n", {"day": 1}, key=k5)
    assert r.status_code == 200
    assert r.json() == r_expl_body
    r = post(http, base_url, "/deployments/d1/scans", "scan-n", scan_body, key=k6)
    assert r.status_code == 200
    assert r.json() == r_scan_body
    r = post(http, base_url, "/tokens", "ops-1",
             {"role": "feed", "token": "feed-n", "day": 1}, key=k7)
    assert r.status_code == 200
    assert r.json() == r_tok_body

    state_before_bad = {
        "summary": get(http, base_url, "/summary", "ops-1").json(),
        "exposures": get(http, base_url, "/exposures", "ops-1").json(),
        "d1": get(http, base_url, "/deployments/d1", "ops-1").json(),
    }
    foreign_docs = [
        {},
        {"foo": "bar"},
        [],
        [1, 2, 3],
        "hello",
        123,
        None,
        {"teams": "nope"},
        {"version": 1},
        {"teams": [], "deployments": [], "feed_token": "a", "scanner_token": "b", "ops_token": "c"},
    ]
    if isinstance(doc, dict) and doc:
        removed = copy.deepcopy(doc)
        removed.pop(next(iter(removed)))
        foreign_docs.append(removed)
        extra = copy.deepcopy(doc)
        extra["unexpected_field_xyz"] = True
        foreign_docs.append(extra)
    for bad in foreign_docs:
        r = do_import(http, base_url, bad)
        assert r.status_code == 422, repr(bad)[:80]
        assert err_code(r) == "validation_failed"

    raw = http.post(base_url + "/_test/import", data="{not json",
                    headers={"Content-Type": "application/json"}, timeout=10)
    assert raw.status_code == 422
    assert err_code(raw) == "validation_failed"

    assert get(http, base_url, "/summary", "ops-1").json() == state_before_bad["summary"]
    assert get(http, base_url, "/exposures", "ops-1").json() == state_before_bad["exposures"]
    assert get(http, base_url, "/deployments/d1", "ops-1").json() == state_before_bad["d1"]
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 2

    r = post(http, base_url, "/releases", "feed-n",
             {"package": "newpkg", "version": "1.0.0", "day": 3})
    assert r.status_code == 201
    assert post(http, base_url, "/deployments/d1/scans", "scan-n", {
        "day": 3, "packages": [{"package": "libz", "version": "2.0.0"},
                               {"package": "other", "version": "1.0.0"},
                               {"package": "newpkg", "version": "1.0.0"}]}).status_code == 200
    p3 = post(http, base_url, "/plans", "ops-1", {"day": 3, "slots": 5})
    assert p3.status_code == 201
    assert get(http, base_url, "/summary", "ops-1").json()["day"] == 3
    assert get(http, base_url, "/deployments/d1", "ops-1").json()["deployment"]["last_scan_day"] == 3
