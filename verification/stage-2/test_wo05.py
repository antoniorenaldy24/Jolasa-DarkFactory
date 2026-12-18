import time
import uuid

import pytest


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def post(http, base_url, path, token, body, timeout=None):
    headers = auth(token)
    headers["Idempotency-Key"] = "k-" + uuid.uuid4().hex
    kwargs = {"json": body, "headers": headers}
    if timeout is not None:
        kwargs["timeout"] = timeout
    return http.post(base_url + path, **kwargs)


def get(http, base_url, path, token, params=None):
    return http.get(base_url + path, headers=auth(token), params=params)


def build_fleet(http, base_url):
    r = http.post(base_url + "/_test/reset", json={
        "teams": [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
             "windows": [0, 1, 2, 3, 4, 5, 6]},
        ],
        "feed_token": "feed-1", "scanner_token": "scan-1", "ops_token": "ops-1",
    }, timeout=10)
    assert r.status_code == 204

    for eco, pkg, versions in [
        ("wren", "libw", ["1.0.0", "2.0.0"]),
        ("heron", "libh", ["1.0", "2.0"]),
        ("crane", "libc", ["1.0", "2.0"]),
        ("plain", "libp", ["1.0.0", "2.0.0"]),
    ]:
        for v in versions:
            r = post(http, base_url, "/releases", "feed-1",
                     {"ecosystem": eco, "package": pkg, "version": v, "day": 0})
            assert r.status_code == 201

    for i in range(55):
        r = post(http, base_url, "/advisories", "feed-1", {
            "ecosystem": "wren", "advisory_id": f"AW{i:03d}", "package": "libw",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 100 if i < 30 else 10, "likelihood": 10, "day": 0,
        })
        assert r.status_code == 201
    for eco, pkg, aid, v0, v1 in [
        ("heron", "libh", "AH1", "1.0", "2.0"),
        ("heron", "libh", "AH2", "1.0", "2.0"),
        ("crane", "libc", "AC1", "1.0", "2.0"),
        ("plain", "libp", "AP1", "1.0.0", "2.0.0"),
    ]:
        r = post(http, base_url, "/advisories", "feed-1", {
            "ecosystem": eco, "advisory_id": aid, "package": pkg,
            "ranges": [{"introduced": v0, "fixed": v1}],
            "severity": 50, "likelihood": 10, "day": 0,
        })
        assert r.status_code == 201

    r = post(http, base_url, "/deployments/d1/scans", "scan-1", {
        "day": 1, "packages": [
            {"ecosystem": "wren", "package": "libw", "version": "1.0.0"},
            {"ecosystem": "heron", "package": "libh", "version": "1.0"},
            {"ecosystem": "crane", "package": "libc", "version": "1.0"},
            {"ecosystem": "plain", "package": "libp", "version": "1.0.0"},
        ]})
    assert r.status_code == 200
    r = post(http, base_url, "/deployments/d2/scans", "scan-1", {
        "day": 1, "packages": [{"ecosystem": "heron", "package": "libh", "version": "1.0"}]})
    assert r.status_code == 200

    r = post(http, base_url, "/releases", "feed-1",
             {"ecosystem": "plain", "package": "daymove", "version": "1.0.0", "day": 20})
    assert r.status_code == 201
    for aid in ("AW000", "AW005", "AW030", "AW035"):
        r = post(http, base_url, f"/advisories/{aid}/exploited", "feed-1", {"day": 20})
        assert r.status_code == 200


def wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            if predicate():
                return True
        except Exception as exc:
            last = exc
        time.sleep(0.1)
    if last is not None:
        raise AssertionError(f"condition not met: {last!r}")
    raise AssertionError("condition not met before timeout")


def fleet_visible(page):
    return page.locator('[data-testid^="summary-"]:visible').count() > 0


def no_fleet_visible(page):
    return (page.locator('[data-testid^="summary-"]:visible').count() == 0
            and page.locator('[data-testid^="exposure-"]:visible').count() == 0)


