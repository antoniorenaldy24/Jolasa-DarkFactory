import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib", "faultproxy"))

from dfref import gitops
from dfturn.protocol import parse_header
import proxy as faultproxy


def _load_bin_guards():
    spec = importlib.util.spec_from_file_location(
        "df_bin_guards", os.path.join(ROOT, "bin", "lib", "dfref", "guards.py")
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write(repo: str, rel: str, text: str) -> None:
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _setup_repo(tmp_path, *, craft_enabled: bool = True):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo)
    for sub in (
        "inbox", "outbox", "confirmed", "counters", "turn", "receipts",
        "mutants", "jobs", "defer", "stash", "logs/gate", "preflight",
    ):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({
            "turn_budget_s": 1200,
            "craft_review_enabled": craft_enabled,
            "reinject_cap": {"lead-architect": 3, "core-builder": 3, "gate-verifier": 3, "craft-reviewer": 2},
            "defer_cap": 3,
        }, f)

    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    shutil.copytree(os.path.join(ROOT, "mandates"), os.path.join(repo, "mandates"))
    shutil.copy2(os.path.join(ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    shutil.copy2(os.path.join(ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))
    os.makedirs(os.path.join(repo, "plan"), exist_ok=True)
    os.makedirs(os.path.join(repo, "review"), exist_ok=True)

    subprocess.run(["git", "-C", repo, "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init topology d test"], check=True, env=env)
    return repo, state, cfg


def _env(repo: str, state: str, cfg: str, seat: str, extra: dict | None = None) -> dict:
    e = dict(os.environ)
    e.update({
        "DF_REPO": repo,
        "DF_STATE": state,
        "DF_CONFIG": cfg,
        "DF_MANIFEST": os.path.join(state, "no-manifest"),
        "DF_SEAT": seat,
    })
    e.pop("DF_CRAFT_REVIEW", None)
    if extra:
        e.update(extra)
    return e


def _preturn(repo, state, cfg, seat, sender, mid, body) -> dict:
    p = subprocess.run(
        [os.path.join(repo, "bin", "preturn-hook"), "--sender", sender, "--message-id", mid],
        input=body, text=True, capture_output=True, cwd=repo, env=_env(repo, state, cfg, seat),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout)


def _confirm(repo, state, cfg, seat, sha) -> None:
    p = subprocess.run(
        [os.path.join(repo, "bin", "outbox-hook"), "--confirm", sha],
        text=True, capture_output=True, cwd=repo, env=_env(repo, state, cfg, seat),
    )
    assert p.returncode == 0, p.stdout + p.stderr


def _commit(repo, state, cfg, seat, *args) -> tuple[int, str]:
    p = subprocess.run(
        [os.path.join(repo, "bin", "turn"), "commit", *args],
        text=True, capture_output=True, cwd=repo, env=_env(repo, state, cfg, seat),
    )
    return p.returncode, p.stdout + p.stderr


def _extract_msg(out: str) -> str:
    idx = out.find("MESSAGE:\n")
    assert idx != -1, out
    return out[idx + len("MESSAGE:\n"):].strip()


def _stamp_test_preflight(repo: str, state: str, stage: int) -> str:
    from dfturn import engine as _eng, protocol as _proto
    wt = _eng._read_worktree_files(repo, f"verification/stage-{stage}/")
    t_sha = _proto.hash_file_map(wt)
    p = os.path.join(state, "preflight", f"stage-{stage}-tests.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"stage": stage, "status": "OK", "tests_sha": t_sha, "docker_skipped": False}, f)
    return t_sha


def _stamp_preflight(repo: str, state: str, stage: int) -> str:
    old = os.environ.get("DF_STATE")
    os.environ["DF_STATE"] = state
    try:
        tree = gitops.tree_of_worktree(repo, f"stage-{stage}")
    finally:
        if old is None:
            os.environ.pop("DF_STATE", None)
        else:
            os.environ["DF_STATE"] = old
    assert tree
    with open(os.path.join(state, "preflight", f"{tree}.ok"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    return tree


def _write_accept_receipt(repo: str, state: str, stage: int, wo: str, attempt: int, builder_sha: str, reqs: list[str]):
    rev_st = json.load(open(os.path.join(repo, f"review/stage-{stage}/state.json"), encoding="utf-8"))
    tree_sha = gitops.git(repo, "rev-parse", f"{builder_sha}:stage-{stage}").stdout.strip()
    gate_sha = __import__("hashlib").sha256(open(os.path.join(repo, "verification/gate.sh"), "rb").read()).hexdigest()
    rc = {
        "schema": "df.receipt/1.2",
        "run_id": f"fake-{wo}-a{attempt}",
        "key": f"S{stage}/{wo}/A{attempt}/VERIFY",
        "stage": stage,
        "work_order": wo,
        "attempt": attempt,
        "commit_sha": builder_sha,
        "tree_sha": tree_sha,
        "tests_sha256": rev_st["tests_sha256"],
        "tests_source": "HEAD",
        "scope": reqs,
        "scope_hash": "deadbeef12345678",
        "verdict": "ACCEPT",
        "route": "ACCEPTED",
        "reason": "NONE",
        "signature": None,
        "exit_codes": {"diff_audit": 0, "static_scan": 0, "docker_build": 0, "airgap_boot": 0, "isolated_suite": 0, "mutation_smoke": 0},
        "metrics": {
            "tests_total": 5,
            "tests_failed": 0,
            "failing_ids": [],
            "requests_seen": 10,
            "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"},
            "mutation": "ok",
            "organizer_checks_ok": True,
            "durations_s": {"docker_build": 4.2, "airgap_boot": 1.1, "isolated_suite": 2.0},
            "ui_audit": {"is_html": True, "interactive_controls": 4, "mobile_overflow_px": 0, "console_errors": 0, "external_requests": 0, "has_csp": True, "has_nosniff": True},
        },
        "gate_sha256": gate_sha,
        "hmac": None,
    }
    raw = (json.dumps(rc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    with open(os.path.join(state, "receipts", f"{stage}-{wo}-a{attempt}.json"), "wb") as f:
        f.write(raw)
    return rc


def _bootstrap_to_craft_review(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path, craft_enabled=True)
    res_d = _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", "Build service with interactive UI")
    assert res_d["outcome"] == "WORK"
    assert "ASSUMPTION-<xx>" in res_d["raw_output"]
    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
        "ASSUMPTION-01: JSON error responses use {\"error\": \"...\"}\n"
        "REQ-01 | NEW | GET /health 200 | status 200 | \"health\"\n"
    ))
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health and UI | 200\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_msg(out)
    assert "ASSUMPTION-01" in msg_wt
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt", msg_wt)
    _write(repo, "verification/stage-1/test_s1.py", "import pytest\n@pytest.mark.req('REQ-01')\ndef test_h(http, base_url):\n    assert http.get(base_url + '/health').status_code == 200\n")
    _stamp_test_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_msg(out)
    assert "black-box tests" in msg_tr
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr)["commit_sha"])

    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr", msg_tr)
    assert res_b["outcome"] == "SEND"
    _confirm(repo, state, cfg, "lead-architect", res_b["commit"])

    res_bw = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", res_b["message"])
    assert "Craft & UX standards:" in res_bw["raw_output"]
    _write(repo, "stage-1/app.py", "print('v1')\n")
    _stamp_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_v = _extract_msg(out)
    assert "Files changed" in msg_v
    b_sha = parse_header(msg_v)["commit_sha"]
    _confirm(repo, state, cfg, "core-builder", b_sha)

    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v1", msg_v)
    _write_accept_receipt(repo, state, 1, "WO-01", 1, b_sha, ["REQ-01"])
    _write(repo, "review/stage-1/ui-audit.json", json.dumps({"is_html": True, "interactive_controls": 0}))
    with open(os.path.join(repo, "review/stage-1/ui-preview.png"), "wb") as pf:
        pf.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde")
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_acc = _extract_msg(out)
    assert "Gate metrics: 5/5 tests passed" in msg_acc
    assert "UI audit: controls=4" in msg_acc
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_acc)["commit_sha"])

    # Lead AUTO routes final WO ACCEPTED -> CRAFT_REVIEW (@craft-reviewer)
    res_cr = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-acc", msg_acc)
    assert res_cr["outcome"] == "SEND"
    assert res_cr["to"] == "@craft-reviewer"
    assert parse_header(res_cr["message"])["action"] == "CRAFT_REVIEW"
    _confirm(repo, state, cfg, "lead-architect", res_cr["commit"])
    return repo, state, cfg, res_cr["message"]


