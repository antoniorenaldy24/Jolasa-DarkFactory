"""V1.3.7 Batch 5 Commit 4 (T21) tests — mandates, docs, FREEZE, ADR-011, config cap.

Contract: /home/wsl/df-audit-bridge/29-b5-acceptance-spec.md & matrix_b5.json (T21-01..T21-10).
Exact 10 pytest items (no parametrize): 7 R->G (02..04, 06..09) + 3 G->G (01, 05, 10).
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FIX_B5 = os.path.join(ROOT, "tests", "fixtures", "b5")
FIX_B3 = os.path.join(ROOT, "tests", "fixtures", "b3")
BIN_LIB = os.path.join(ROOT, "bin", "lib")
TOOLS_DIR = os.path.join(ROOT, "tools")
MANDATES_DIR = os.path.join(ROOT, "mandates")

if BIN_LIB not in sys.path:
    sys.path.insert(0, BIN_LIB)
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

from dfturn import plan, secretscan  # noqa: E402
import mandate_vocab as mv  # noqa: E402
import profile_lib as pl  # noqa: E402
import tokcount  # noqa: E402


FREEZE_ROW_RX = re.compile(r"^([0-9a-f]{64})  (.+)$", re.M)
FREEZE_B3_SHA256 = "cd3d048f5adeb1e5540caa27961b87e543b729a718f201744d011613096c3336"

D5BA33E_CONFIG_TEMPLATE = [
    ("turn_budget_s", 1200),
    ("craft_review_enabled", True),
    (
        "reinject_cap",
        {
            "lead-architect": 5,
            "core-builder": 5,
            "gate-verifier": 5,
            "craft-reviewer": 3,
        },
    ),
    ("defer_cap", 3),
    ("kickoff_roots", ["/home/wsl/kickoff", "/home/wsl/df-audit-bridge/refs"]),
    ("allow_build_net", True),
    ("allow_skip_preflight", False),
    ("preflight_budget_s", 55),
    ("min_budget_usd", 30),
    ("pause_max_s", 14400),
    ("health_require_status_ok", True),
    ("max_reqs_per_wo", 6),
    ("run_max_output_chars", 8000),
    ("bench_timeout_s", 1800),
    ("bench_seeds", 3),
    ("score_opt_cap", 3),
]


def _read_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _sha256_file(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _parse_freeze_rows(text: str) -> list[tuple[str, str]]:
    return FREEZE_ROW_RX.findall(text)


def _load_bin_run(name: str, seat: str, tmp_path, monkeypatch):
    repo_dir = str(tmp_path / f"repo_{seat}")
    state_dir = str(tmp_path / f"state_{seat}")
    cfg_path = str(tmp_path / f"cfg_{seat}.json")
    os.makedirs(repo_dir, exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({}, f)
    monkeypatch.setenv("DF_SEAT", seat)
    monkeypatch.setenv("DF_REPO", repo_dir)
    monkeypatch.setenv("DF_STATE", state_dir)
    monkeypatch.setenv("DF_CONFIG", cfg_path)
    run_path = os.path.join(ROOT, "bin", "run")
    loader = importlib.machinery.SourceFileLoader(name, run_path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_t21_01_freeze_24_rows_and_19_ref_rows_intact():
    """T21-01 [G->G]: FREEZE.md 24 rows match disk; 19 ref rows == freeze_8d5f3d0.txt; fixture sha unchanged."""
    b3_path = os.path.join(FIX_B3, "freeze_8d5f3d0.txt")
    assert _sha256_file(b3_path) == FREEZE_B3_SHA256

    with open(os.path.join(ROOT, "FREEZE.md"), encoding="utf-8") as f:
        freeze_txt = f.read()
    rows = _parse_freeze_rows(freeze_txt)
    assert len(rows) == 24, f"expected 24 freeze rows, got {len(rows)}"

    for digest, rel in rows:
        full = os.path.join(ROOT, rel)
        assert os.path.isfile(full), f"missing frozen file: {rel}"
        assert _sha256_file(full) == digest, f"FREEZE sha256 mismatch for {rel}"

    with open(b3_path, encoding="utf-8") as f:
        b3_rows = _parse_freeze_rows(f.read())
    cur_ref = [(d, r) for d, r in rows if r.startswith("ref/")]
    b3_ref = [(d, r) for d, r in b3_rows if r.startswith("ref/")]
    assert len(cur_ref) == 19
    assert cur_ref == b3_ref


def test_t21_02_freeze_differs_exact_5_rows_and_adr011():
    """T21-02 [R->G]: FREEZE.md differs from freeze_d5ba33e.txt in exact 5 rows + ADR-011 reopen prose."""
    rules = _read_json(os.path.join(FIX_B5, "t21_docs_rules.json"))["freeze"]
    with open(os.path.join(ROOT, "FREEZE.md"), encoding="utf-8") as f:
        freeze_txt = f.read()
    for needle in rules["must_contain"]:
        assert needle in freeze_txt, f"FREEZE.md missing {needle!r}"

    cur = {rel: dig for dig, rel in _parse_freeze_rows(freeze_txt)}
    with open(os.path.join(FIX_B5, "freeze_d5ba33e.txt"), encoding="utf-8") as f:
        base = {rel: dig for dig, rel in _parse_freeze_rows(f.read())}

    assert len(cur) == rules["rows"] == 24
    assert set(cur) == set(base)
    changed = {rel for rel in cur if cur[rel] != base[rel]}
    expected = set(rules["changed_vs_freeze_d5ba33e"])
    assert changed == expected, f"changed FREEZE rows {changed} != {expected}"


def test_t21_03_adr011_patterns_and_secretscan():
    """T21-03 [R->G]: ADR-011-V137-CHAMPIONSHIP.md exists, matches t21_docs_rules.adr011, secretscan clean."""
    adr_cfg = _read_json(os.path.join(FIX_B5, "t21_docs_rules.json"))["adr011"]
    rel = adr_cfg["path"]
    full = os.path.join(ROOT, rel)
    assert os.path.isfile(full), f"missing {rel}"
    with open(full, "rb") as fb:
        raw = fb.read()
    txt = raw.decode("utf-8")
    for label, rx in adr_cfg["patterns"].items():
        assert re.search(rx, txt, re.M), f"{rel} missing {label!r} ({rx})"
    assert secretscan.scan_path(rel, raw) == []
    assert secretscan.scan(txt, config=False) == []


def test_t21_04_bin_run_adr011_denied_all_seats(tmp_path, monkeypatch):
    """T21-04 [R->G]: bin_run_b5_cases B5-01..B5-04, B5-12, B5-13 (ADR-011 denied to all 4 seats)."""
    cases_doc = _read_json(os.path.join(FIX_B5, "bin_run_b5_cases.json"))
    wanted = {"B5-01", "B5-02", "B5-03", "B5-04", "B5-12", "B5-13"}
    selected = [c for c in cases_doc["cases"] if c["id"] in wanted]
    assert len(selected) == 6

    mods = {}
    for c in selected:
        seat = c["seat"]
        if seat not in mods:
            mods[seat] = _load_bin_run(f"df_bin_run_t21_{seat.replace('-', '_')}", seat, tmp_path, monkeypatch)
        mod = mods[seat]
        cmd = c["cmd"]
        decision = "ALLOW" if mod.allow_entry(None, cmd) else ("DENY" if mod.check_deny(None, cmd) else "ALLOW")
        assert decision == c["expected_b5"], f"{c['id']} ({seat} / {cmd!r}): got {decision}, want {c['expected_b5']}"


def test_t21_05_lint12_mandate_vocab_and_active_header():
    """T21-05 [G->G]: lint12 PASS x4, mandate_vocab 0 findings, lines 1-3 == expected_mandate_header(ACTIVE)."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run(
        [sys.executable, "-B", os.path.join(TOOLS_DIR, "lint12.py")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, f"lint12 failed:\n{r.stdout}\n{r.stderr}"
    pass_lines = [ln for ln in r.stdout.splitlines() if "-> PASS" in ln]
    assert len(pass_lines) == 4, f"expected 4 PASS lines from lint12:\n{r.stdout}"

    assert mv.scan(MANDATES_DIR) == []

    active_prof = pl.load_profile(os.path.join(ROOT, "host"))
    for seat in ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer"):
        with open(os.path.join(MANDATES_DIR, f"{seat}.md"), encoding="utf-8") as f:
            lines = f.read().splitlines()
        assert lines[:3] == pl.expected_mandate_header(active_prof["seats"][seat]), seat


def test_t21_06_mandate_rules_b5_title_regexes_forbid_budget():
    """T21-06 [R->G]: mandate_rules_b5.json title, seat regexes, forbid, central <= 1480 and high <= 1950."""
    rules = _read_json(os.path.join(FIX_B5, "mandate_rules_b5.json"))
    c_max = rules["budget"]["central_max"]
    h_max = rules["budget"]["high_max"]
    forbid_map = rules.get("forbid", {})

    for seat, seat_rules in rules["seats"].items():
        with open(os.path.join(MANDATES_DIR, f"{seat}.md"), encoding="utf-8") as f:
            txt = f.read()
        lines = txt.splitlines()
        assert len(lines) >= 4
        title_rx = rules["title"].format(seat=re.escape(seat))
        assert re.match(title_rx, lines[3]), f"{seat} line 4 mismatch: {lines[3]!r}"
        for label, rx in seat_rules.items():
            assert re.search(rx, txt, re.M), f"{seat} missing {label!r} ({rx})"
        for label, rx in forbid_map.get(seat, {}).items():
            assert not re.search(rx, txt, re.M), f"{seat} matched forbidden {label!r} ({rx})"
        mid = tokcount.estimate_mid(txt)
        high = tokcount.estimate(txt)["heur"]
        assert mid <= c_max, f"{seat} central {mid} > {c_max}"
        assert high <= h_max, f"{seat} high {high} > {h_max}"


def test_t21_07_stage2_append_only_section_16():
    """T21-07 [R->G]: STAGE2 first 62032 bytes sha256 == 55b70696...; appended '## 16. ' with all tokens."""
    s2_cfg = _read_json(os.path.join(FIX_B5, "t21_docs_rules.json"))["stage2"]
    path = os.path.join(ROOT, "STAGE2-INFRASTRUCTURE-CONTRACT.md")
    with open(path, "rb") as fb:
        raw = fb.read()
    base_bytes = s2_cfg["base_bytes"]
    assert len(raw) > base_bytes, "STAGE2-INFRASTRUCTURE-CONTRACT.md was not appended"
    assert hashlib.sha256(raw[:base_bytes]).hexdigest() == s2_cfg["base_sha256"]

    tail = raw[base_bytes:].decode("utf-8")
    assert re.search(s2_cfg["appended_heading_rx"], tail, re.M), "missing '## 16. ' heading in appendix"
    for tok in s2_cfg["tokens_in_appendix"]:
        assert tok in tail, f"STAGE2 §16 missing token {tok!r}"


def test_t21_08_factory_md_v137_section_facts_hygiene():
    """T21-08 [R->G]: FACTORY.md line 1 V1.3.7, V1.3.7 section, telemetry table intact, 0 /home/, 0 URLs."""
    fac_cfg = _read_json(os.path.join(FIX_B5, "t21_docs_rules.json"))["factory"]
    path = os.path.join(ROOT, "FACTORY.md")
    with open(path, "rb") as fb:
        raw = fb.read()
    txt = raw.decode("utf-8")
    lines = txt.splitlines()

    assert fac_cfg["line1_contains"] in lines[0], f"FACTORY.md line 1: {lines[0]!r}"
    assert re.search(fac_cfg["section_rx"], txt, re.M), "FACTORY.md missing V1.3.7 section"
    for bad in fac_cfg["forbid_substrings"]:
        assert bad not in txt, f"FACTORY.md contains forbidden substring {bad!r}"
    assert secretscan.scan_path("FACTORY.md", raw) == []

    facts = _read_json(os.path.join(ROOT, fac_cfg["facts"]))["facts"]
    by_val = {(f["release"], f["value"]): f for f in facts}
    hdr_idx = next(
        (i for i, ln in enumerate(lines) if re.match(r"^##\s+.*Telemetry", ln, re.I)),
        None,
    )
    assert hdr_idx is not None
    rows = []
    for ln in lines[hdr_idx + 1 :]:
        if ln.startswith("## "):
            break
        if ln.startswith("|"):
            rows.append(ln)
    data_rows = rows[2:]
    assert len(data_rows) == len(facts)
    seen = set()
    for row in data_rows:
        cols = [c.strip() for c in row.strip().strip("|").split("|")]
        assert len(cols) == 4
        fact = by_val.get((cols[0], cols[2]))
        assert fact is not None, f"unlisted telemetry row: {cols}"
        assert fact["cite"] in cols[3]
        seen.add(fact["id"])
    assert seen == {f["id"] for f in facts}


def test_t21_09_host_config_max_reqs_12_and_parse_wo():
    """T21-09 [R->G]: host/config.json == d5ba33e template except max_reqs_per_wo=12; parse_wo 12 ok / 13 fail."""
    cfg_b5 = _read_json(os.path.join(FIX_B5, "config_b5.json"))
    cfg_path = os.path.join(ROOT, "host", "config.json")
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)

    expected_pairs = [
        (k, cfg_b5["T21"].get(k, v)) for k, v in D5BA33E_CONFIG_TEMPLATE
    ]
    assert list(cfg.keys()) == [k for k, _ in expected_pairs], "host/config.json key order changed"
    assert cfg == dict(expected_pairs), f"host/config.json mismatch: {cfg}"
    for rej in cfg_b5["rejected_keys"]:
        assert rej not in cfg

    cap = cfg["max_reqs_per_wo"]
    assert cap == 12
    wo_12 = "WO-01 | " + ", ".join(f"REQ-{i:02d}" for i in range(1, 13)) + " | twelve | ok\n"
    rows12, errs12 = plan.parse_wo(wo_12, max_reqs=cap)
    assert errs12 == [] and rows12 is not None and len(rows12[0]["reqs"]) == 12

    wo_13 = "WO-01 | " + ", ".join(f"REQ-{i:02d}" for i in range(1, 14)) + " | thirteen | ok\n"
    rows13, errs13 = plan.parse_wo(wo_13, max_reqs=cap)
    assert rows13 is None and any("max 12" in e for e in errs13), f"expected 13 REQs refused: {errs13}"


def test_t21_10_rejected_config_key_absent_in_code():
    """T21-10 [G->G]: rejected config key appears nowhere in bin/, verification/, host/, tools/."""
    rejected = _read_json(os.path.join(FIX_B5, "config_b5.json"))["rejected_keys"]
    assert rejected
    hits = []
    for sub in ("bin", "verification", "host", "tools"):
        base = os.path.join(ROOT, sub)
        for dp, dns, fns in os.walk(base):
            dns[:] = [d for d in dns if d != "__pycache__"]
            for fn in fns:
                if fn.endswith(".pyc"):
                    continue
                fp = os.path.join(dp, fn)
                try:
                    data = open(fp, "rb").read().decode("utf-8", errors="ignore")
                except OSError:
                    continue
                for key in rejected:
                    if key in data:
                        hits.append((os.path.relpath(fp, ROOT), key))
    assert hits == [], f"rejected config key found in code: {hits}"
