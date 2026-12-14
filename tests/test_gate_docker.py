import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops
from dfturn.protocol import parse_header


def _write(repo: str, rel: str, text: str) -> None:
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _setup_repo(tmp_path):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "logs/gate", "preflight"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({
            "turn_budget_s": 1200,
            "reinject_cap": {"lead-architect": 3, "core-builder": 2, "gate-verifier": 2},
            "defer_cap": 3,
        }, f)

    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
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
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init docker gate test"], check=True, env=env)
    return repo, state, cfg


def _env(repo: str, state: str, cfg: str, seat: str) -> dict:
    e = dict(os.environ)
    e.update({
        "DF_REPO": repo,
        "DF_STATE": state,
        "DF_CONFIG": cfg,
        "DF_MANIFEST": os.path.join(state, "no-manifest"),
        "DF_SEAT": seat,
    })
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


def _run_gate(repo, state, cfg) -> tuple[int, str, dict]:
    p = subprocess.run(
        [os.path.join(repo, "verification", "gate.sh"), "run"],
        text=True, capture_output=True, cwd=repo, env=_env(repo, state, cfg, "gate-verifier"),
    )
    out = p.stdout + "\n" + p.stderr
    turn = json.load(open(os.path.join(state, "turn", "gate-verifier.json"), encoding="utf-8"))
    rc_path = os.path.join(state, "receipts", f"{turn['stage']}-{turn['wo']}-a{turn['attempt']}.json")
    rc = json.load(open(rc_path, encoding="utf-8")) if os.path.isfile(rc_path) else {}
    return p.returncode, out, rc


def _bootstrap_to_verify(tmp_path, *, ledger_text: str, wo_text: str, test_file_rel: str, test_code: str, service_files: dict[str, str], dispatch_text: str = "Build service"):
    repo, state, cfg = _setup_repo(tmp_path)
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", dispatch_text)
    _write(repo, "plan/stage-1/ledger.md", ledger_text)
    _write(repo, "plan/stage-1/wo.md", wo_text)
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt", msg_wt)
    _write(repo, test_file_rel, test_code)
    _stamp_test_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr)["commit_sha"])

    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr", msg_tr)
    assert res_b["outcome"] == "SEND"
    _confirm(repo, state, cfg, "lead-architect", res_b["commit"])

    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", res_b["message"])
    for rel, content in service_files.items():
        _write(repo, rel, content)
    _stamp_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_ver = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_ver)["commit_sha"])

    res_v = _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v1", msg_ver)
    assert res_v["outcome"] == "WORK"
    return repo, state, cfg


def test_t7_unvendored_dep_fails_docker_build(tmp_path):
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text="INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /health 200 | status 200 | \"health\"\n",
        wo_text="WO-01 | REQ-01 | Health | 200\n",
        test_file_rel="verification/stage-1/test_s1.py",
        test_code="import pytest\n@pytest.mark.req('REQ-01')\ndef test_h(http, base_url):\n    assert http.get(base_url + '/health').status_code == 200\n",
        service_files={"stage-1/Dockerfile": "FROM python:3.12-alpine\nRUN pip install requests\n"},
    )
    rc, out, receipt = _run_gate(repo, state, cfg)
    assert rc == 0, out
    assert receipt["verdict"] == "REJECT"
    assert receipt["exit_codes"]["docker_build"] == 1
    assert receipt["exit_codes"]["airgap_boot"] is None