def open_dashboard(page, base_url, token="ops-1"):
    page.goto(base_url + "/dashboard")
    if token is not None:
        page.locator('[data-testid="dashboard-token"]').fill(token)
    page.locator('[data-testid="dashboard-open"]').click()


def wait_open(page):
    wait_for(lambda: fleet_visible(page))
    wait_for(lambda: page.locator('[data-testid="summary-day"]').inner_text().strip().isdigit())


def read_rows(page):
    return page.evaluate("""() => {
        const box = document.querySelector('[data-testid="exposures"]');
        if (!box) return null;
        return Array.from(box.children).map(row => {
            const fields = {};
            for (const el of row.querySelectorAll('[data-testid]')) {
                fields[el.getAttribute('data-testid')] = el.textContent.trim();
            }
            return {id: row.getAttribute('data-testid'), fields: fields};
        });
    }""")


def expected_rows(api_rows):
    out = []
    for e in api_rows:
        base = f"exposure-{e['deployment_id']}/{e['advisory_id']}"
        state = "exploited" if e["exploited"] else ("overdue" if e["overdue"] else "open")
        out.append({
            "id": base,
            "package": f"{e['ecosystem']} {e['package']}",
            "version": e["version"],
            "due": str(e["fix_by"]),
            "state": state,
        })
    return out


def rows_match(page, api_rows, limit=50):
    expected = expected_rows(api_rows[:limit])
    got = read_rows(page)
    if got is None or len(got) != len(expected):
        return False
    if [g["id"] for g in got] != [e["id"] for e in expected]:
        return False
    for g, e in zip(got, expected):
        fields = g["fields"]
        if fields.get(g["id"] + "-package") != e["package"]:
            return False
        if fields.get(g["id"] + "-version") != e["version"]:
            return False
        if fields.get(g["id"] + "-due") != e["due"]:
            return False
        if fields.get(g["id"] + "-state") != e["state"]:
            return False
    return True


def check_rows(page, api_rows, limit=50):
    expected = expected_rows(api_rows[:limit])
    wait_for(lambda: rows_match(page, api_rows, limit))
    got = read_rows(page)
    assert len(got) == len(expected)
    assert [g["id"] for g in got] == [e["id"] for e in expected]
    for g, e in zip(got, expected):
        fields = g["fields"]
        assert fields.get(g["id"] + "-package") == e["package"]
        assert fields.get(g["id"] + "-version") == e["version"]
        assert fields.get(g["id"] + "-due") == e["due"]
        assert fields.get(g["id"] + "-state") == e["state"]


@pytest.mark.req("REQ-58")
def test_req58_dashboard_served_without_token_same_host_and_testids(http, base_url, page):
    build_fleet(http, base_url)
    requests = []
    page.on("request", lambda req: requests.append(req.url))
    r = http.get(base_url + "/dashboard")
    assert r.status_code == 200
    ctype = r.headers.get("content-type", "")
    assert "html" in ctype.lower()

    page.goto(base_url + "/dashboard")
    for tid in ("dashboard-token", "dashboard-open", "dashboard-refresh", "exposures-ecosystem"):
        assert page.locator(f'[data-testid="{tid}"]').count() >= 1, tid
    token_input = page.locator('[data-testid="dashboard-token"]').first
    assert token_input.evaluate("el => el.tagName") == "INPUT"
    assert token_input.evaluate("el => el.type") == "text"
    assert page.locator('[data-testid="dashboard-open"]').first.evaluate("el => el.tagName") == "BUTTON"
    assert page.locator('[data-testid="dashboard-refresh"]').first.evaluate("el => el.tagName") == "BUTTON"
    assert page.locator('[data-testid="exposures-ecosystem"]').first.evaluate("el => el.tagName") == "SELECT"
    assert page.locator('[data-testid="exposures"]').count() >= 1
    token_input.fill("ops-1")
    page.locator('[data-testid="dashboard-open"]').click()
    wait_open(page)
    assert requests, "expected page requests"
    for url in requests:
        assert url.startswith(base_url + "/") or url == base_url, url


