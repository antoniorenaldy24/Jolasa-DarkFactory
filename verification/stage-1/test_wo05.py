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
    r = post(http, base_url, f"/deployments/{did}/scans", "scan-1",
             {"day": day, "packages": [{"package": p, "version": v} for p, v in pkgs]})
    assert r.status_code == 200
    return r


def plan(http, base_url, day, slots):
    r = post(http, base_url, "/plans", "ops-1", {"day": day, "slots": slots})
    assert r.status_code == 201
    return r.json()["plan"]


def summary(http, base_url):
    r = get(http, base_url, "/summary", "ops-1")
    assert r.status_code == 200
    return r.json()


@pytest.mark.req("REQ-38")
def test_req38_exposure_weight_boundaries(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d1", 0, [("libz", "1.0.0")])

    s = summary(http, base_url)
    assert s["day"] == 0
    assert s["open_exposures"] == 1
    assert s["risk"] == 3 * 50

    scan(http, base_url, "d1", 9, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 3 * 50
    post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 10})
    scan(http, base_url, "d1", 10, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 3 * 50 * 10
    scan(http, base_url, "d1", 90, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 3 * 50 * 10
    scan(http, base_url, "d1", 91, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 3 * 50 * 10 * 5

    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 100, 0)
    scan(http, base_url, "d1", 0, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 3 * 100
    scan(http, base_url, "d1", 7, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 3 * 100
    scan(http, base_url, "d1", 8, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 3 * 100 * 5

    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d1", 0, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 150
    ch = post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 20, "criticality": 5})
    assert ch.status_code == 200
    s = summary(http, base_url)
    assert s["day"] == 20
    assert s["risk"] == 5 * 50
    scan(http, base_url, "d1", 20, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 5 * 50
    scan(http, base_url, "d1", 21, [("libz", "1.0.0")])
    assert summary(http, base_url)["risk"] == 5 * 50


@pytest.mark.req("REQ-39")
def test_req39_summary_counts_and_risk_at_highest_day(http, base_url):
    setup(http, base_url)
    s = summary(http, base_url)
    assert s["day"] == 0
    assert s["open_exposures"] == 0
    assert s["overdue"] == 0
    assert s["exploited_open"] == 0
    assert s["risk"] == 0

    body = base_reset()
    body["deployments"] = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 2, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0]},
        {"deployment_id": "d3", "team_id": "t2", "criticality": 1, "windows": [0]},
    ]
    setup(http, base_url, body)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 100, 0)
    advisory(http, base_url, "A2", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0)
    scan(http, base_url, "d1", 1, [("libz", "1.0.0")])
    scan(http, base_url, "d2", 1, [("libz", "1.0.0")])
    scan(http, base_url, "d3", 1, [("libz", "2.0.0")])

    s = summary(http, base_url)
    assert s["day"] == 1
    assert s["open_exposures"] == 4
    assert s["overdue"] == 0
    assert s["exploited_open"] == 0
    assert s["risk"] == 2 * 100 + 2 * 50 + 5 * 100 + 5 * 50

    flag = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 2})
    assert flag.status_code == 200
    s = summary(http, base_url)
    assert s["day"] == 2
    assert s["open_exposures"] == 4
    assert s["overdue"] == 0
    assert s["exploited_open"] == 2
    assert s["risk"] == 2 * 100 * 10 + 2 * 50 + 5 * 100 * 10 + 5 * 50

    scan(http, base_url, "d1", 8, [("libz", "1.0.0")])
    s = summary(http, base_url)
    assert s["day"] == 8
    assert s["overdue"] == 0
    assert s["exploited_open"] == 2
    assert s["risk"] == 2 * 100 * 10 + 2 * 50 + 5 * 100 * 10 + 5 * 50

    scan(http, base_url, "d1", 9, [("libz", "1.0.0")])
    s = summary(http, base_url)
    assert s["day"] == 9
    assert s["open_exposures"] == 4
    assert s["overdue"] == 2
    assert s["exploited_open"] == 2
    assert s["risk"] == 2 * 100 * 10 * 5 + 2 * 50 + 5 * 100 * 10 * 5 + 5 * 50

    scan(http, base_url, "d1", 91, [("libz", "1.0.0")])
    s = summary(http, base_url)
    assert s["day"] == 91
    assert s["open_exposures"] == 4
    assert s["overdue"] == 2
    assert s["exploited_open"] == 2
    assert s["risk"] == 2 * 100 * 10 * 5 + 2 * 50 + 5 * 100 * 10 * 5 + 5 * 50

    ch = post(http, base_url, "/deployments/d1/changes", "ops-1", {"day": 100, "criticality": 5})
    assert ch.status_code == 200
    s = summary(http, base_url)
    assert s["day"] == 100
    assert s["open_exposures"] == 4
    assert s["overdue"] == 4
    assert s["exploited_open"] == 2
    assert s["risk"] == 5 * 100 * 10 * 5 + 5 * 50 * 5 + 5 * 100 * 10 * 5 + 5 * 50 * 5