def test_t8_inline_script_data_uri_csp_playwright_accept(tmp_path):
    app_py = r'''
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
@font-face { font-family: 'InlineFont'; src: url(data:font/woff2;base64,d09GMgABAAAAAA==); }
body { font-family: 'InlineFont', sans-serif; }
</style>
</head>
<body>
<div id="msg">loading</div>
<script>document.getElementById("msg").textContent = "ready-42";</script>
</body>
</html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers(); self.wfile.write(b"ok"); return
        if self.path == "/":
            body = HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src data:")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404); self.end_headers()

HTTPServer(("0.0.0.0", 8080), H).serve_forever()
'''
    test_py = (
        "import pytest\n"
        "from playwright.sync_api import expect\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_ui(page, base_url):\n"
        "    resp = page.goto(base_url + '/')\n"
        "    assert resp.status == 200\n"
        "    expect(page.locator('#msg')).to_have_text('ready-42')\n"
    )
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text="INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | Home renders ready-42 | Playwright checks #msg | \"home\"\n",
        wo_text="WO-01 | REQ-01 | Render home | ready-42\n",
        test_file_rel="verification/stage-1/test_ui.py",
        test_code=test_py,
        service_files={
            "stage-1/app.py": app_py,
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n',
        },
    )
    rc, out, receipt = _run_gate(repo, state, cfg)
    assert rc == 0, out
    assert receipt["exit_codes"]["isolated_suite"] == 0, out
    assert receipt["metrics"]["mutants"]["M1"] == "killed", out


def test_t9_external_host_and_t10_duplicate_tree_escalate(tmp_path):
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text="INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | Page | no CDN | \"page\"\n",
        wo_text="WO-01 | REQ-01 | Page | no CDN\n",
        test_file_rel="verification/stage-1/test_s1.py",
        test_code="import pytest\n@pytest.mark.req('REQ-01')\ndef test_p(http, base_url):\n    assert http.get(base_url + '/').status_code == 200\n",
        service_files={
            "stage-1/index.html": '<script src="https://cdn.example.net/app.js"></script>\n',
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY index.html /index.html\nCMD ["python3", "-m", "http.server", "8080"]\n',
        },
    )
    rc, out, receipt1 = _run_gate(repo, state, cfg)
    assert rc == 0, out
    assert receipt1["verdict"] == "REJECT"
    assert receipt1["exit_codes"]["static_scan"] == 1
    assert receipt1["route"] == "REPAIR"

    _write(repo, "review/VERDICT.md", open(os.path.join(repo, "review/VERDICT.md")).read() + "- Remove external CDN script from index.html\n")
    rc_c, out_c = _commit(repo, state, cfg, "gate-verifier")
    assert rc_c == 0, out_c
    msg_rep = _extract_msg(out_c)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_rep)["commit_sha"])

    _preturn(repo, state, cfg, "core-builder", "@gate-verifier", "m-rep", msg_rep)
    _stamp_preflight(repo, state, 1)
    rc_b, out_b = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc_b == 0, out_b
    msg_v2 = _extract_msg(out_b)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_v2)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v2", msg_v2)
    rc2, out2, receipt2 = _run_gate(repo, state, cfg)
    assert rc2 == 0, out2
    assert receipt2["verdict"] == "REJECT"
    assert receipt2["route"] == "ESCALATE"
    assert receipt2["reason"] == "TREE"
    assert receipt2["exit_codes"]["docker_build"] is None


def test_t11_mutation_survival_and_zero_traffic(tmp_path):
    app_py = (
        "import json\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): return\n"
        "    def do_GET(self):\n"
        "        body = json.dumps({'val': 10, 'extra': 'abc'}).encode()\n"
        "        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(body)\n"
        "HTTPServer(('0.0.0.0', 8080), H).serve_forever()\n"
    )
    weak_test = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_weak(http, base_url):\n"
        "    r = http.get(base_url + '/data')\n"
        "    assert r.status_code == 200\n"
    )
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text="INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /data returns val=10 | json val==10 | \"data\"\n",
        wo_text="WO-01 | REQ-01 | Data endpoint | returns val=10\n",
        test_file_rel="verification/stage-1/test_data.py",
        test_code=weak_test,
        service_files={
            "stage-1/app.py": app_py,
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n',
        },
    )
    _, out1, rc1 = _run_gate(repo, state, cfg)
    assert rc1["verdict"] == "MUTANT_SURVIVED", out1
    assert rc1["metrics"]["mutants"]["M1"] == "killed"
    assert rc1["metrics"]["mutants"]["M2"] == "survived"

    _, out2, rc2 = _run_gate(repo, state, cfg)
    assert rc2["verdict"] == "MUTANT_SURVIVED", out2

    strong_test = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_weak(http, base_url):\n"
        "    r = http.get(base_url + '/data')\n"
        "    assert r.status_code == 200\n"
        "    d = r.json()\n"
        "    assert d['val'] == 10 and d['extra'] == 'abc'\n"
    )
    _write(repo, "verification/stage-1/test_data.py", strong_test)
    _, out3, rc3 = _run_gate(repo, state, cfg)
    assert rc3["verdict"] == "ACCEPT", out3
    assert rc3["tests_source"] == "worktree-after-mutant"