@pytest.mark.req("REQ-63")
def test_req63_no_fleet_visible_before_successful_open(http, base_url, page):
    build_fleet(http, base_url)
    page.goto(base_url + "/dashboard")
    page.wait_for_timeout(400)
    assert no_fleet_visible(page)
    assert not page.locator('[data-testid="dashboard-error"]').is_visible()
    page.locator('[data-testid="dashboard-token"]').fill("team-1")
    page.locator('[data-testid="dashboard-open"]').click()
    wait_for(lambda: page.locator('[data-testid="dashboard-error"]').is_visible())
    page.wait_for_timeout(400)
    assert no_fleet_visible(page)


@pytest.mark.req("REQ-59")
def test_req59_open_error_visibility_and_refresh_retains_token_and_filter(http, base_url, page):
    build_fleet(http, base_url)
    page.goto(base_url + "/dashboard")
    page.locator('[data-testid="dashboard-open"]').click()
    wait_for(lambda: page.locator('[data-testid="dashboard-error"]').is_visible())
    assert page.locator('[data-testid="dashboard-error"]').inner_text().strip() != ""
    assert no_fleet_visible(page)

    page.locator('[data-testid="dashboard-token"]').fill("scan-1")
    page.locator('[data-testid="dashboard-open"]').click()
    wait_for(lambda: page.locator('[data-testid="dashboard-error"]').is_visible())
    assert page.locator('[data-testid="dashboard-error"]').inner_text().strip() != ""
    assert no_fleet_visible(page)

    page.locator('[data-testid="dashboard-token"]').fill("ops-1")
    page.locator('[data-testid="dashboard-open"]').click()
    wait_open(page)
    wait_for(lambda: not page.locator('[data-testid="dashboard-error"]').is_visible())
    assert page.locator('[data-testid="dashboard-token"]').input_value() == "ops-1"

    page.select_option('[data-testid="exposures-ecosystem"]', "heron")
    heron = get(http, base_url, "/exposures", "ops-1", {"ecosystem": "heron"}).json()["exposures"]
    check_rows(page, heron)
    summary_before = get(http, base_url, "/summary", "ops-1").json()

    r = post(http, base_url, "/advisories/AH1/exploited", "feed-1", {"day": 20})
    assert r.status_code == 200
    heron_after = get(http, base_url, "/exposures", "ops-1", {"ecosystem": "heron"}).json()["exposures"]
    summary_after = get(http, base_url, "/summary", "ops-1").json()
    assert summary_after["exploited_open"] > summary_before["exploited_open"]
    assert any(e["advisory_id"] == "AH1" and e["exploited"] for e in heron_after)
    assert [e["exploited"] for e in heron_after] != [e["exploited"] for e in heron]

    page.locator('[data-testid="dashboard-refresh"]').click()
    wait_open(page)
    wait_for(lambda: rows_match(page, heron_after))
    assert page.locator('[data-testid="dashboard-token"]').input_value() == "ops-1"
    assert page.locator('[data-testid="exposures-ecosystem"]').input_value() == "heron"
    check_rows(page, heron_after)
    assert not page.locator('[data-testid="dashboard-error"]').is_visible()
    assert page.locator('[data-testid="summary-exploited-open"]').inner_text().strip() == str(
        summary_after["exploited_open"])

    page.locator('[data-testid="dashboard-token"]').fill("team-1")
    page.locator('[data-testid="dashboard-refresh"]').click()
    wait_for(lambda: page.locator('[data-testid="dashboard-error"]').is_visible())
    assert no_fleet_visible(page)