@pytest.mark.req("REQ-40")
def test_req40_quarter_loss_sums_post_plan_daily_weights(http, base_url):
    setup(http, base_url)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 100, 0)
    scan(http, base_url, "d1", 0, [("libz", "1.0.0")])
    scan(http, base_url, "d2", 0, [("libz", "1.0.0")])

    p0 = plan(http, base_url, 0, 1)
    assert len(p0["upgrades"]) == 1
    assert p0["upgrades"][0]["deployment_id"] == "d1"
    assert p0["upgrades"][0]["package"] == "libz"
    assert p0["upgrades"][0]["version"] == "2.0.0"
    scan(http, base_url, "d1", 0, [("libz", "2.0.0")])
    daily = []
    s = summary(http, base_url)
    assert s["day"] == 0
    daily.append(s["risk"])
    assert daily[0] == 2 * 100

    for day in [1, 2, 3]:
        p = plan(http, base_url, day, 1)
        applied = {u["deployment_id"]: u for u in p["upgrades"]}
        if "d2" in applied:
            assert applied["d2"]["version"] == "2.0.0"
            scan(http, base_url, "d2", day, [("libz", "2.0.0")])
        scan(http, base_url, "d1", day, [("libz", "2.0.0")])
        s = summary(http, base_url)
        assert s["day"] == day
        daily.append(s["risk"])
    assert daily == [200, 0, 0, 0]
    loss = sum(daily)
    expected_loss = sum(
        0 if d >= 1 else 2 * 100 for d in range(4)
    )
    assert loss == expected_loss
    assert loss == 200

    setup(http, base_url)
    body = base_reset()
    body["deployments"] = [{"deployment_id": "d1", "team_id": "t1", "criticality": 1, "windows": [0]}]
    setup(http, base_url, body)
    release(http, base_url, "libz", "1.0.0", 0)
    release(http, base_url, "libz", "2.0.0", 0)
    advisory(http, base_url, "A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 100, 0)
    scan(http, base_url, "d1", 0, [("libz", "1.0.0")])

    independent = []
    for day in (0, 1):
        p = plan(http, base_url, day, 0)
        assert p["upgrades"] == []
        scan(http, base_url, "d1", day, [("libz", "1.0.0")])
        s = summary(http, base_url)
        assert s["day"] == day
        assert s["risk"] == 1 * 100
        independent.append(s["risk"])

    flag = post(http, base_url, "/advisories/A1/exploited", "feed-1", {"day": 2})
    assert flag.status_code == 200
    for day in range(2, 11):
        p = plan(http, base_url, day, 0)
        assert p["upgrades"] == []
        scan(http, base_url, "d1", day, [("libz", "1.0.0")])
        s = summary(http, base_url)
        assert s["day"] == day
        expected = 1 * 100 * 10 * (5 if day > 7 else 1)
        assert s["risk"] == expected
        independent.append(s["risk"])
    assert sum(independent) == 2 * 100 + 6 * 1000 + 3 * 5000
    assert sum(independent) == 21200