def test_t14_scratch_tcp_http_and_scratch_cli(tmp_path):
    go_http_main = """package main
import (
  "encoding/json"
  "net/http"
)
func main() {
  http.HandleFunc("/ping", func(w http.ResponseWriter, r *http.Request) {
    w.Header().Set("Content-Type", "application/json")
    _ = json.NewEncoder(w).Encode(map[string]any{"ok": true, "n": 7})
  })
  _ = http.ListenAndServe(":8080", nil)
}
"""
    go_http_df = """FROM golang:1.23-alpine AS build
WORKDIR /src
COPY main.go /src/main.go
RUN CGO_ENABLED=0 go build -o /out/srv main.go
FROM scratch
COPY --from=build /out/srv /srv
ENTRYPOINT ["/srv"]
"""
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path / "http_scratch",
        ledger_text="INTERFACE: http\nHEALTH: tcp\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /ping returns ok=true, n=7 | json check | \"ping\"\n",
        wo_text="WO-01 | REQ-01 | Ping | ok=true\n",
        test_file_rel="verification/stage-1/test_ping.py",
        test_code="""import pytest

@pytest.mark.req('REQ-01')
def test_ping(http, base_url):
    r = http.get(base_url + '/ping')
    assert r.status_code == 200
    d = r.json()
    assert d['ok'] is True and d['n'] == 7
""",
        service_files={"stage-1/main.go": go_http_main, "stage-1/Dockerfile": go_http_df},
    )
    _, out_h, rc_h = _run_gate(repo, state, cfg)
    assert rc_h["verdict"] == "ACCEPT", out_h

    go_cli_main = """package main
import (
  "fmt"
  "os"
)
func main() {
  if len(os.Args) > 1 && os.Args[1] == "--version" {
    fmt.Println("v1.0")
    return
  }
  fmt.Println("line1: 42")
  fmt.Println("line2: done")
}
"""
    go_cli_df = """FROM golang:1.23-alpine AS build
WORKDIR /src
COPY main.go /src/main.go
RUN CGO_ENABLED=0 go build -o /out/cli main.go
FROM scratch
COPY --from=build /out/cli /cli
ENTRYPOINT ["/cli"]
"""
    repo2, state2, cfg2 = _bootstrap_to_verify(
        tmp_path / "cli_scratch",
        ledger_text="INTERFACE: cli\nHEALTH: --version\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | CLI prints line1: 42 and line2: done | run_cli | \"cli\"\n",
        wo_text="WO-01 | REQ-01 | CLI | prints two lines\n",
        test_file_rel="verification/stage-1/test_cli.py",
        test_code="""import pytest

@pytest.mark.req('REQ-01')
def test_cli(run_cli):
    code, out, err = run_cli(['run'])
    assert code == 0
    assert out.strip().splitlines() == ['line1: 42', 'line2: done']
""",
        service_files={"stage-1/main.go": go_cli_main, "stage-1/Dockerfile": go_cli_df},
    )
    _, out_c, rc_c = _run_gate(repo2, state2, cfg2)
    assert rc_c["verdict"] == "ACCEPT", out_c