def test_topology_d_full_craft_polish_and_reverify_cycle(tmp_path):
    repo, state, cfg, msg_cr = _bootstrap_to_craft_review(tmp_path)

    # Craft-reviewer wakes on CRAFT_REVIEW
    res_w = _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", "m-cr1", msg_cr)
    assert res_w["outcome"] == "WORK"
    assert "CASE: CRAFT_REVIEW" in res_w["raw_output"]
    assert "interactive_controls" in res_w["raw_output"]

    # Hook enforcement: craft-reviewer CANNOT commit edits to stage-1/
    _write(repo, "stage-1/hack.py", "bad\n")
    env_cr = dict(_env(repo, state, cfg, "craft-reviewer"), **gitops.ident_env("craft-reviewer"))
    subprocess.run(["git", "-C", repo, "add", "stage-1/hack.py"], check=True)
    bad_c = subprocess.run(["git", "-C", repo, "commit", "-m", "S1/CRAFT/A1/CRAFT_REVIEW -> CRAFT_APPROVED in:B"], capture_output=True, text=True, env=env_cr)
    assert bad_c.returncode != 0
    assert "not writable by craft-reviewer" in (bad_c.stdout + bad_c.stderr)
    subprocess.run(["git", "-C", repo, "reset", "-q", "HEAD", "stage-1/hack.py"], check=True)
    os.unlink(os.path.join(repo, "stage-1/hack.py"))

    # Validation: CRAFT_POLISH without concrete numbered items is refused
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: POLISH\nLooks rough.\n")
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_POLISH")
    assert rc == 3 and "1-5 numbered" in out

    # Validation: mentioning verification/ is refused
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: POLISH\n1. Check verification/stage-1/test_s1.py\n")
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_POLISH")
    assert rc == 3 and "verification/" in out

    # Valid CRAFT_POLISH commit with 2 concrete items
    _write(repo, "review/stage-1/craft-review.md", (
        "VERDICT: POLISH\n"
        "1. stage-1/app.py:1 — Add interactive form + buttons wired to API.\n"
        "2. stage-1/app.py:1 — Add 2MB request body cap and SIGTERM handler.\n"
    ))
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_POLISH")
    assert rc == 0, out
    msg_pol = _extract_msg(out)
    assert parse_header(msg_pol)["action"] == "CRAFT_POLISH"
    assert "Add interactive form" in msg_pol
    _confirm(repo, state, cfg, "craft-reviewer", parse_header(msg_pol)["commit_sha"])

    # Lead AUTO creates WO-POLISH and routes BUILD to @core-builder
    res_bp = _preturn(repo, state, cfg, "lead-architect", "@craft-reviewer", "m-pol", msg_pol)
    assert res_bp["outcome"] == "SEND"
    assert res_bp["to"] == "@core-builder"
    hdr_bp = parse_header(res_bp["message"])
    assert hdr_bp["action"] == "BUILD" and hdr_bp["wo"] == "WO-POLISH"
    _confirm(repo, state, cfg, "lead-architect", res_bp["commit"])

    # Builder receives WO-POLISH with craft-review.md inlined in TASK
    res_bw2 = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-bpol", res_bp["message"])
    assert res_bw2["outcome"] == "WORK"
    assert "POLISH MODE" in res_bw2["raw_output"]
    assert "Add interactive form" in res_bw2["raw_output"]
    _write(repo, "stage-1/app.py", "print('v2 polished')\n")
    _stamp_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_vp = _extract_msg(out)
    b2_sha = parse_header(msg_vp)["commit_sha"]
    _confirm(repo, state, cfg, "core-builder", b2_sha)

    # Gate-verifier accepts WO-POLISH
    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-vpol", msg_vp)
    _write_accept_receipt(repo, state, 1, "WO-POLISH", 1, b2_sha, ["REQ-01"])
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_acc2 = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_acc2)["commit_sha"])

    # Lead AUTO closes directly to STAGE_DONE (1-cycle cap enforced!)
    res_done = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-acc2", msg_acc2)
    assert res_done["outcome"] == "SEND"
    assert res_done["to"] == "@human"
    assert parse_header(res_done["message"])["action"] == "STAGE_DONE"
    assert "craft_review=APPROVED" in res_done["message"]

    st_final = json.load(open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8"))
    assert st_final["status"] == "DONE"
    assert st_final["craft_review"] == "APPROVED"
    assert st_final["last_accepted_sha"] == b2_sha
    assert "stage-1/" in open(os.path.join(repo, "plan/frozen"), encoding="utf-8").read()
    rep = open(os.path.join(repo, "plan/stage-1/report.md"), encoding="utf-8").read()
    assert "## Craft Review" in rep and "WO-POLISH: ACCEPTED" in rep


def test_topology_d_direct_craft_approved_and_emergency_safety(tmp_path):
    # Path A: direct CRAFT_APPROVED
    repo, state, cfg, msg_cr = _bootstrap_to_craft_review(tmp_path / "approved")
    _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", "m-cr-a", msg_cr)
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nClean interactive UI, defensive headers, modular code.\n")
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc == 0, out
    msg_ok = _extract_msg(out)
    assert parse_header(msg_ok)["action"] == "CRAFT_APPROVED"
    _confirm(repo, state, cfg, "craft-reviewer", parse_header(msg_ok)["commit_sha"])

    res_done = _preturn(repo, state, cfg, "lead-architect", "@craft-reviewer", "m-ok", msg_ok)
    assert res_done["outcome"] == "SEND"
    assert parse_header(res_done["message"])["action"] == "STAGE_DONE"
    assert "UI preview: review/stage-1/ui-preview.png" in res_done["message"]
    assert json.load(open(os.path.join(repo, "plan/stage-1/state.json")))["craft_review"] == "APPROVED"

    # Path B: abandoned craft-reviewer turn -> DF_HOOK=1 emergency emits CRAFT_APPROVED(NO_PROGRESS) -> STAGE_DONE
    repo2, state2, cfg2, msg_cr2 = _bootstrap_to_craft_review(tmp_path / "emerg")
    _preturn(repo2, state2, cfg2, "craft-reviewer", "@lead-architect", "m-cr-e", msg_cr2)
    em = subprocess.run(
        [os.path.join(repo2, "bin", "turn"), "emergency"],
        text=True, capture_output=True, cwd=repo2,
        env=_env(repo2, state2, cfg2, "craft-reviewer", {"DF_HOOK": "1"}),
    )
    assert em.returncode == 0, em.stdout + em.stderr
    msg_em = _extract_msg(em.stdout)
    hdr_em = parse_header(msg_em)
    assert hdr_em["action"] == "CRAFT_APPROVED" and hdr_em["reason"] == "NO_PROGRESS"
    _confirm(repo2, state2, cfg2, "craft-reviewer", hdr_em["commit_sha"])

    res_done2 = _preturn(repo2, state2, cfg2, "lead-architect", "@craft-reviewer", "m-em", msg_em)
    assert res_done2["outcome"] == "SEND"
    assert parse_header(res_done2["message"])["action"] == "STAGE_DONE"
    assert json.load(open(os.path.join(repo2, "plan/stage-1/state.json")))["craft_review"] == "SKIPPED"


def test_static_scan_allows_rfc2606_and_py_docstrings_but_blocks_real_cdns():
    bin_guards = _load_bin_guards()
    ok_files = {
        "app.py": (
            '"""Service docs referencing https://api.external-doc.io/v1 for illustration."""\n'
            'def parse_url():\n'
            '    """Example input: https://docs.vendor.io/webhook"""\n'
            '    return "https://example.com/demo"\n'
        ),
        "index.html": '<input placeholder="https://example.org/callback" /><svg xmlns="http://www.w3.org/2000/svg"></svg>',
    }
    assert bin_guards.static_scan(ok_files) == []

    bad_files = {
        "app.py": 'CDN = "https://cdn.tailwindcss.com/3.4.0"\n',
        "page.js": 'const x = "/*"; fetch("https://evil.cdn.net/script.js");\n',
        "next.tsx": 'import { Inter } from "next/font/google";\n',
    }
    hits = bin_guards.static_scan(bad_files)
    hit_paths = {p for p, _ in hits}
    assert hit_paths == {"app.py", "page.js", "next.tsx"}, hits


def test_faultproxy_html_body_mutants_target_visible_content():
    html = (
        '<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>App</title><style>body{margin:0}</style></head>'
        '<body><h1>Task Tracker 100</h1><script>const x = 1;</script></body></html>'
    ).encode("utf-8")

    st2, b2, ok2 = faultproxy.mutate_http("M2", 200, "text/html; charset=utf-8", html)
    assert st2 == 200 and ok2 is True
    s2 = b2.decode("utf-8")
    assert 'initial-scale=1"' in s2
    assert "const x = 1;" in s2
    assert "Task Tracker 200" in s2

    st3, b3, ok3 = faultproxy.mutate_http("M3", 200, "text/html; charset=utf-8", html)
    assert st3 == 200 and ok3 is True
    s3 = b3.decode("utf-8")
    assert "<body></body>" in s3
    assert "Task Tracker 100" not in s3


def test_bin_run_craft_reviewer_denies_docker_verification_and_writes(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    env = _env(repo, state, cfg, "craft-reviewer")
    for cmd in (
        ["--", "docker", "ps"],
        ["-c", "cat verification/stage-1/test_a.py"],
        ["-c", "echo hi > stage-1/app.py"],
    ):
        r = subprocess.run([os.path.join(repo, "bin", "run"), "chk", *cmd], capture_output=True, text=True, cwd=repo, env=env)
        assert r.returncode == 126, r.stdout + r.stderr


def test_gate_docker_captures_ui_audit_and_preview_png(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path, craft_enabled=True)
    app_py = r'''
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

HTML = """<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Interactive Demo</title>
<style>body{font-family:system-ui;margin:1rem;max-width:36rem}</style>
</head><body>
<h1>Interactive Demo</h1>
<form id="f"><input id="t" aria-label="Task title" /><button type="submit">Add</button></form>
<div id="out">ready-7</div>
<script>document.getElementById("f").addEventListener("submit", e => e.preventDefault());</script>
</body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        if self.path == "/health":
            b = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        b = HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

HTTPServer(("0.0.0.0", 8080), H).serve_forever()
'''
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", "Build interactive HTML demo")
    _write(repo, "plan/stage-1/ledger.md", "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET / renders Interactive Demo | heading visible | \"demo\"\n")
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Demo UI | visible\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt", msg_wt)
    _write(repo, "verification/stage-1/test_ui.py", (
        "import pytest\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_ui(page, base_url):\n"
        "    page.goto(base_url + '/')\n"
        "    assert page.locator('#out').text_content() == 'ready-7'\n"
    ))
    _stamp_test_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr)["commit_sha"])

    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr", msg_tr)
    _confirm(repo, state, cfg, "lead-architect", res_b["commit"])
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", res_b["message"])
    _write(repo, "stage-1/app.py", app_py)
    _write(repo, "stage-1/RUN.md", "INTERFACE: http\nHEALTH: /health\n")
    _write(repo, "stage-1/Dockerfile", "FROM python:3.12-alpine\nWORKDIR /app\nCOPY app.py /app/app.py\nCMD [\"python3\", \"/app/app.py\"]\n")
    _stamp_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_v = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_v)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v1", msg_v)
    p = subprocess.run([os.path.join(repo, "verification", "gate.sh"), "run"], text=True, capture_output=True, cwd=repo, env=_env(repo, state, cfg, "gate-verifier"))
    assert p.returncode == 0, p.stdout + p.stderr
    receipt = json.load(open(os.path.join(state, "receipts/1-WO-01-a1.json"), encoding="utf-8"))
    assert receipt["verdict"] == "ACCEPT", p.stdout + p.stderr
    assert receipt["metrics"]["mutants"] == {"M1": "killed", "M2": "killed", "M3": "killed"}
    ui = receipt["metrics"].get("ui_audit")
    assert ui is not None and ui["is_html"] is True
    assert ui["interactive_controls"] >= 3
    assert ui["mobile_overflow_px"] == 0
    assert ui["console_errors"] == 0 and ui["external_requests"] == 0
    assert ui["has_csp"] is True and ui["has_nosniff"] is True

    # V1.3.4 T12: viewport-bounded JPEG previews (desktop + mobile) replace the full-page PNG
    for name in ("ui-preview.jpg", "ui-preview-mobile.jpg"):
        jpg_path = os.path.join(repo, "review/stage-1", name)
        assert os.path.isfile(jpg_path), name
        assert open(jpg_path, "rb").read(3) == b"\xff\xd8\xff" and os.path.getsize(jpg_path) <= 1024 * 1024
    assert not os.path.exists(os.path.join(repo, "review/stage-1/ui-preview.png"))

    # Committing VERIFY also stages and commits ui-audit.json + the previews cleanly through pre-commit hook!
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_acc = _extract_msg(out)
    assert "UI audit: controls=" in msg_acc
    ls_rev = gitops.git(repo, "ls-tree", "-r", "--name-only", "HEAD", "review/stage-1/").stdout
    assert "review/stage-1/ui-audit.json" in ls_rev
    assert "review/stage-1/ui-preview.jpg" in ls_rev and "review/stage-1/ui-preview-mobile.jpg" in ls_rev