@pytest.mark.req("REQ-60")
def test_req60_summary_fields_match_api_as_plain_decimals(http, base_url, page):
    build_fleet(http, base_url)
    summary = get(http, base_url, "/summary", "ops-1").json()
    assert summary["open_exposures"] > 0
    assert summary["overdue"] > 0
    assert summary["exploited_open"] > 0
    assert summary["risk"] > 0
    assert summary["day"] == 20

    open_dashboard(page, base_url, "ops-1")
    wait_open(page)
    mapping = {
        "summary-day": "day",
        "summary-open-exposures": "open_exposures",
        "summary-overdue": "overdue",
        "summary-exploited-open": "exploited_open",
        "summary-risk": "risk",
    }
    for tid, field in mapping.items():
        loc = page.locator(f'[data-testid="{tid}"]')
        assert loc.is_visible(), tid
        text = loc.inner_text().strip()
        assert text.isdigit(), (tid, text)
        assert text == str(summary[field]), (tid, text, summary[field])

    page.locator('[data-testid="dashboard-refresh"]').click()
    wait_open(page)
    for tid, field in mapping.items():
        text = page.locator(f'[data-testid="{tid}"]').inner_text().strip()
        assert text.isdigit(), (tid, text)
        assert text == str(summary[field]), (tid, text, summary[field])

    r = post(http, base_url, "/releases", "feed-1",
             {"ecosystem": "plain", "package": "daymove2", "version": "1.0.0", "day": 30})
    assert r.status_code == 201
    summary2 = get(http, base_url, "/summary", "ops-1").json()
    assert summary2["day"] == 30
    assert summary2["day"] != summary["day"]
    page.locator('[data-testid="dashboard-refresh"]').click()
    wait_for(lambda: page.locator('[data-testid="summary-day"]').inner_text().strip() == "30")
    for tid, field in mapping.items():
        text = page.locator(f'[data-testid="{tid}"]').inner_text().strip()
        assert text.isdigit(), (tid, text)
        assert text == str(summary2[field]), (tid, text, summary2[field])
    assert not page.locator('[data-testid="dashboard-error"]').is_visible()


@pytest.mark.req("REQ-61")
def test_req61_ecosystem_select_options_and_filtering(http, base_url, page):
    build_fleet(http, base_url)
    open_dashboard(page, base_url, "ops-1")
    wait_open(page)

    values = page.evaluate("""() => {
        const sel = document.querySelector('[data-testid="exposures-ecosystem"]');
        return Array.from(sel.options).map(o => o.value);
    }""")
    assert len(values) == 5
    assert set(values) == {"", "plain", "wren", "heron", "crane"}
    assert values.count("") == 1

    for eco in ("wren", "plain", "heron", "crane", "", "heron", ""):
        page.select_option('[data-testid="exposures-ecosystem"]', eco)
        params = {"ecosystem": eco} if eco else None
        rows = get(http, base_url, "/exposures", "ops-1", params).json()["exposures"]
        assert len(rows) > 0, eco
        check_rows(page, rows)
        if eco:
            assert all(e["ecosystem"] == eco for e in rows)
        else:
            assert len({e["ecosystem"] for e in rows}) > 1


@pytest.mark.req("REQ-62")
def test_req62_exposure_rows_first_50_order_fields_and_state_precedence(http, base_url, page):
    build_fleet(http, base_url)
    all_rows = get(http, base_url, "/exposures", "ops-1").json()["exposures"]
    wren_rows = get(http, base_url, "/exposures", "ops-1", {"ecosystem": "wren"}).json()["exposures"]
    assert len(wren_rows) == 55
    states = set()
    for e in wren_rows[:50]:
        states.add("exploited" if e["exploited"] else ("overdue" if e["overdue"] else "open"))
    assert states == {"exploited", "overdue", "open"}

    open_dashboard(page, base_url, "ops-1")
    wait_open(page)
    check_rows(page, all_rows)
    assert len(read_rows(page)) == min(50, len(all_rows))

    page.select_option('[data-testid="exposures-ecosystem"]', "wren")
    check_rows(page, wren_rows)
    got = read_rows(page)
    assert len(got) == 50
    assert [g["id"] for g in got] == [
        f"exposure-{e['deployment_id']}/{e['advisory_id']}" for e in wren_rows[:50]]
    got_states = {g["fields"].get(g["id"] + "-state") for g in got}
    assert {"exploited", "overdue", "open"} <= got_states