def test_t20_verifier_deletes_failing_test_mid_verify_uses_head_and_refuses_commit(tmp_path):
    app_py = (
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): return\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(b'wrong')\n"
        "HTTPServer(('0.0.0.0', 8080), H).serve_forever()\n"
    )
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text="INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET / returns expected | body == expected | \"expected\"\n",
        wo_text="WO-01 | REQ-01 | Root | returns expected\n",
        test_file_rel="verification/stage-1/test_root.py",
        test_code=(
            "import pytest\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_root(http, base_url):\n"
            "    r = http.get(base_url + '/')\n"
            "    assert r.status_code == 200 and r.text == 'expected'\n"
        ),
        service_files={
            "stage-1/app.py": app_py,
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n',
        },
    )
    os.unlink(os.path.join(repo, "verification/stage-1/test_root.py"))
    _, out, receipt = _run_gate(repo, state, cfg)
    assert receipt["verdict"] == "REJECT", out
    assert receipt["tests_source"] == "HEAD"

    _write(repo, "review/VERDICT.md", open(os.path.join(repo, "review/VERDICT.md")).read() + "- GET / returned wrong instead of expected\n")
    rc_c, out_c = _commit(repo, state, cfg, "gate-verifier")
    assert rc_c == 3 and "MUTANT_SURVIVED" in out_c


def test_t13_stage2_baseline_reqs_from_stage1_run_in_stage2_gate(tmp_path):
    app_s1 = """import json
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        if self.path == '/health':
            self.send_response(200); self.end_headers(); self.wfile.write(b'ok'); return
        if self.path == '/v1':
            body = json.dumps({'v': 1, 'k': 'a'}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(body); return
        self.send_response(404); self.end_headers()
HTTPServer(('0.0.0.0', 8080), H).serve_forever()
"""
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text='INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /v1 returns v=1 | json v==1 | "v1"\n',
        wo_text="WO-01 | REQ-01 | v1 endpoint | returns v=1\n",
        test_file_rel="verification/stage-1/test_v1.py",
        test_code="""import pytest

@pytest.mark.req('REQ-01')
def test_v1(http, base_url):
    r = http.get(base_url + '/v1')
    assert r.status_code == 200 and r.json()['v'] == 1 and r.json()['k'] == 'a'
""",
        service_files={
            "stage-1/app.py": app_s1,
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n',
        },
    )
    _, out1, rc1 = _run_gate(repo, state, cfg)
    assert rc1["verdict"] == "ACCEPT", out1
    rc_c, out_c = _commit(repo, state, cfg, "gate-verifier")
    assert rc_c == 0, out_c
    msg_acc = _extract_msg(out_c)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_acc)["commit_sha"])

    res_done = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-acc1", msg_acc)
    assert res_done["outcome"] == "SEND"
    _confirm(repo, state, cfg, "lead-architect", res_done["commit"])

    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d2", "Stage 2: add /v2")
    _write(repo, "plan/stage-2/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | BASELINE | GET /v1 returns v=1 | json v==1 | "s1"\n'
        'REQ-02 | NEW | GET /v2 returns v=2 | json v==2 | "add /v2"\n'
    ))
    _write(repo, "plan/stage-2/wo.md", "WO-01 | REQ-02 | v2 endpoint | returns v=2\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt2 = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt2)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt2", msg_wt2)
    _write(repo, "verification/stage-2/test_v2.py", """import pytest

@pytest.mark.req('REQ-02')
def test_v2(http, base_url):
    r = http.get(base_url + '/v2')
    assert r.status_code == 200 and r.json()['v'] == 2 and r.json()['k'] == 'b'
""")
    _stamp_test_preflight(repo, state, 2)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr2 = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr2)["commit_sha"])

    res_b2 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr2", msg_tr2)
    _confirm(repo, state, cfg, "lead-architect", res_b2["commit"])

    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b2", res_b2["message"])
    app_s2_broken_baseline = """import json
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        if self.path == '/health':
            self.send_response(200); self.end_headers(); self.wfile.write(b'ok'); return
        if self.path == '/v2':
            body = json.dumps({'v': 2, 'k': 'b'}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(body); return
        self.send_response(404); self.end_headers()
HTTPServer(('0.0.0.0', 8080), H).serve_forever()
"""
    _write(repo, "stage-2/app.py", app_s2_broken_baseline)
    _stamp_preflight(repo, state, 2)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_v2 = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_v2)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v2", msg_v2)
    _, out2, rc2 = _run_gate(repo, state, cfg)
    assert rc2["verdict"] == "REJECT", out2
    assert "REQ-01" in rc2["scope"] and "REQ-02" in rc2["scope"]
    assert any("test_v1" in fid for fid in rc2["metrics"]["failing_ids"]), rc2["metrics"]


