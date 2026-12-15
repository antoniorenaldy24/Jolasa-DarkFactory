"""V1.3.6 B3 T11'b: single FREEZE reopen (ADR-010), V1.3.6 mandates, STAGE2, FACTORY.md."""
import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX_DIR = os.path.join(ROOT, "tests", "fixtures", "b3")
SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")


def _env():
    return dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def _parse_freeze_block(text):
    m = re.search(r"^```\n(.*?)^```$", text, re.S | re.M)
    assert m, "FREEZE.md missing fenced hash block"
    rows = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line:
            continue
        digest, rel = line.split("  ", 1)
        rows.append((digest, rel))
    return rows


def _parse_fixture_freeze():
    path = os.path.join(FIX_DIR, "freeze_8d5f3d0.txt")
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            digest, rel = line.split("  ", 1)
            rows.append((digest, rel))
    return rows


def test_t11b_01_freeze_block_24_hashes_match_tree():
    """T11b-01 [G->G]: FREEZE hash block has 24 rows and all match SHA-256 on disk."""
    with open(os.path.join(ROOT, "FREEZE.md"), encoding="utf-8") as f:
        rows = _parse_freeze_block(f.read())
    assert len(rows) == 24
    assert len({rel for _, rel in rows}) == 24
    for digest, rel in rows:
        full = os.path.join(ROOT, rel)
        assert os.path.isfile(full), f"missing frozen file {rel}"
        with open(full, "rb") as fh:
            actual = hashlib.sha256(fh.read()).hexdigest()
        assert actual == digest, f"SHA-256 mismatch for {rel}: {actual} != {digest}"


def test_t11b_02_freeze_19_ref_hashes_match_fixture():
    """T11b-02 [G->G]: all 19 ref/** hashes in FREEZE.md match freeze_8d5f3d0.txt."""
    with open(os.path.join(ROOT, "FREEZE.md"), encoding="utf-8") as f:
        cur = {rel: digest for digest, rel in _parse_freeze_block(f.read())}
    base = {rel: digest for digest, rel in _parse_fixture_freeze()}
    cur_ref = {k: v for k, v in cur.items() if k.startswith("ref/")}
    base_ref = {k: v for k, v in base.items() if k.startswith("ref/")}
    assert len(cur_ref) == 19
    assert cur_ref == base_ref


