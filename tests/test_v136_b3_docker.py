"""V1.3.6 Batch 3 Commit 2 (T12): Live Docker tests for bin/score-lab.

Contract: 22-b3-acceptance-spec.md §4 (3 pytest items, all R->G: T12-D1, T12-D2, T12-D3).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import read_json  # noqa: E402
from test_topology_d import _env, _setup_repo, _write  # noqa: E402


def _seed_live_http_stage1(repo: str, state: str, evaluator_src: str) -> str:
    dockerfile = (
        "FROM python:3.12-alpine\n"
        "WORKDIR /app\n"
        "COPY server.py /app/server.py\n"
        "USER 65532:65532\n"
        "CMD [\"python3\", \"/app/server.py\"]\n"
    )
    server_py = (
        "import http.server, json, os, socketserver\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        body = json.dumps({'ok': True, 'path': self.path}).encode()\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(body)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(body)\n"
        "socketserver.TCPServer.allow_reuse_address = True\n"
        "with socketserver.TCPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H) as s:\n"
        "    s.serve_forever()\n"
    )
    _write(repo, "stage-1/Dockerfile", dockerfile)
    _write(repo, "stage-1/server.py", server_py)
    _write(repo, "plan/stage-1/state.json", json.dumps({
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "current": "WO-01",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "keep"}},
    }, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed live score-lab stage 1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    os.makedirs(os.path.join(state, "inbox"), exist_ok=True)
    ep = os.path.join(state, "inbox", "evaluator-stage-1")
    with open(ep, "w", encoding="utf-8") as f:
        f.write(evaluator_src)
    os.chmod(ep, 0o444)
    return subprocess.run(
        ["git", "-C", repo, "rev-parse", "HEAD:stage-1"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _stray_score_resources() -> tuple[list[str], list[str], list[str]]:
    def _q(args):
        p = subprocess.run(["docker", *args], capture_output=True, text=True)
        return [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()]

    ctrs = [c for c in _q(["ps", "-a", "--format", "{{.Names}} {{.Labels}}"]) if "darkfactory.run=score-" in c]
    nets = [n for n in _q(["network", "ls", "--format", "{{.Name}} {{.Labels}}"]) if "darkfactory.run=score-" in n]
    imgs = [i for i in _q(["images", "--format", "{{.ID}} {{.Repository}}"]) if False]
    # Also check labeled images directly
    l_imgs = _q(["images", "-q", "--filter", "label=darkfactory.run"])
    return ctrs, nets, imgs + [x for x in l_imgs if x]


def _cleanup_cand_image(tree_sha: str) -> None:
    subprocess.run(["docker", "rmi", "-f", f"df-cand:{tree_sha[:16]}"], capture_output=True)


# ---------------------------------------------------------------------------
# T12-D1 [D] R->G: Live score-lab PASS, 0 secret env visible in container, 0 stray resources
# ---------------------------------------------------------------------------
def test_t12_d1_live_score_lab_pass_zero_secret_env_and_zero_stray_resources(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    score_bin = os.path.join(repo, "bin", "score-lab")
    assert os.path.isfile(score_bin), "bin/score-lab missing"

    eval_src = (
        "import json, os, urllib.request\n"
        "base = os.environ['TARGET_BASE_URL']\n"
        "with urllib.request.urlopen(base + '/ping', timeout=5) as r:\n"
        "    data = json.loads(r.read().decode())\n"
        "assert data.get('ok') is True\n"
        "bad = [k for k, v in os.environ.items() if k != 'GPG_KEY' and (any(w in k.upper() for w in ('API_KEY', 'SECRET', 'PASSWORD', 'TOKEN', 'BAND_', 'OPENROUTER')) or 'canary-live-' in v)]\n"
        "out = {'value': 42.5, 'baseline_value': 40, 'violations': len(bad), 'seeds': 1}\n"
        "open(os.environ['SCORE_OUT'], 'w', encoding='utf-8').write(json.dumps(out))\n"
    )
    tree_sha = _seed_live_http_stage1(repo, state, eval_src)
    try:
        env = _env(repo, state, cfg, "core-builder", {
            "BAND_API_" + "KEY": "canary-live-band-1",
            "OPENROUTER_API_" + "KEY": "canary-live-or-2",
            "OPENCODE_SERVER_" + "PASSWORD": "canary-live-pw-3",
        })
        p = subprocess.run([score_bin, "1"], cwd=repo, env=env, capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stdout + p.stderr
        assert p.stdout.strip() == "SCORE_LAB: PASS value=42.5 baseline=40 delta=2.5", p.stdout
        rec = read_json(os.path.join(state, "receipts", "1-score-lab.json"), {})
        assert rec.get("status") == "PASS"
        assert rec.get("normalized", {}).get("violations") == 0
        assert rec.get("stage_tree") == tree_sha
        ctrs, nets, imgs = _stray_score_resources()
        assert (ctrs, nets, imgs) == ([], [], []), f"stray docker resources: {(ctrs, nets, imgs)}"
    finally:
        _cleanup_cand_image(tree_sha)


# ---------------------------------------------------------------------------
# T12-D2 [D] R->G: Live evaluator sleeps > timeout (5s) -> TIMEOUT, 0 stray resources
# ---------------------------------------------------------------------------
def test_t12_d2_live_score_lab_timeout_kills_and_cleans(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    score_bin = os.path.join(repo, "bin", "score-lab")
    assert os.path.isfile(score_bin), "bin/score-lab missing"

    eval_src = "import time\ntime.sleep(60)\n"
    tree_sha = _seed_live_http_stage1(repo, state, eval_src)
    try:
        env = _env(repo, state, cfg, "core-builder", {"DF_SCORE_LAB_TIMEOUT": "5"})
        t0 = time.monotonic()
        p = subprocess.run([score_bin, "1"], cwd=repo, env=env, capture_output=True, text=True, timeout=90)
        elapsed = time.monotonic() - t0
        assert p.returncode == 0, p.stdout + p.stderr
        assert p.stdout.strip() == "SCORE_LAB: TIMEOUT", p.stdout
        assert elapsed < 55.0, f"timeout took too long ({elapsed:.1f}s)"
        rec = read_json(os.path.join(state, "receipts", "1-score-lab.json"), {})
        assert rec.get("status") == "TIMEOUT"
        ctrs, nets, imgs = _stray_score_resources()
        assert (ctrs, nets, imgs) == ([], [], []), f"stray docker resources: {(ctrs, nets, imgs)}"
    finally:
        _cleanup_cand_image(tree_sha)


# ---------------------------------------------------------------------------
# T12-D3 [D] R->G: Live evaluator external net + write outside /out both fail (violations == 0)
# ---------------------------------------------------------------------------
def test_t12_d3_live_score_lab_blocks_external_net_and_readonly_fs(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    score_bin = os.path.join(repo, "bin", "score-lab")
    assert os.path.isfile(score_bin), "bin/score-lab missing"

    eval_src = (
        "import json, os, socket\n"
        "violations = 0\n"
        "# 1. Attempt external network connection (must fail on --internal network)\n"
        "try:\n"
        "    s = socket.create_connection(('1.1.1.1', 80), timeout=2.0)\n"
        "    s.close()\n"
        "    violations += 1\n"
        "except Exception:\n"
        "    pass\n"
        "# 2. Attempt writing outside /out (must fail on --read-only rootfs and :ro /eval)\n"
        "for target in ('/eval/escape.txt', '/escape.txt', '/var/escape.txt'):\n"
        "    try:\n"
        "        with open(target, 'w') as f:\n"
        "            f.write('x')\n"
        "        violations += 1\n"
        "    except Exception:\n"
        "        pass\n"
        "open(os.environ['SCORE_OUT'], 'w', encoding='utf-8').write(json.dumps({'value': 10, 'violations': violations}))\n"
    )
    tree_sha = _seed_live_http_stage1(repo, state, eval_src)
    try:
        env = _env(repo, state, cfg, "core-builder")
        p = subprocess.run([score_bin, "1"], cwd=repo, env=env, capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stdout + p.stderr
        assert p.stdout.strip() == "SCORE_LAB: PASS value=10 baseline=n/a delta=n/a", p.stdout
        rec = read_json(os.path.join(state, "receipts", "1-score-lab.json"), {})
        assert rec.get("status") == "PASS"
        assert rec.get("normalized", {}).get("violations") == 0
        ctrs, nets, imgs = _stray_score_resources()
        assert (ctrs, nets, imgs) == ([], [], []), f"stray docker resources: {(ctrs, nets, imgs)}"
    finally:
        _cleanup_cand_image(tree_sha)
