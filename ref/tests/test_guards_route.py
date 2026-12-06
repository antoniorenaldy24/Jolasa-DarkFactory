"""Unit tests for the reference guards and the gate route (re-audit CRIT-03/04, HIGH-02/04, MED-02)."""
import os
from dfref.guards import strengthen_only, static_scan, repro_literal_hits
from dfref.route import route_reject, mutation_decision

OLD = {"t.py": "import pytest\n@pytest.mark.req('REQ-01')\ndef test_a(http):\n    r = http.get('/x')\n    assert r.status_code < 500\n"
               "\n@pytest.mark.req('REQ-02')\ndef test_b(http):\n    assert http.get('/y').ok\n"}


def test_in_place_strengthening_allowed():
    new = {"t.py": OLD["t.py"].replace("assert r.status_code < 500", "assert r.status_code == 201\n    assert r.json()['id'] == 7")}
    assert strengthen_only(OLD, new) == []


def test_deleting_a_failing_test_is_refused():
    new = {"t.py": OLD["t.py"].split("\n@pytest.mark.req('REQ-02')")[0]}
    assert any("test removed" in e for e in strengthen_only(OLD, new))


def test_weakening_or_skipping_refused():
    fewer = {"t.py": OLD["t.py"].replace("    assert r.status_code < 500\n", "    pass\n")}
    assert any("asserts" in e for e in strengthen_only(OLD, fewer))
    skipped = {"t.py": OLD["t.py"].replace("@pytest.mark.req('REQ-02')", "@pytest.mark.skip\n@pytest.mark.req('REQ-02')")}
    assert any("skip" in e for e in strengthen_only(OLD, skipped))


def test_retest_reqs_may_be_rewritten():
    new = {"t.py": OLD["t.py"].split("\n@pytest.mark.req('REQ-02')")[0]}
    assert strengthen_only(OLD, new, retest={"REQ-02"}) == []


def test_static_scan_comments_and_hosts():
    files = {
        "a.go": "// see https://example.com/spec\npackage main\nconst x = \"http://localhost:8080\"\n",
        "b.html": "<!-- https://cdn.example.org -->\n<svg xmlns=\"http://www.w3.org/2000/svg\"></svg>\n"
                  "<script src=\"https://cdn.tailwindcss.com\"></script>\n",
        "c.js": "import x from 'next/font/google'\nconst u = 'https://unpkg.com/a' // remote\n/* //cdnjs.cloudflare.com */\n",
        "vendor/d.js": "https://cdn.jsdelivr.net",
    }
    hits = static_scan(files)
    found = {h for _, h in hits}
    assert ("b.html", "https://cdn.tailwindcss.com") in hits
    assert any("unpkg.com" in h for h in found) and "next/font/google" in found
    assert not any("example.com" in h or "example.org" in h or "w3.org" in h or "cloudflare" in h for h in found)
    assert not any(p.startswith("vendor/") or p == "a.go" for p, _ in hits)


def test_spec_literals_are_not_repro_hardcoding():
    defects = 'repro: POST "/api/v1/transactions" -> expected "insufficient balance", input "ZX-99-unique-input"'
    spec = 'REQ-04 | NEW | returns "insufficient balance" | ... | "/api/v1/transactions"'
    src = {"h.go": 'if msg == "insufficient balance" { }\nif in == "ZX-99-unique-input" { return 1 }\n'}
    hits = repro_literal_hits(src, defects, spec)
    assert len(hits) == 1 and "ZX-99" in hits[0][1]


def test_route_order():
    assert route_reject(3, "s", "s", 2, 2, 0, 10) == ("ESCALATE", "ATTEMPTS")
    assert route_reject(2, "s", "s", 2, 2, 0, 10) == ("ESCALATE", "SIGNATURE")
    assert route_reject(2, "s", "s", 1, 3, 0, 10) == ("REPAIR", "NONE")        # shrinking failing set
    assert route_reject(2, "s", "t", 2, 2, 10, 10) == ("ESCALATE", "REPAIR_CAP")
    assert route_reject(1, "s", None, 2, None, 0, 10) == ("REPAIR", "NONE")


def test_mutation_counter_survives_across_gate_runs(tmp_path):
    p = str(tmp_path / "m.json")
    k = {"M1": True, "M2": False, "M3": True}
    assert mutation_decision("K", "t1", 5, k, p)[0] == "MUTANT_SURVIVED"
    assert mutation_decision("K", "t1", 5, k, p)[3] == "tests-unchanged"     # no free second try
    assert mutation_decision("K", "t2", 5, k, p)[:4] == ("ACCEPT", "ACCEPTED", "NONE", "weak")


def test_m1_must_die_and_traffic_required(tmp_path):
    p = str(tmp_path / "m.json")
    k = {"M1": False, "M2": True, "M3": None}
    mutation_decision("K", "t1", 5, k, p)
    assert mutation_decision("K", "t2", 5, k, p)[0] == "WEAK_TESTS"
    assert mutation_decision("K2", "t1", 0, {"M1": None, "M2": None, "M3": None}, str(tmp_path / "n.json"))[0] == "WEAK_TESTS"
