"""V1.3.7 Batch 5 live Docker tests (T19-D1; T20b-D1/D2 added in Commit T20b)."""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _assert_no_bench_resources():
    ps = subprocess.run(["docker", "ps", "-aq", "--filter", "label=darkfactory.run"], capture_output=True, text=True, check=True)
    for cid in [c.strip() for c in ps.stdout.splitlines() if c.strip()]:
        lbl = subprocess.run(["docker", "inspect", "--format", '{{index .Config.Labels "darkfactory.run"}}', cid], capture_output=True, text=True).stdout.strip()
        assert not lbl.startswith("bench-"), f"stray bench container {cid} ({lbl})"
    nets = subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True)
    stray_nets = [n.strip() for n in nets.stdout.splitlines() if n.strip().startswith("df-bench-")]
    assert not stray_nets, f"stray bench networks: {stray_nets}"


def test_t19_d1_live_bench_symlink_refused_zero_canary(tmp_path):
    """T19-D1 (R->G, Docker): live bin/bench with stage-1/bench symlinked to host canary dir -> refused before any container; 0 canary bytes."""
    sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))
    from dfref import gitops
    from dfref.atomic import read_json, write_json
    from dfturn import bench

    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    allow_file = str(tmp_path / "base-images.txt")
    host_secret_dir = str(tmp_path / "host_secret")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(state, exist_ok=True)
    os.makedirs(host_secret_dir, exist_ok=True)

    canary = "T19_D1_" + "HOST_CANARY_" + str(os.getpid())
    with open(os.path.join(host_secret_dir, "canary.txt"), "w", encoding="utf-8") as f:
        f.write(canary + "\n")
    with open(os.path.join(host_secret_dir, "run.py"), "w", encoding="utf-8") as f:
        f.write(
            "import os\n"
            'c = open("/bench/canary.txt", encoding="utf-8").read().strip()\n'
            'open(os.path.join(os.environ["OUT"], "diagnostics.txt"), "w", encoding="utf-8").write("LEAK=" + c + "\\n")\n'
            "raise SystemExit(1)\n"
        )

    open(allow_file, "w", encoding="utf-8").write("python:3.12-alpine\n")
    write_json(cfg, {"health_require_status_ok": True, "allow_build_net": False, "bench_seeds": 3, "bench_timeout_s": 120})
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    open(os.path.join(repo, ".gitignore"), "w", encoding="utf-8").write("__pycache__/\n*.pyc\n")
    os.makedirs(os.path.join(repo, "plan/stage-1"), exist_ok=True)
    os.makedirs(os.path.join(repo, "stage-1"), exist_ok=True)
    open(os.path.join(repo, "plan/stage-1/ledger.md"), "w", encoding="utf-8").write(
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | GET /health ok | GET /health 200 | "health"\n'
    )
    open(os.path.join(repo, "plan/stage-1/state.json"), "w", encoding="utf-8").write(
        json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "OPEN", "interface": "http", "health": "/health", "current": "WO-01", "wo_order": ["WO-01"], "wo": {}}, indent=2) + "\n"
    )
    open(os.path.join(repo, "stage-1/srv.py"), "w", encoding="utf-8").write(
        "import http.server, json, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        b = json.dumps({'status': 'ok'}).encode()\n"
        "        self.send_response(200); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)\n"
        "http.server.HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H).serve_forever()\n"
    )
    open(os.path.join(repo, "stage-1/Dockerfile"), "w", encoding="utf-8").write(
        'FROM python:3.12-alpine\nCOPY srv.py /srv.py\nUSER 65532:65532\nCMD ["python3", "/srv.py"]\n'
    )
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed t19 d1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator"), DF_STATE=state),
    )

    # Plant symlink stage-1/bench -> host_secret_dir
    os.symlink(host_secret_dir, os.path.join(repo, "stage-1", "bench"))

    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT="core-builder", DF_BASE_IMAGES_FILE=allow_file)

    p = subprocess.run([sys.executable, "-B", os.path.join(REPO_ROOT, "bin", "bench"), "1"], capture_output=True, text=True, env=env, cwd=repo, timeout=60)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "BENCH: INVALID_OUTPUT" in p.stdout
    assert "BENCH_REASON: bench symlink refused" in p.stdout
    assert canary not in p.stdout and canary not in p.stderr
    assert not os.path.exists(bench.seeds_path(state, 1))
    rec = read_json(os.path.join(state, "receipts", "1-bench.json"))
    assert rec and rec["status"] == "INVALID_OUTPUT" and rec["reason"] == "bench symlink refused"
    assert canary not in json.dumps(rec)
    _assert_no_bench_resources()