def test_t9_phase_b_external_request_guard(tmp_path):
    app_py = """from http.server import BaseHTTPRequestHandler, HTTPServer
HTML = '<!doctype html><html><body><div id="x">ok</div><script>fetch("htt"+"ps://"+"cdn.ex"+"ample.net/ping");</script></body></html>'
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        if self.path == '/health':
            self.send_response(200); self.end_headers(); self.wfile.write(b'ok'); return
        body = HTML.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
HTTPServer(('0.0.0.0', 8080), H).serve_forever()
"""
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text='INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | Page makes no external requests | Playwright loads / | "no-ext"\n',
        wo_text="WO-01 | REQ-01 | Home | no external requests\n",
        test_file_rel="verification/stage-1/test_ext.py",
        test_code="""import pytest

@pytest.mark.req('REQ-01')
def test_no_ext(page, base_url):
    resp = page.goto(base_url + '/')
    assert resp.status == 200
    page.wait_for_timeout(300)
""",
        service_files={
            "stage-1/app.py": app_py,
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n',
        },
    )
    rc, out, receipt = _run_gate(repo, state, cfg)
    assert rc == 0, out
    assert receipt["exit_codes"]["static_scan"] == 0, out
    assert receipt["verdict"] == "REJECT", out
    assert receipt["exit_codes"]["isolated_suite"] == 1
    assert "EXTERNAL_REQUEST" in out, out


def test_t11_zero_traffic_returns_weak_tests(tmp_path):
    app_py = """from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'ok')
HTTPServer(('0.0.0.0', 8080), H).serve_forever()
"""
    repo, state, cfg = _bootstrap_to_verify(
        tmp_path,
        ledger_text='INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | Endpoint returns ok | real traffic required | "zero"\n',
        wo_text="WO-01 | REQ-01 | Endpoint | returns ok\n",
        test_file_rel="verification/stage-1/test_zero.py",
        test_code="""import pytest

@pytest.mark.req('REQ-01')
def test_never_calls_sut():
    assert 1 + 1 == 2
""",
        service_files={
            "stage-1/app.py": app_py,
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n',
        },
    )
    rc, out, receipt = _run_gate(repo, state, cfg)
    assert rc == 0, out
    assert receipt["verdict"] == "WEAK_TESTS", out
    assert receipt["route"] == "ESCALATE", out
    assert receipt["reason"] == "WEAK_TESTS", out
    assert receipt["metrics"]["requests_seen"] == 0


