"""V1.3.4 T3: the organizers' credential scan as a gate (secretscan, pre-commit, preflight,
gate JSON writer, bin/turn writer and events, bin/run output). Every credential-shaped sample is
built at run time, so this file itself never matches."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))

from dfref import gitops  # noqa: E402
from dfturn import secretscan as ss  # noqa: E402

BEARER = "Bearer " + "tok" + "7" * 24
API = "sk-" + "a" * 40
AWS = "AKIA" + "Q" * 16
GH = "gh" + "p_" + "b" * 30
URL = "https://" + "user" + ":" + "pw123" + "@example.com/x"
URL_BAND = "https://" + "user" + ":" + "[redacted]" + "@example.com/x"
LITERALS = (BEARER, API, AWS, GH, "user:pw123@")
SF_CHECK_SHA256 = "711825bb32e16bd2ace5ca25f14556387d6bd54042db9fec0d8ae59344ed0759"
PKGS = {
    "sf": "/mnt/c/Users/renal/.gemini/antigravity/brain/9313b9dc-a3c3-4434-9299-6661abe70aa2/scratch/sf-buildathon-2026",
    "tlv": "/home/wsl/df-audit-bridge/refs/tlv-buildathon-2026",
    "wd": "/home/wsl/df-audit-bridge/refs/dark-factory-wearedevs",
}
PKGS = {k: os.environ.get(f"DF_KICKOFF_{k.upper()}", v) for k, v in PKGS.items()}
PRESENT = {k: v for k, v in PKGS.items() if os.path.isfile(os.path.join(v, "harness", "check.py"))}

# (path, text, pattern names expected from the strictest official variant)
MATRIX = [
    ("stage-1/Dockerfile", "FROM scratch\nENV SERVICE_API" + "_KEY=x\n", ["env-assignment"]),
    ("stage-1/app.py", "token = uuid4().hex\npassword = body['password']\n", []),
    ("docker-compose.yml", "services:\n  app:\n    environment:\n      - PASS" + "WORD=\n      - X=1\n", ["env-assignment"]),
    ("stage-1/.env", "KEY" + "=\nvalue\n", ["env-assignment"]),
    ("stage-1/config.json", json.dumps({"start": "API" + "_KEY=abc node s.js"}), ["env-assignment"]),
    ("stage-1/Makefile", "TOK" + "EN=abc\n", ["env-assignment"]),
    ("verification/stage-1/test_auth.py", f'H = {{"Authorization": "{BEARER}"}}\n', ["bearer-token"]),
    ("stage-1/notes.md", "bearer authentication is required\n", []),
    ("stage-1/app.js", f"const k = '{API}';\n", ["api-key"]),
    ("stage-1/main.go", f'const k = "{AWS}"\n', ["aws-access-key"]),
    ("stage-1/x.ts", f"const t = '{GH}';\n", ["github-token"]),
    ("stage-1/README.md", f"see {URL}\n", ["url-credentials"]),
    ("stage-1/BAND.md", f"see {URL_BAND}\n", ["url-credentials"]),        # WD has no [redacted] exemption
    ("stage-1/node_modules/pkg/index.js", f"k='{API}'\n", []),
    ("stage-1/vendor/pkg/mod.py", f"k = '{API}'\n", ["api-key"]),
    ("stage-1/logo.png", API, []),
    ("room.json", json.dumps({"c": "API" + "_KEY=1"}), []),
    ("room-2.json", json.dumps({"c": "API" + "_KEY=1"}), ["env-assignment"]),      # WD has no per-stage room exemption
    ("plan/room-2.json", json.dumps({"c": "API" + "_KEY=1"}), ["env-assignment"]),
    ("stage-1/app.py", "API" + "_KEY = 'x'\n", []),
]


def _env(extra=None):
    e = dict(os.environ)
    e.update(extra or {})
    e["PYTHONDONTWRITEBYTECODE"] = "1"
    return e


@pytest.mark.parametrize("rel,text,names", MATRIX, ids=[f"{i}-{m[0]}" for i, m in enumerate(MATRIX)])
def test_matrix(rel, text, names):
    assert ss.scan_path(rel, text.encode()) == names
    if names:
        out = ss.redact(text, ss.is_config(rel))
        assert ss.scan_path(rel, out) == []
        assert all(lit not in out for lit in LITERALS)


def test_redaction_never_matches_itself_and_json_stays_json():
    for lit in LITERALS[:-1] + (URL, URL_BAND):
        out = ss.redact(f"x {lit} y", config=False)
        assert ss.scan(out, config=False) == [] and lit not in out
    doc = {"failing_ids": ["test_x[api_key=bad]"], "auth": BEARER, "n": 3}
    text = ss.safe_json_text(json.dumps(doc, indent=2, sort_keys=True))
    assert "=" not in text and ss.scan(text, config=True) == []
    assert json.loads(text) == {"failing_ids": ["test_x[api_key=bad]"], "auth": "[REDACTED-bearer-token]", "n": 3}
    with pytest.raises(ValueError):
        ss.safe_json_text("not json = 1")
    assert ss.safe_repo_text("plan/stage-1/frozen", API) == API            # not scanned, untouched
    assert ss.safe_repo_text("plan/stage-1/gate.env", "X" + "_TOKEN=1\n") == "[REDACTED-env-assignment]\n"


def test_refusal_names_file_pattern_and_hint_never_the_value():
    msg = ss.refusal("stage-1/vendor/pkg/a.py", "api-key")
    assert msg.startswith("stage-1/vendor/pkg/a.py: looks like it holds an api-key;")
    assert "organizers' credential scan" in msg and ss.HINTS["api-key"] in msg and "Under vendor/" in msg
    assert ss.scan(msg, config=False) == []
    assert set(ss.HINTS) == set(ss.NAMES)


def _official(pkg, code, payload, tmp_path):
    full = ("import json, sys\nsys.dont_write_bytecode = True\nsys.path.insert(0, sys.argv[1])\n"
            "from harness import check\n" + code)
    p = subprocess.run([sys.executable, "-B", "-c", full, pkg], input=json.dumps(payload), capture_output=True,
                       text=True, env=_env(), cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout)


@pytest.mark.skipif("sf" not in PRESENT, reason="sf-buildathon-2026 package absent")
def test_patterns_are_verbatim_copies(tmp_path):
    with open(os.path.join(PRESENT["sf"], "harness", "check.py"), "rb") as f:
        assert hashlib.sha256(f.read().replace(b"\r", b"")).hexdigest() == SF_CHECK_SHA256
    got = _official(PRESENT["sf"], (
        "print(json.dumps({'secrets': [list(s) for s in check.SECRETS], 'suffixes': sorted(check.TEXT_SUFFIXES),"
        " 'names': sorted(check.TEXT_NAMES), 'skip': sorted(check.SKIP_DIRS), 'only': sorted(check.CONFIG_ONLY),"
        " 'config': sorted(check.CONFIG_SUFFIXES)}))\n"), {}, tmp_path)
    assert got["secrets"] == [list(s) for s in ss.SECRETS]
    assert got["suffixes"] == sorted(ss.TEXT_SUFFIXES) and got["names"] == sorted(ss.TEXT_NAMES)
    assert got["skip"] == sorted(ss.SKIP_DIRS) and got["only"] == sorted(ss.CONFIG_ONLY)
    assert got["config"] == sorted(ss.CONFIG_SUFFIXES)
    if "wd" in PRESENT:
        wd = _official(PRESENT["wd"], "print(json.dumps(dict(check.SECRETS)['url-credentials']))\n", {}, tmp_path)
        assert wd == ss.STRICT_EXTRA[0][1]


@pytest.mark.skipif(not PRESENT, reason="no kickoff package on this machine")
def test_flagged_files_equal_the_union_of_the_official_scans(tmp_path):
    cases = tmp_path / "cases"
    for i, (rel, text, _) in enumerate(MATRIX):
        target = cases / str(i) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())
    union = set()
    for name, pkg in PRESENT.items():
        flagged = _official(pkg, (
            "import pathlib\nroot = pathlib.Path(json.loads(sys.stdin.read()))\n"
            "print(json.dumps(sorted(d.name for d in root.iterdir() if check._credentials(d))))\n"),
            str(cases), tmp_path)
        ours = {str(i) for i, (rel, text, names) in enumerate(MATRIX) if names}
        assert set(flagged) <= ours, (name, sorted(set(flagged) - ours))
        union |= set(flagged)
    if len(PRESENT) == 3:
        assert union == {str(i) for i, m in enumerate(MATRIX) if m[2]}


# ---------------------------------------------------------------- hook level
def _git(repo, *args, author=None, env=None):
    e = _env(env)
    if author:
        e.update(gitops.ident_env(author))
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=e)


def _write(repo, rel, text):
    full = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _open_stage(tmp_path):
    from test_topology_d import _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "plan/stage-1/state.json", json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "OPEN"}))
    _write(repo, "docs/sample.md", f"operator notes {API}\n")
    assert _git(repo, "add", "plan", "docs", author="operator").returncode == 0
    r = _git(repo, "commit", "-q", "-m", "OPERATOR: open stage 1", author="operator", env=topo_env(repo, state, cfg, "operator"))
    assert r.returncode == 0, r.stderr            # operator commits are not scanned
    return repo, state, cfg, topo_env(repo, state, cfg, "core-builder")


@pytest.mark.parametrize("seat,rel,text", [
    ("core-builder", "stage-1/app.py", f"KEY = '{API}'\n"),
    ("core-builder", "stage-1/Dockerfile", "FROM scratch\nENV DB_PASS" + "WORD=x\n"),
    ("gate-verifier", "verification/stage-1/test_a.py", f"H = '{BEARER}'\n"),
    ("lead-architect", "plan/stage-1/ledger.md", f"ASSUMPTION-01: callers use {URL}\n"),
    ("craft-reviewer", "review/stage-1/craft-review.md", f"VERDICT: POLISH\n1. token {GH}\n"),
])
def test_seat_commit_with_credential_shape_is_refused(tmp_path, seat, rel, text):
    repo, state, cfg, env = _open_stage(tmp_path)
    _write(repo, rel, text)
    assert _git(repo, "add", rel).returncode == 0
    r = _git(repo, "commit", "-q", "-m", "S1/WO-01/A1/BUILD -> VERIFY in:B", author=seat, env=env)
    assert r.returncode != 0
    assert f"{rel}: looks like it holds" in r.stderr and "organizers' credential scan" in r.stderr
    assert all(lit not in r.stderr for lit in LITERALS)
    _write(repo, rel, "clean = True\n" if rel.endswith(".py") else "VERDICT: APPROVED\n")
    assert _git(repo, "add", rel).returncode == 0
    r = _git(repo, "commit", "-q", "-m", "S1/WO-01/A1/BUILD -> VERIFY in:B", author=seat, env=env)
    assert r.returncode == 0, r.stderr


def test_factory_bot_copy_is_not_scanned(tmp_path):
    repo, state, cfg, env = _open_stage(tmp_path)
    _write(repo, "stage-1/legacy.py", f"K = '{API}'\n")
    _write(repo, "plan/stage-1/state.json", json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "DONE"}))
    assert _git(repo, "add", "stage-1", "plan").returncode == 0
    assert _git(repo, "commit", "-q", "-m", "OPERATOR: close", author="operator", env=env).returncode == 0
    shutil.copytree(os.path.join(repo, "stage-1"), os.path.join(repo, "stage-2"))
    assert _git(repo, "add", "stage-2").returncode == 0
    r = _git(repo, "commit", "-q", "-m", "S2/PLAN/A1/INIT -> INIT in:B", author="factory-bot", env=env)
    assert r.returncode == 0, r.stderr


def test_bin_turn_reports_hook_refusal_and_retry_succeeds(tmp_path):
    from test_topology_d import _commit, _preturn, _setup_repo
    repo, state, cfg = _setup_repo(tmp_path)
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-s1", "Build a small service")
    assert res["outcome"] == "WORK"
    ledger = "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /health 200 | status 200 | \"health\"\n"
    _write(repo, "plan/stage-1/ledger.md", f"ASSUMPTION-01: clients send {BEARER}\n" + ledger)
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | 200\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 3, out
    assert out.startswith("REFUSED: the commit hook rejected these files")
    assert "plan/stage-1/ledger.md: looks like it holds a bearer-token" in out and BEARER not in out
    assert "Traceback" not in out
    _write(repo, "plan/stage-1/ledger.md", "ASSUMPTION-01: clients send a bearer credential\n" + ledger)
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out


# ---------------------------------------------------------------- writers
def test_dispatch_md_and_task_are_redacted(tmp_path):
    from test_topology_d import _preturn, _setup_repo
    repo, state, cfg = _setup_repo(tmp_path)
    body = f"# Stage 1\nThe admin calls with `{BEARER}` and key {API}.\nKeep TOKEN=$(curl -s localhost:8080/t) as is.\n"
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-d", body)
    assert res["outcome"] == "WORK"
    with open(os.path.join(repo, "plan", "stage-1", "dispatch.md"), encoding="utf-8") as f:
        disp = f.read()
    assert "[REDACTED-bearer-token]" in disp and "[REDACTED-api-key]" in disp
    assert "TOKEN=$(curl -s localhost:8080/t)" in disp          # env-assignment is config-only
    assert all(lit not in disp + res["raw_output"] for lit in (BEARER, API))
    assert ss.scan_path("plan/stage-1/dispatch.md", disp) == []


def test_bin_turn_repo_writer_and_events(tmp_path, monkeypatch):
    from dfturn import engine
    repo = str(tmp_path / "r")
    engine._write_repo_file(repo, "plan/stage-1/state.json", json.dumps({"note": "API" + "_KEY=x", "t": BEARER}, indent=2) + "\n")
    with open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8") as f:
        text = f.read()
    assert "=" not in text and json.loads(text) == {"note": "API" + "_KEY=x", "t": "[REDACTED-bearer-token]"}
    engine._write_repo_file(repo, "plan/stage-1/report.md", f"key {API}\n")
    engine._write_repo_file(repo, "stage-1/blob.bin", API.encode())
    with open(os.path.join(repo, "plan/stage-1/report.md"), encoding="utf-8") as f:
        assert f.read() == "key [REDACTED-api-key]\n"
    with open(os.path.join(repo, "stage-1/blob.bin"), "rb") as f:
        assert f.read() == API.encode()                         # bytes are restores: verbatim

    seen = {}
    monkeypatch.setattr(engine.gitops, "commit", lambda **kw: seen.update(kw) or "f" * 40)
    monkeypatch.setattr(engine.outbox, "set_slot", lambda *a, **kw: seen.update(slot=kw))
    key = engine.make_key(1, "WO-01", 1, "BUILD")
    _, _, msg = engine._commit_event(repo, "core-builder", key, "B", 1, "WO-01", 1, "BLOCKED", "AMBIGUOUS",
                                     "@lead-architect", ["stage-1/a.py"], [f"saw {GH}"], note=f"why {BEARER}")
    for blob in (msg, seen["body"], seen["slot"]["message"]):
        assert GH not in blob and BEARER not in blob and ss.scan(blob, config=False) == []


def test_gate_receipt_escapes_equals_and_copy_is_identical(tmp_path, monkeypatch):
    import gate_core
    state = tmp_path / "state"
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("DF_STATE", str(state))
    receipt = {
        "stage": 1, "work_order": "WO-01", "attempt": 1, "commit_sha": "c" * 40, "verdict": "REJECT",
        "route": "REPAIR", "reason": "NONE", "tests_sha256": "d" * 64, "run_id": "r1", "hmac": None,
        "exit_codes": {"isolated_suite": 1},
        "metrics": {"failing_ids": ["test_login[api_key=bad]", f"test_h[{BEARER}]"], "tests_total": 2},
    }
    master, _ = gate_core._write_outputs(str(repo), receipt, "details")
    copy = repo / "review" / "stage-1" / "receipts" / "WO-01-a1.json"
    assert open(master, "rb").read() == copy.read_bytes()
    text = copy.read_text(encoding="utf-8")
    assert "=" not in text and ss.scan_path("review/stage-1/receipts/WO-01-a1.json", text) == []
    assert json.loads(text)["metrics"]["failing_ids"][0] == "test_login[api_key=bad]"
    verdict = (repo / "review" / "VERDICT.md").read_text(encoding="utf-8")
    assert BEARER not in verdict and "commit_sha: " + "c" * 40 in verdict
    if "sf" in PRESENT:
        bad = tmp_path / "control" / "review"
        bad.mkdir(parents=True)
        (bad / "r.json").write_text(json.dumps(receipt))
        res = _official(PRESENT["sf"], (
            "import pathlib\nroots = json.loads(sys.stdin.read())\n"
            "print(json.dumps([len(check._credentials(pathlib.Path(r))) for r in roots]))\n"),
            [str(repo), str(tmp_path / "control")], tmp_path)
        assert res == [0, 1]                      # ours passes; the unescaped control is flagged


def test_preflight_fails_on_credential_shape(tmp_path):
    from test_topology_d import _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "stage-1/Dockerfile", "FROM scratch\n")
    _write(repo, "stage-1/app.py", f"T = '{GH}'\n")
    env = topo_env(repo, state, cfg, "core-builder", {"DF_STAGE": "1"})
    p = subprocess.run([os.path.join(repo, "bin", "preflight")], capture_output=True, text=True, cwd=repo, env=env)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "PREFLIGHT_FAIL: the organizers' credential scan would flag these files" in p.stderr
    assert "stage-1/app.py: looks like it holds a github-token" in p.stderr and GH not in p.stderr + p.stdout


def test_bin_run_output_is_redacted(tmp_path):
    from test_topology_d import _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "stage-1/k.txt", f"{API}\n{BEARER}\n")
    r = subprocess.run([os.path.join(repo, "bin", "run"), "t1", "--", "cat", "stage-1/k.txt"], capture_output=True,
                       text=True, cwd=repo, env=topo_env(repo, state, cfg, "core-builder"))
    assert r.returncode == 0, r.stdout
    assert "[REDACTED-api-key]" in r.stdout and "[REDACTED-bearer-token]" in r.stdout
    assert API not in r.stdout and BEARER not in r.stdout