def test_df_req_playwright_sync_fetch_with_time_sleep_and_external_block(tmp_path):
    """Regression: external-only pg.route regex avoids sync-greenlet deadlock during time.sleep() polling
    while still blocking and failing on external network requests."""
    if shutil.which("docker") is None:
        pytest.skip("docker not installed")
    if subprocess.run(["docker", "image", "inspect", "df-runner:v1"], capture_output=True).returncode != 0:
        pytest.skip("df-runner:v1 not built")

    app_dir = tmp_path / "app"
    tests_dir = tmp_path / "tests"
    app_dir.mkdir()
    tests_dir.mkdir()
    (app_dir / "app.py").write_text(
        '''import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COUNT = {"n": 0}
HTML = """<!doctype html><html><body>
<h1>Sync Fetch Demo</h1>
<button id="ping" type="button">Ping</button>
<button id="ext" type="button">Ext</button>
<script>
document.getElementById("ping").addEventListener("click", () => {
  fetch("/api/ping", { method: "POST", headers: {"Content-Type": "application/json"}, body: "{}" });
});
document.getElementById("ext").addEventListener("click", () => {
  fetch("https://cdn.example.invalid/leak.js").catch(() => {});
});
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        if self.path == "/api/count":
            b = json.dumps(COUNT).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        b = HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def do_POST(self):
        ln = int(self.headers.get("Content-Length", "0") or "0")
        if ln:
            self.rfile.read(ln)
        COUNT["n"] += 1
        b = json.dumps(COUNT).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
''',
        encoding="utf-8",
    )
    (tests_dir / "test_sync_route.py").write_text(
        '''import time
import pytest

@pytest.mark.req("REQ-01")
def test_same_origin_post_with_time_sleep(page, http, base_url):
    page.goto(base_url + "/")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => document.getElementById('ping').click()")
    deadline = time.time() + 5.0
    ok = False
    while time.time() < deadline:
        r = http.get(base_url + "/api/count")
        if r.status_code == 200 and r.json().get("n", 0) >= 1:
            ok = True
            break
        time.sleep(0.15)
    assert ok, "same-origin POST stalled behind Playwright route interceptor during time.sleep()"

@pytest.mark.req("REQ-01")
def test_external_request_still_blocked(page, base_url):
    page.goto(base_url + "/")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => document.getElementById('ext').click()")
    page.wait_for_timeout(300)
''',
        encoding="utf-8",
    )

    net = f"df-sync-route-{os.getpid()}"
    cand = f"df-sync-cand-{os.getpid()}"
    plugin = os.path.join(ROOT, "verification", "lib", "df_req.py")
    subprocess.run(["docker", "network", "create", "--internal", net], check=True)
    try:
        subprocess.run(
            [
                "docker", "run", "-d", "--rm", "--name", cand,
                "--network", net, "--network-alias", "sut",
                "-v", f"{app_dir}:/app:ro",
                "python:3.12-alpine", "python3", "/app/app.py",
            ],
            check=True,
        )
        time.sleep(1.5)
        r_ok = subprocess.run(
            [
                "docker", "run", "--rm", "--network", net,
                "-e", "DF_BASE_URL=http://sut:8080",
                "-v", f"{plugin}:/df-plugins/df_req.py:ro",
                "-v", f"{tests_dir}:/work/stage-1:ro",
                "df-runner:v1", "-v", "/work/stage-1/test_sync_route.py",
                "-k", "test_same_origin_post_with_time_sleep",
            ],
            capture_output=True, text=True, timeout=60,
        )
        assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr

        r_ext = subprocess.run(
            [
                "docker", "run", "--rm", "--network", net,
                "-e", "DF_BASE_URL=http://sut:8080",
                "-v", f"{plugin}:/df-plugins/df_req.py:ro",
                "-v", f"{tests_dir}:/work/stage-1:ro",
                "df-runner:v1", "-v", "/work/stage-1/test_sync_route.py",
                "-k", "test_external_request_still_blocked",
            ],
            capture_output=True, text=True, timeout=60,
        )
        assert r_ext.returncode != 0, "external request should have failed the test"
        assert "EXTERNAL_REQUEST:" in (r_ext.stdout + r_ext.stderr)
    finally:
        subprocess.run(["docker", "rm", "-f", cand], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["docker", "network", "rm", net], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

