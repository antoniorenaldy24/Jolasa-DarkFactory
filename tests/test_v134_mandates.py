"""V1.3.4 T2 (ADR-008): mandate headers, gate-4-safe notation, lint, FREEZE and bin/run TMPDIR."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANDATES = os.path.join(ROOT, "mandates")
SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")
SF_VOCABULARY_SHA256 = "3bf4d54d09150decba143181e71439bd430a4ddbb17d8b2329ed1cfefc81b336"
# Kickoff packages used for parity checks; tests that need one skip when it is absent.
KICKOFFS = os.environ.get("DF_KICKOFF_PKGS", os.pathsep.join([
    "/mnt/c/Users/renal/.gemini/antigravity/brain/9313b9dc-a3c3-4434-9299-6661abe70aa2/scratch/sf-buildathon-2026",
    "/home/wsl/df-audit-bridge/refs/tlv-buildathon-2026",
    "/home/wsl/df-audit-bridge/refs/dark-factory-wearedevs",
])).split(os.pathsep)
PRESENT = [p for p in KICKOFFS if os.path.isfile(os.path.join(p, "harness", "vocabulary.py"))]


def _load_tool(name):
    spec = importlib.util.spec_from_file_location(f"df_tool_{name}", os.path.join(ROOT, "tools", f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mv = _load_tool("mandate_vocab")
pl = _load_tool("profile_lib")
ACTIVE_PROF = pl.load_profile(os.path.join(ROOT, "host"))


def _read(seat):
    with open(os.path.join(MANDATES, f"{seat}.md"), encoding="utf-8") as f:
        return f.read()


def _env(**extra):
    return dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **extra)


@pytest.mark.parametrize("seat", SEATS)
def test_header_lines_and_versioned_title(seat):
    lines = _read(seat).splitlines()
    assert lines[:3] == pl.expected_mandate_header(ACTIVE_PROF["seats"][seat])
    assert re.fullmatch(rf"# MANDATE @{re.escape(seat)} \(standing, task-agnostic, V1\.3\.(?:4|6)\)", lines[3])
    # the organizers' gate-1 test, verbatim from harness/check.py
    for field in ("Harness", "Model"):
        assert re.search(rf"(?im)^[-*_ \t]*{field}[*_ \t]*:[*_ \t]*[^*_\s]", "\n".join(lines))


def test_no_angle_stage_notation_and_no_endpoint_tokens():
    for seat in SEATS:
        assert "stage-<" not in _read(seat), seat
    assert mv.scan(MANDATES) == []


def test_domain_words_absent():
    with open(os.path.join(ROOT, "tools", "lint.py"), encoding="utf-8") as f:
        src = f.read()
    rx = re.search(r'^DOMAIN = r"(.*)"$', src, re.M).group(1).replace(r"\b(user", r"(?<![,\d])\b(user")
    for seat in SEATS:
        assert sorted({m.group(0) for m in re.finditer(rx, _read(seat), re.I)}) == [], seat


def test_lint12_passes_all_four_seats():
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "lint12.py"), MANDATES + "/"],
                       capture_output=True, text=True, env=_env())
    assert p.returncode == 0, p.stdout + p.stderr
    for seat in SEATS:
        assert re.search(rf"^{seat}\s.*-> PASS$", p.stdout, re.M), p.stdout


def test_lint12_rejects_missing_header_and_angle_notation(tmp_path):
    work = tmp_path / "mandates"
    shutil.copytree(MANDATES, work)
    lead = work / "lead-architect.md"
    text = lead.read_text(encoding="utf-8")
    lead_model = ACTIVE_PROF["seats"]["lead-architect"]["model"]
    text = text.replace(f"Model: {lead_model}\n", "", 1).replace("plan/stage-N/ledger.md", "plan/stage-<n>/ledger.md", 1)
    lead.write_text(text, encoding="utf-8")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "lint12.py"), str(work) + "/"],
                       capture_output=True, text=True, env=_env())
    assert p.returncode == 1
    line = next(l for l in p.stdout.splitlines() if l.startswith("lead-architect"))
    assert "header lines 1-3" in line and "stage-< notation" in line
    assert re.search(r"^core-builder\s.*-> PASS$", p.stdout, re.M)


def test_mandate_vocab_flags_angle_notation(tmp_path):
    folder = tmp_path / "m"
    folder.mkdir()
    (folder / "seat.md").write_text(
        "Harness: OpenCode\n"
        "plan/stage-<n>/ledger.md and plan/stage-<n>/wo.md\n"
        "plan/stage-N/ledger.md and plan/stage-N/wo.md\n", encoding="utf-8")
    found = mv.scan(str(folder))
    assert [(f[1], f[2], f[3]) for f in found] == [(2, "endpoint", "/ledger"), (2, "endpoint", "/wo")]
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "mandate_vocab.py"), str(folder)],
                       capture_output=True, text=True, env=_env())
    assert p.returncode == 1 and "m/seat.md:2: endpoint `/ledger`" in p.stdout
    (folder / "seat.md").write_text("plan/stage-N/ledger.md and plan/stage-N/wo.md\n", encoding="utf-8")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "mandate_vocab.py"), str(folder)],
                       capture_output=True, text=True, env=_env())
    assert p.returncode == 0 and "0 findings -> PASS" in p.stdout


def test_mandate_vocab_reads_both_vocabulary_layouts(tmp_path):
    new = tmp_path / "new"
    (new / "challenges" / "alpha").mkdir(parents=True)
    (new / "challenges" / "alpha" / "vocabulary.json").write_text(json.dumps(["/widgets", "widget_id"]))
    old = tmp_path / "old"
    (old / "harness").mkdir(parents=True)
    (old / "harness" / "vocabulary.py").write_text(
        "import os\nos.environ['X_SHOULD_NOT_RUN'] = '1'\n"
        "TRACK_VOCABULARY = {'beta': ('stage-n', 'band_no_reply'), 'toy': ()}\n")
    assert mv.kickoff_vocabularies(str(new)) == {"alpha": frozenset({"/widgets", "widget_id"})}
    assert mv.kickoff_vocabularies(str(old)) == {"beta": frozenset({"stage-n", "band_no_reply"}), "toy": frozenset()}
    assert "X_SHOULD_NOT_RUN" not in os.environ
    found = mv.scan(MANDATES, {"old:beta": frozenset({"band_no_reply"})})
    assert found and all(f[3] == "band_no_reply" and f[4] == "old:beta vocabulary" for f in found)


@pytest.mark.skipif(not PRESENT, reason="no kickoff package on this machine")
def test_mandates_clean_against_every_kickoff_vocabulary():
    vocabularies = {}
    for pkg in PRESENT:
        for track, terms in mv.kickoff_vocabularies(pkg).items():
            vocabularies[f"{os.path.basename(pkg)}:{track}"] = terms
    assert vocabularies
    assert mv.scan(MANDATES, vocabularies) == []


@pytest.mark.skipif(not PRESENT, reason="no kickoff package on this machine")
@pytest.mark.parametrize("pkg", PRESENT, ids=os.path.basename)
def test_terms_in_parity_with_official_harness(pkg, tmp_path):
    if os.path.basename(pkg) == "sf-buildathon-2026":
        with open(os.path.join(pkg, "harness", "vocabulary.py"), "rb") as f:
            assert hashlib.sha256(f.read().replace(b"\r", b"")).hexdigest() == SF_VOCABULARY_SHA256
    lines = []
    for seat in SEATS:
        lines += _read(seat).splitlines()
    lines += [
        "plan/stage-<n>/ledger.md and plan/stage-<n>/wo.md",
        "background `<cmd> >/tmp/bg.log 2>&1 </dev/null &`",
        "GET /reservations/{reference}/cancel with order_id and console-error",
        "import/export a_b-c /x_y-z TOKEN_ID /Upper/Case",
        "unicode /ünï x/éa /abc-é",
    ]
    code = (
        "import json, sys\n"
        "sys.dont_write_bytecode = True\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from harness import vocabulary as v\n"
        "lines = json.loads(sys.stdin.read())\n"
        "print(json.dumps({'shapes': [[k, p.pattern] for k, p in v.SHAPES],\n"
        "                  'terms': [[list(t) for t in v.terms_in(l)] for l in lines]}))\n"
    )
    p = subprocess.run([sys.executable, "-B", "-c", code, pkg], input=json.dumps(lines), capture_output=True,
                       text=True, env=_env(), cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr
    official = json.loads(p.stdout)
    assert official["shapes"] == [[k, rx.pattern] for k, rx in mv.SHAPES]
    assert official["terms"] == [[list(t) for t in mv.terms_in(l)] for l in lines]


def test_freeze_has_24_entries_matching_the_tree():
    with open(os.path.join(ROOT, "FREEZE.md"), encoding="utf-8") as f:
        text = f.read()
    block = re.search(r"^```\n(.*?)^```$", text, re.S | re.M).group(1)
    rows = [l.split("  ", 1) for l in block.splitlines() if l.strip()]
    assert len(rows) == 24
    for digest, rel in rows:
        with open(os.path.join(ROOT, rel), "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest() == digest, rel
    paths = [rel for _, rel in rows]
    assert len(set(paths)) == 24
    assert {f"mandates/{s}.md" for s in SEATS} <= set(paths)
    assert "STAGE2-INFRASTRUCTURE-CONTRACT.md" in paths
    assert sum(1 for p in paths if p.startswith("ref/")) == 19


def _bin_run(repo, state, cfg, seat, rid, pipeline, **extra):
    from test_topology_d import _env as topo_env
    env = topo_env(repo, state, cfg, seat)
    env.pop("TMPDIR", None)
    env.update(extra)
    return subprocess.run([os.path.join(repo, "bin", "run"), rid, "-c", pipeline],
                          capture_output=True, text=True, cwd=repo, env=env)


def test_bin_run_gives_children_a_tmpdir(tmp_path):
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    r = _bin_run(repo, state, cfg, "core-builder", "t1", 'printf "TMP=%s\\n" "$TMPDIR"')
    assert r.returncode == 0, r.stdout + r.stderr
    assert "TMP=/tmp/df-core-builder" in r.stdout.splitlines()

    own = tmp_path / "own-tmp"
    own.mkdir()
    r = _bin_run(repo, state, cfg, "core-builder", "t2", 'printf "TMP=%s\\n" "$TMPDIR"', TMPDIR=str(own))
    assert f"TMP={own}" in r.stdout.splitlines()

    # the mandated background form works as written
    r = _bin_run(repo, state, cfg, "core-builder", "t3", 'echo bg-ok >"$TMPDIR/bg.log" 2>&1 &', TMPDIR=str(own))
    assert r.returncode == 0, r.stdout + r.stderr
    log = own / "bg.log"
    for _ in range(50):
        if log.is_file() and log.read_text().strip() == "bg-ok":
            break
        time.sleep(0.1)
    assert log.read_text().strip() == "bg-ok"


def test_lint12_standalone_mandates_accepts_other_profile_and_rejects_malformed(tmp_path):
    standalone = tmp_path / "standalone_mandates"
    shutil.copytree(MANDATES, standalone)
    lead_p = standalone / "lead-architect.md"
    lead_p.write_text(lead_p.read_text(encoding="utf-8").replace(
        f"Model: {ACTIVE_PROF['seats']['lead-architect']['model']}\n",
        "Model: anthropic/claude-opus-5.5\n", 1
    ), encoding="utf-8")
    p_ok = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "lint12.py"), str(standalone) + "/"],
                          capture_output=True, text=True, env=_env())
    assert p_ok.returncode == 0, p_ok.stdout + p_ok.stderr

    lead_p.write_text(lead_p.read_text(encoding="utf-8").replace(
        "Model: anthropic/claude-opus-5.5\nEffort: default\n",
        "Model: \nEffort: \n", 1
    ), encoding="utf-8")
    builder_p = standalone / "core-builder.md"
    builder_p.write_text(builder_p.read_text(encoding="utf-8").replace(
        f"Model: {ACTIVE_PROF['seats']['core-builder']['model']}\n",
        "Model: not-vendor-slash-id\n", 1
    ), encoding="utf-8")
    p_bad = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "lint12.py"), str(standalone) + "/"],
                           capture_output=True, text=True, env=_env())
    assert p_bad.returncode == 1
    assert "lead-architect" in p_bad.stdout and "header lines 1-3" in p_bad.stdout
    assert "core-builder" in p_bad.stdout and "header lines 1-3" in p_bad.stdout
