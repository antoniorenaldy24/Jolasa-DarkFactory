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