def test_t11b_03_lint12_passes():
    """T11b-03 [G->G]: tools/lint12.py exits 0 with PASS on all 4 seats."""
    p = subprocess.run(
        [sys.executable, "-B", os.path.join(ROOT, "tools", "lint12.py"),
         os.path.join(ROOT, "mandates") + "/"],
        capture_output=True, text=True, env=_env(),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    for seat in SEATS:
        assert re.search(rf"^{re.escape(seat)}\s.*-> PASS$", p.stdout, re.M), p.stdout


def test_t11b_04_mandate_vocab_endpoint_shapes_clean():
    """T11b-04 [G->G]: tools/mandate_vocab.py mandates exits 0 (no endpoint shapes)."""
    p = subprocess.run(
        [sys.executable, "-B", os.path.join(ROOT, "tools", "mandate_vocab.py"),
         os.path.join(ROOT, "mandates")],
        capture_output=True, text=True, env=_env(),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "0 findings -> PASS" in p.stdout


def test_t11b_05_mandates_v136_title_and_rules():
    """T11b-05 [R->G]: line 4 matches V1.3.6 title and every mandate_rules_b3.json regex matches."""
    with open(os.path.join(FIX_DIR, "mandate_rules_b3.json"), encoding="utf-8") as f:
        rules = json.load(f)
    for seat, seat_rules in rules["seats"].items():
        with open(os.path.join(ROOT, "mandates", f"{seat}.md"), encoding="utf-8") as mf:
            txt = mf.read()
        lines = txt.splitlines()
        assert len(lines) >= 4
        title_rx = rules["title"].replace(r"V1\.3\.6", r"V1\.3\.[67]").format(seat=re.escape(seat))
        assert re.match(title_rx, lines[3]), f"{seat} line 4 mismatch: {lines[3]}"
        for label, rx in seat_rules.items():
            assert re.search(rx, txt, re.M), f"{seat} missing '{label}' ({rx})"
    with open(os.path.join(ROOT, "mandates", "craft-reviewer.md"), encoding="utf-8") as cf:
        craft = cf.read()
    assert re.search(r"(?i)without a kickoff package|tanpa paket kickoff", craft), (
        "craft-reviewer UNAVAILABLE clause must specify 'without a kickoff package'"
    )


def test_t11b_06_stage2_seatctx_and_df_hook_contract():
    """T11b-06 [R->G]: STAGE2 has SEATCTX/seat-launch section and DF_HOOK=1 outside-seat-context rule."""
    with open(os.path.join(ROOT, "STAGE2-INFRASTRUCTURE-CONTRACT.md"), encoding="utf-8") as f:
        txt = f.read()
    lines = txt.splitlines()
    assert "SEATCTX" in txt and "seat-launch" in txt
    assert re.search(r"DF_HOOK=1[^\n]*outside a seat context", txt), (
        "STAGE2 must state DF_HOOK=1 is only honored outside a seat context"
    )
    for idx in (278, 383, 436):
        assert "outside a seat context" in lines[idx] and "seat-launch" in lines[idx], (
            f"STAGE2 line {idx + 1} missing updated DF_HOOK=1/seat-launch contract: {lines[idx]}"
        )
    assert "T39" in lines[664] and "ref/" in lines[664], (
        f"STAGE2 line 665 must keep T39 with frozen ref/ note: {lines[664]}"
    )
    for required in ("FINAL_REPORT", "releasegate", "score-lab", "split_handoff_parts"):
        assert required in txt, f"STAGE2 missing V1.3.6 summary for {required}"


def test_t11b_07_adr010_exists_with_required_sections():
    """T11b-07 [R->G]: ADR-010-V136-CHAMPIONSHIP.md exists with all required K11b.3 sections."""
    path = os.path.join(ROOT, "ADR-010-V136-CHAMPIONSHIP.md")
    assert os.path.isfile(path), "ADR-010-V136-CHAMPIONSHIP.md missing"
    with open(path, encoding="utf-8") as f:
        txt = f.read()
    required_patterns = [
        ("FREEZE reopen (5 files)", r"FREEZE[^\n]*5|5[^\n]*non-ref|exact 5 files"),
        ("F4 FIXTURE_CONTRACT decision", r"FIXTURE_CONTRACT[^\n]*WRITE_TESTS|F4"),
        ("T10 RECHECK & post-polish CWF", r"RECHECK"),
        ("T10 CWF post-polish", r"CLAIMED_WITH_FAILURES"),
        ("T12 anti-exfiltration score.json", r"/out/score\.json"),
        ("T11' multi-part & 120s timeout", r"HANDOFF_PARTS_MISSING"),
        ("A3-24 SEATCTX/seat-launch", r"A3-24"),
        ("A3-5 closed", r"A3-5"),
        ("A3-9 closed", r"A3-9"),
        ("Residual risks", r"(?i)residual risk"),
    ]
    for label, rx in required_patterns:
        assert re.search(rx, txt, re.M), f"ADR-010 missing {label} ({rx})"


def test_t11b_08_factory_md_v136_telemetry_facts_and_hygiene():
    """T11b-08 [R->G]: FACTORY.md V1.3.6 title, telemetry table <= factory_md_facts.json, 0 secrets, no /home/."""
    path = os.path.join(ROOT, "FACTORY.md")
    with open(path, "rb") as fb:
        raw = fb.read()
    txt = raw.decode("utf-8")
    lines = txt.splitlines()
    assert re.search(r"V1\.3\.[67]", lines[0]), f"FACTORY.md title must contain V1.3.6/7: {lines[0]}"
    assert "/home/" not in txt, "FACTORY.md must not contain host /home/ paths"
    assert "http://" not in txt and "https://" not in txt, "FACTORY.md must not contain URLs"

    sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
    from dfturn import secretscan
    assert secretscan.scan_path("FACTORY.md", raw) == [], "FACTORY.md triggered secretscan"

    with open(os.path.join(FIX_DIR, "factory_md_facts.json"), encoding="utf-8") as ff:
        facts = json.load(ff)["facts"]
    by_value = {(f["release"], f["value"]): f for f in facts}

    # Locate Telemetry & Iteration History table
    hdr_idx = next(
        (i for i, ln in enumerate(lines) if re.match(r"^##\s+.*Telemetry", ln, re.I)),
        None,
    )
    assert hdr_idx is not None, "FACTORY.md missing Telemetry & Iteration History section"
    table_rows = []
    for ln in lines[hdr_idx + 1:]:
        if ln.startswith("## "):
            break
        if ln.startswith("|"):
            table_rows.append(ln)
    assert len(table_rows) >= 3, "FACTORY.md telemetry table missing rows"
    data_rows = table_rows[2:]  # skip header + separator
    assert len(data_rows) == len(facts), f"table rows {len(data_rows)} != facts {len(facts)}"

    seen_ids = set()
    for row in data_rows:
        cols = [c.strip() for c in row.strip().strip("|").split("|")]
        assert len(cols) == 4, f"expected 4 columns in telemetry row: {row}"
        rel_col, metric_col, val_col, src_col = cols
        assert not re.search(r"\d", metric_col), (
            f"unlisted digit in telemetry Metric column: {metric_col!r}"
        )
        fact = by_value.get((rel_col, val_col))
        assert fact is not None, f"unlisted telemetry (release, value): ({rel_col!r}, {val_col!r})"
        assert fact["cite"] in src_col, f"missing cite {fact['cite']!r} in {src_col!r}"
        if fact["label"] == "claim_ag":
            assert "builder-side measurement" in (metric_col + " " + src_col).lower(), (
                f"claim_ag row must state builder-side measurement: {row}"
            )
        seen_ids.add(fact["id"])
    assert seen_ids == {f["id"] for f in facts}


def test_t11b_09_freeze_exact_5_non_ref_hashes_changed_and_adr010():
    """T11b-09 [R->G]: FREEZE.md differs from freeze_8d5f3d0.txt in exact 5 non-ref rows + ADR-010 prose."""
    with open(os.path.join(ROOT, "FREEZE.md"), encoding="utf-8") as f:
        txt = f.read()
    assert "Pembukaan ulang ADR-010" in txt
    cur = {rel: digest for digest, rel in _parse_freeze_block(txt)}
    base = {rel: digest for digest, rel in _parse_fixture_freeze()}
    assert set(cur) == set(base)
    changed = {rel for rel in cur if cur[rel] != base[rel]}
    expected_changed = {
        "mandates/lead-architect.md",
        "mandates/core-builder.md",
        "mandates/gate-verifier.md",
        "mandates/craft-reviewer.md",
        "STAGE2-INFRASTRUCTURE-CONTRACT.md",
    }
    assert changed == expected_changed, f"changed freeze hashes {changed} != {expected_changed}"


def test_t11b_10_lead_mandate_sla_headers_accepted_by_parse_ledger():
    """T11b-10 [R->G] (Addendum 22-A NB-3): lead mandate SLA header rules match plan.parse_ledger."""
    with open(os.path.join(ROOT, "mandates", "lead-architect.md"), encoding="utf-8") as f:
        lead_txt = f.read()

    # Lead mandate must prescribe `none` (not `unspecified`) for REQUEST_LIMIT/CONCURRENCY_LIMIT
    assert not re.search(
        r"REQUEST_LIMIT:[^\n]*CONCURRENCY_LIMIT:[^\n]*unspecified", lead_txt
    ), "lead-architect.md must not prescribe 'unspecified' for REQUEST_LIMIT/CONCURRENCY_LIMIT"
    assert re.search(
        r"REQUEST_LIMIT:[^\n]*CONCURRENCY_LIMIT:[^\n]*else `none`", lead_txt
    ), "lead-architect.md must prescribe 'else `none`' for REQUEST_LIMIT/CONCURRENCY_LIMIT"
    assert re.search(
        r"SLA_PROBE_PATHS:[^\n]*required when limits are numeric; else `none`", lead_txt
    ), "lead-architect.md must state SLA_PROBE_PATHS is required when limits are numeric; else `none`"

    sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
    from dfturn import plan

    # Case 1: stage without SLA limits (`none`) per lead mandate
    ledger_none = (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        "SLA_PROBE_PATHS: none\n"
        "UI_PATHS: none\n"
        "REQ-01 | NEW | returns ok | GET ping returns 200 | \"returns ok\"\n"
    )
    parsed_none, errs_none = plan.parse_ledger(ledger_none)
    assert errs_none == [] and parsed_none is not None
    assert parsed_none["request_limit"] is None
    assert parsed_none["concurrency_limit"] is None
    assert parsed_none["sla_probe_paths"] == []
    assert parsed_none["ui_paths"] == []

    # Case 2: stage with numeric SLA limits + GET probe paths + UI path per lead mandate
    ledger_num = (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: 1.0\n"
        "CONCURRENCY_LIMIT: 50\n"
        "SLA_PROBE_PATHS: /alpha, /beta\n"
        "UI_PATHS: /view\n"
        "REQ-01 | NEW | returns ok | GET ping returns 200 | \"returns ok\"\n"
    )
    parsed_num, errs_num = plan.parse_ledger(ledger_num)
    assert errs_num == [] and parsed_num is not None
    assert parsed_num["request_limit"] == 1.0
    assert parsed_num["concurrency_limit"] == 50
    assert parsed_num["sla_probe_paths"] == ["/alpha", "/beta"]
    assert parsed_num["ui_paths"] == ["/view"]