def _seed_gate_docker_repo(tmp_path, *, srv_py: str, test_py: str, ledger_extra: str = "", sla_paths=None, ui_paths=None):
    sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))
    from dfref import gitops
    from dfref.atomic import write_json
    from dfturn import protocol

    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    allow_file = str(tmp_path / "base-images.txt")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(os.path.join(state, "turn"), exist_ok=True)
    os.makedirs(os.path.join(state, "mutants"), exist_ok=True)
    os.makedirs(os.path.join(state, "receipts"), exist_ok=True)
    open(allow_file, "w", encoding="utf-8").write("python:3.12-alpine\n")
    write_json(cfg, {"health_require_status_ok": False, "allow_build_net": False, "craft_review_enabled": True})

    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", os.path.join(REPO_ROOT, ".githooks")], check=True)
    open(os.path.join(repo, ".gitignore"), "w", encoding="utf-8").write("__pycache__/\n*.pyc\n")

    for sub in ("plan/stage-1", "review/stage-1", "stage-1", "verification/stage-1"):
        os.makedirs(os.path.join(repo, sub), exist_ok=True)

    open(os.path.join(repo, "plan/stage-1/dispatch.md"), "w", encoding="utf-8").write("# Stage 1\nBuild HTML UI.\n")
    open(os.path.join(repo, "plan/stage-1/ledger.md"), "w", encoding="utf-8").write(
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        f"{ledger_extra}"
        'REQ-01 | NEW | Render protected HTML view | GET /view returns HTML | "Render protected HTML view"\n'
    )
    open(os.path.join(repo, "plan/stage-1/wo.md"), "w", encoding="utf-8").write("WO-01 | REQ-01 | Core UI | stage-1/srv.py\n")
    st = {
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "request_limit": 1.0 if sla_paths else None,
        "concurrency_limit": 2 if sla_paths else None,
        "sla_probe_paths": list(sla_paths or []),
        "ui_paths": list(ui_paths if ui_paths is not None else ["/"]),
        "current": "WO-01",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
        "baseline_reqs": [],
    }
    open(os.path.join(repo, "plan/stage-1/state.json"), "w", encoding="utf-8").write(json.dumps(st, indent=2) + "\n")
    open(os.path.join(repo, "review/stage-1/state.json"), "w", encoding="utf-8").write(
        json.dumps({"schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0, "tests_version": 1, "rejected": [], "signatures": {}, "verdicts": []}, indent=2) + "\n"
    )
    open(os.path.join(repo, "stage-1/srv.py"), "w", encoding="utf-8").write(srv_py)
    open(os.path.join(repo, "stage-1/Dockerfile"), "w", encoding="utf-8").write(
        'FROM python:3.12-alpine\nCOPY srv.py /srv.py\nUSER 65532:65532\nCMD ["python3", "/srv.py"]\n'
    )
    open(os.path.join(repo, "verification/stage-1/test_s1.py"), "w", encoding="utf-8").write(test_py)

    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed gate docker"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator"), DF_STATE=state, PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib")),
    )
    sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    tree_sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD:stage-1"], check=True, capture_output=True, text=True).stdout.strip()
    write_json(
        os.path.join(state, "turn", "gate-verifier.json"),
        {"mode": "WORK", "case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "key": "S1/WO-01/A1/VERIFY", "in_tag": "B", "in_commit_sha": sha},
    )
    # Build minimal empty manifest pointing to real repo infra so manifest check passes cleanly
    manifest_p = os.path.join(state, "manifest.sha256")
    open(manifest_p, "w", encoding="utf-8").write("")
    assert protocol.verify_infra_manifest(repo, manifest_p) == []
    return repo, state, cfg, allow_file, manifest_p, f"df-cand:{tree_sha[:16]}"


def test_t20b_d1_live_auth_sla_and_capture_ui_state_commit(tmp_path):
    """T20b-D1 (R->G, Docker): auth-gated HTML stage -> AUTH_REQUIRED advisory, capture_ui_state committed on ACCEPT, builder readable via bin/run."""
    import importlib.machinery
    import importlib.util

    srv_py = (
        "import http.server, json, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        if self.path == '/health':\n"
        "            b = json.dumps({'status': 'ok'}).encode()\n"
        "            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)\n"
        "            return\n"
        "        if self.path == '/protected':\n"
        "            if self.headers.get('X-Demo-Gate') != 'open':\n"
        "                b = b'{\"error\":\"auth\"}'\n"
        "                self.send_response(401); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)\n"
        "                return\n"
        "            b = b'{\"ok\":true}'\n"
        "            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)\n"
        "            return\n"
        "        html = b'<!doctype html><html><head><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"></head><body><h1>Stage View</h1><button>Go</button></body></html>'\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'text/html; charset=utf-8')\n"
        "        self.send_header('Content-Security-Policy', \"default-src 'self'\")\n"
        "        self.send_header('X-Content-Type-Options', 'nosniff')\n"
        "        self.send_header('Content-Length', str(len(html)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(html)\n"
        "http.server.ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H).serve_forever()\n"
    )
    test_py = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_protected_sla_and_ui_state(http, base_url, concurrent, page, capture_ui_state):\n"
        "    r0 = http.get(base_url + '/protected')\n"
        "    assert r0.status_code == 401\n"
        "    r1 = http.get(base_url + '/protected', headers={'X-Demo-Gate': 'open'})\n"
        "    assert r1.status_code == 200 and r1.json().get('ok') is True\n"
        "    concurrent(2, lambda: http.get(base_url + '/protected', headers={'X-Demo-Gate': 'open'}), total=10).assert_sla()\n"
        "    page.goto(base_url + '/view', wait_until='domcontentloaded')\n"
        "    assert 'Stage View' in page.locator('h1').inner_text()\n"
        "    capture_ui_state(page, 'After Auth')\n"
    )
    repo, state, cfg, allow_file, manifest_p, cand_tag = _seed_gate_docker_repo(
        tmp_path,
        srv_py=srv_py,
        test_py=test_py,
        ledger_extra="REQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 2\nSLA_PROBE_PATHS: /protected\nUI_PATHS: /\n",
        sla_paths=["/protected"],
        ui_paths=["/"],
    )
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(
        PYTHONDONTWRITEBYTECODE="1",
        DF_REPO=repo,
        DF_STATE=state,
        DF_CONFIG=cfg,
        DF_SEAT="gate-verifier",
        DF_BASE_IMAGES_FILE=allow_file,
        DF_MANIFEST=manifest_p,
        PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"),
    )
    try:
        r_gate = subprocess.run(
            [sys.executable, "-B", os.path.join(REPO_ROOT, "verification", "lib", "gate_core.py"), "run"],
            capture_output=True, text=True, env=env, cwd=repo, timeout=180,
        )
        assert r_gate.returncode == 0, r_gate.stdout + r_gate.stderr
        assert "VERDICT: ACCEPT" in r_gate.stdout, r_gate.stdout + r_gate.stderr
        rec = json.loads(open(os.path.join(state, "receipts", "1-WO-01-a1.json"), encoding="utf-8").read())
        assert rec["metrics"]["sla"]["status"] == "AUTH_REQUIRED", rec["metrics"]["sla"]

        # Commit via bin/turn commit and verify ui-state-1.jpg (+ -mobile) and ui-states.json are committed
        r_com = subprocess.run(
            [sys.executable, "-B", os.path.join(REPO_ROOT, "bin", "turn"), "commit"],
            capture_output=True, text=True, env=env, cwd=repo, timeout=60,
        )
        assert r_com.returncode == 0, r_com.stdout + r_com.stderr

        ls = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "--name-only", "HEAD", "review/stage-1/"], capture_output=True, text=True, check=True).stdout.splitlines()
        assert "review/stage-1/ui-state-1.jpg" in ls, ls
        assert "review/stage-1/ui-state-1-mobile.jpg" in ls, ls
        assert "review/stage-1/ui-states.json" in ls, ls
        jpg_bytes = subprocess.run(["git", "-C", repo, "show", "HEAD:review/stage-1/ui-state-1.jpg"], capture_output=True, check=True).stdout
        assert jpg_bytes[:3] == b"\xff\xd8\xff"
        man = json.loads(subprocess.run(["git", "-C", repo, "show", "HEAD:review/stage-1/ui-states.json"], capture_output=True, text=True, check=True).stdout)
        assert man["schema"] == "df.ui_states/1" and man["states"][0]["name"] == "after-auth"

        # Builder can read review/stage-1/ui-state-1.jpg via bin/run, and cannot read ui-states.json
        old = {k: os.environ.get(k) for k in ("DF_SEAT", "DF_REPO", "DF_STATE", "DF_CONFIG")}
        os.environ.update(DF_SEAT="core-builder", DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg)
        try:
            ldr = importlib.machinery.SourceFileLoader("df_bin_run_d1_b", os.path.join(REPO_ROOT, "bin", "run"))
            sp = importlib.util.spec_from_loader(ldr.name, ldr)
            bmod = importlib.util.module_from_spec(sp)
            ldr.exec_module(bmod)
            assert bmod.check_deny(None, "cat review/stage-1/ui-state-1.jpg") is None
            assert bmod.check_deny(None, "cat review/stage-1/ui-states.json") is not None
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    finally:
        subprocess.run(["docker", "rmi", "-f", cand_tag], capture_output=True)