def test_t12_organizer_check_http_localhost_curl_jq_and_cli_scratch(tmp_path):
    # 1. HTTP candidate verified with curl localhost:8080 + jq inside df-runner:v1
    app_py = """import json
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): return
    def do_GET(self):
        if self.path == '/health':
            body = json.dumps({'ok': True, 'v': '1.3.3'}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/info':
            body = json.dumps({'service': 'jolasa', 'ok': True}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404); self.end_headers()
HTTPServer(('0.0.0.0', 8080), H).serve_forever()
"""
    org_http_cmd = "curl -fsS http://localhost:8080/health | jq -e '.ok == true'"
    repo_h, state_h, cfg_h = _bootstrap_to_verify(
        tmp_path / "http",
        ledger_text=(
            "INTERFACE: http\n"
            "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
            f"ORGANIZER_CHECK: {org_http_cmd}\n"
            'REQ-01 | NEW | GET /health returns ok true | http get /health | "health"\n'
        ),
        wo_text="WO-01 | REQ-01 | Health | GET /health returns 200\n",
        test_file_rel="verification/stage-1/test_org_http.py",
        test_code="""import pytest

@pytest.mark.req('REQ-01')
def test_health(http, base_url):
    r = http.get(base_url + '/health')
    assert r.status_code == 200 and r.json().get('ok') is True
    r2 = http.get(base_url + '/info')
    assert r2.status_code == 200 and r2.json().get('service') == 'jolasa' 
""",
        service_files={
            "stage-1/app.py": app_py,
            "stage-1/Dockerfile": 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n',
        },
        dispatch_text=f"Build HTTP service.\nOrganizer check: {org_http_cmd}\n",
    )
    rc_h, out_h, receipt_h = _run_gate(repo_h, state_h, cfg_h)
    assert rc_h == 0, out_h
    assert receipt_h["verdict"] == "ACCEPT", out_h
    assert receipt_h["metrics"]["organizer_checks_ok"] is True

    # 2. CLI static Go binary in FROM scratch verified via ORGANIZER_CHECK + df-execd
    main_go = r"""package main
import (
    "fmt"
    "os"
)
func main() {
    if len(os.Args) > 1 && os.Args[1] == "--version" {
        fmt.Println(`{"version":"1.3.3"}`)
        return
    }
    if len(os.Args) > 1 && os.Args[1] == "--fail" {
        os.Exit(2)
    }
    fmt.Println("usage: mycli [--version|--help]")
}
"""
    dockerfile_scratch = (
        "FROM golang:1.23-alpine AS build\n"
        "WORKDIR /src\n"
        "COPY go.mod main.go /src/\n"
        "RUN CGO_ENABLED=0 GOOS=linux go build -o /mycli /src/main.go\n"
        "FROM scratch\n"
        "COPY --from=build /mycli /mycli\n"
        'ENTRYPOINT ["/mycli"]\n'
    )
    org_cli_cmd = "mycli --version | jq -e '.version == \"1.3.3\"'"
    repo_c, state_c, cfg_c = _bootstrap_to_verify(
        tmp_path / "cli_scratch",
        ledger_text=(
            "INTERFACE: cli\n"
            "HEALTH: --help\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
            f"ORGANIZER_CHECK: {org_cli_cmd}\n"
            'REQ-01 | NEW | mycli prints version JSON | mycli --version | "version"\n'
        ),
        wo_text="WO-01 | REQ-01 | CLI version | mycli --version\n",
        test_file_rel="verification/stage-1/test_org_cli.py",
        test_code="""import json, pytest

@pytest.mark.req('REQ-01')
def test_cli_version(run_cli):
    rc_v, out_v, _ = run_cli(["--version"])
    assert rc_v == 0
    assert json.loads(out_v)["version"] == "1.3.3"
    rc_b, _, _ = run_cli(["--fail"])
    assert rc_b != 0
""",
        service_files={
            "stage-1/go.mod": "module mycli\n\ngo 1.23\n",
            "stage-1/main.go": main_go,
            "stage-1/Dockerfile": dockerfile_scratch,
        },
        dispatch_text=f"Build CLI tool.\nOrganizer check: {org_cli_cmd}\n",
    )
    rc_c, out_c, receipt_c = _run_gate(repo_c, state_c, cfg_c)
    assert rc_c == 0, out_c
    assert receipt_c["verdict"] == "ACCEPT", out_c
    assert receipt_c["metrics"]["organizer_checks_ok"] is True