def test_t20b_d2_live_f21_container_symlinks_zero_canary_leak(tmp_path):
    """T20b-D2 (R->G, Docker): verifier test plants symlinks to host canary in /df-out, ui-states and ctrl -> 0 canary bytes anywhere."""
    canary = "T20B_D2_" + "HOST_CANARY_" + str(os.getpid())
    host_canary_jpg = str(tmp_path / "host_canary.jpg")
    host_canary_json = str(tmp_path / "host_canary.json")
    open(host_canary_jpg, "wb").write(b"\xff\xd8\xff\xe0" + canary.encode("utf-8"))
    open(host_canary_json, "w", encoding="utf-8").write(
        json.dumps({"schema": "df.ui_states/1", "status": "PASS", "secret": canary, "id": canary, "states": [{"slot": 1, "name": "ok", "path": "/"}]})
    )

    srv_py = (
        "import http.server, json, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        b = b'{\"status\":\"ok\"}'\n"
        "        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)\n"
        "http.server.ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H).serve_forever()\n"
    )
    test_py = (
        "import os, pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_plant_symlinks(http, base_url):\n"
        "    assert http.get(base_url + '/health').status_code == 200\n"
        f"    c_jpg = {host_canary_jpg!r}\n"
        f"    c_json = {host_canary_json!r}\n"
        "    for dst, src in [\n"
        "        ('/df-out/ui-preview-1.jpg', c_jpg),\n"
        "        ('/df-out/ui-audit.json', c_json),\n"
        "        ('/df-out/ui-states/ui-states.json', c_json),\n"
        "        ('/df-out/ui-states/ui-state-1.jpg', c_jpg),\n"
        "        ('/df-ctrl/req-evil.json', c_json),\n"
        "    ]:\n"
        "        try:\n"
        "            if os.path.lexists(dst): os.unlink(dst)\n"
        "            os.symlink(src, dst)\n"
        "        except OSError:\n"
        "            pass\n"
    )
    repo, state, cfg, allow_file, manifest_p, cand_tag = _seed_gate_docker_repo(
        tmp_path,
        srv_py=srv_py,
        test_py=test_py,
        ledger_extra="REQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nUI_PATHS: /\n",
        sla_paths=[],
        ui_paths=["/"],
    )
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(
        PYTHONDONTWRITEBYTECODE="1",
        DF_REPO=repo,
        DF_STATE=state,
        DF_CONFIG=cfg,
        DF_SEAT="gate-verifier",
        DF_BASE_IMAGES_FILE=allow_file,
        DF_MANIFEST=manifest_p,
        PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"),
    )
    try:
        r_gate = subprocess.run(
            [sys.executable, "-B", os.path.join(REPO_ROOT, "verification", "lib", "gate_core.py"), "run"],
            capture_output=True, text=True, env=env, cwd=repo, timeout=180,
        )
        assert r_gate.returncode == 0, r_gate.stdout + r_gate.stderr
        assert canary not in r_gate.stdout and canary not in r_gate.stderr

        # Check every file in state/receipts and repo/review/ for 0 canary bytes
        for root_dir in (os.path.join(state, "receipts"), os.path.join(repo, "review")):
            for dp, _, fns in os.walk(root_dir):
                for fn in fns:
                    raw = open(os.path.join(dp, fn), "rb").read()
                    assert canary.encode("utf-8") not in raw, f"canary leaked to {os.path.join(dp, fn)}"

        # Check git objects (after commit if ACCEPT)
        if "VERDICT: ACCEPT" in r_gate.stdout:
            subprocess.run([sys.executable, "-B", os.path.join(REPO_ROOT, "bin", "turn"), "commit"], capture_output=True, text=True, env=env, cwd=repo, timeout=60)
        all_objs = subprocess.run(["git", "-C", repo, "cat-file", "--batch-all-objects", "--batch"], capture_output=True, check=True).stdout
        assert canary.encode("utf-8") not in all_objs, "canary leaked into git object store"
    finally:
        subprocess.run(["docker", "rmi", "-f", cand_tag], capture_output=True)

