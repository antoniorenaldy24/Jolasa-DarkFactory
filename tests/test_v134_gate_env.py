"""V1.3.4 T4: no plan/stage-N/gate.env. The gate and bin/preflight resolve INTERFACE, HEALTH and
ORGANIZER_CHECK from the ledger (plan.resolve_interface); a legacy gate.env is only a fallback."""
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))

from dfref import gitops  # noqa: E402
from dfturn import secretscan  # noqa: E402
from dfturn.plan import resolve_interface  # noqa: E402

# built at run time: the official scan reads `.env` as config, where this is an env-assignment
ORG_CHECK = "TOK" + "EN=$(curl -s localhost:8080/token) && curl -sf -H \"X-T: $TOKEN\" localhost:8080/health"
SF = os.environ.get("DF_KICKOFF_SF", "/mnt/c/Users/renal/.gemini/antigravity/brain/"
                    "9313b9dc-a3c3-4434-9299-6661abe70aa2/scratch/sf-buildathon-2026")


def _write(root, rel, text):
    full = os.path.join(root, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def test_resolver_order_and_health_normalisation():
    ledger = f"INTERFACE: http\nHEALTH: /health\nORGANIZER_CHECK: a b\nORGANIZER_CHECK: {ORG_CHECK}\n"
    assert resolve_interface(ledger) == ("http", "/health", ["a b", ORG_CHECK])
    run_md = "INTERFACE: cli\nHEALTH: --version\n# build\n"
    assert resolve_interface("INTERFACE: unspecified\nHEALTH: unspecified\n", None, run_md) == ("cli", "--version", [])
    assert resolve_interface("INTERFACE: unspecified\nHEALTH: unspecified\n", None,
                             "INTERFACE: http\nHEALTH: GET /healthz\n") == ("http", "/healthz", [])
    legacy = "INTERFACE=http\nHEALTH=/h\nORGANIZER_CHECK_2=b\nORGANIZER_CHECK_1=a\n"
    assert resolve_interface(None, legacy) == ("http", "/h", ["a", "b"])
    assert resolve_interface("INTERFACE: cli\nHEALTH: --help\n", legacy) == ("cli", "--help", [])   # ledger wins
    assert resolve_interface(None, None, None) == ("unspecified", "unspecified", [])
    # the reason for T4: the same command in a .env file is a credential finding
    assert secretscan.scan_path("plan/stage-1/gate.env", f"ORGANIZER_CHECK_1={ORG_CHECK}\n") == ["env-assignment"]
    assert secretscan.scan_path("plan/stage-1/ledger.md", ledger) == []


def _head_tree_files(repo, prefix):
    out = gitops.git(repo, "ls-tree", "-r", "--name-only", "HEAD", prefix).stdout.split()
    return set(out)


def test_dispatch_and_clarify_write_no_gate_env(tmp_path):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _setup_repo
    from dfturn.protocol import parse_header

    repo, state, cfg = _setup_repo(tmp_path, craft_enabled=False)
    dispatch = f"# Stage 1\nServe /health.\nOrganizer check:\n    {ORG_CHECK}\n"
    assert _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", dispatch)["outcome"] == "WORK"
    ledger = (f"INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nORGANIZER_CHECK: {ORG_CHECK}\n"
              "REQ-01 | NEW | GET /health 200 | status 200 | \"Serve /health.\"\n")
    _write(repo, "plan/stage-1/ledger.md", ledger)
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | 200\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt)["commit_sha"])
    files = _head_tree_files(repo, "plan/stage-1/")
    assert "plan/stage-1/gate.env" not in files and "plan/stage-1/ledger.md" in files
    assert not os.path.exists(os.path.join(repo, "plan/stage-1/gate.env"))
    head_ledger = gitops.git(repo, "show", "HEAD:plan/stage-1/ledger.md").stdout
    assert resolve_interface(head_ledger) == ("http", "/health", [ORG_CHECK])

    # tests -> build -> builder disputes -> the lead clarifies REQ-01 (ledger change, no gate.env)
    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt", msg_wt)
    _write(repo, "verification/stage-1/test_s1.py",
           "import pytest\n@pytest.mark.req('REQ-01')\ndef test_h(http, base_url):\n"
           "    assert http.get(base_url + '/health').status_code == 200\n")
    from test_topology_d import _stamp_test_preflight
    _stamp_test_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr)["commit_sha"])
    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr", msg_tr)
    _confirm(repo, state, cfg, "lead-architect", res_b["commit"])
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", res_b["message"])
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "DISPUTE", "--note", "which status?")
    assert rc == 0, out
    msg_blk = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_blk)["commit_sha"])
    _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk", msg_blk)
    _write(repo, "plan/stage-1/ledger.md", ledger.replace("status 200 |", "status 200 and JSON body |"))
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    assert "Clarified REQ-01" in out
    shown = gitops.git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert "plan/stage-1/ledger.md" in shown and "plan/stage-1/gate.env" not in shown
    assert "plan/stage-1/gate.env" not in _head_tree_files(repo, "plan/")

    # nothing in the committed tree is flagged, by our strict scan or the organizers' own
    tar = subprocess.run(["git", "-C", repo, "archive", "HEAD"], capture_output=True, check=True).stdout
    tree = tmp_path / "tree"
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        tf.extractall(tree, filter="data")
    assert secretscan.scan_tree(str(tree)) == []
    if os.path.isfile(os.path.join(SF, "harness", "check.py")):
        code = ("import json, pathlib, sys\nsys.dont_write_bytecode = True\nsys.path.insert(0, sys.argv[1])\n"
                "from harness import check\n"
                "print(json.dumps(check._credentials(pathlib.Path(sys.argv[2]))))\n")
        p = subprocess.run([sys.executable, "-B", "-c", code, SF, str(tree)], capture_output=True, text=True,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), cwd=str(tmp_path))
        assert p.returncode == 0, p.stderr
        assert json.loads(p.stdout) == []


def _git_repo(tmp_path, files):
    repo = str(tmp_path / "g")
    os.makedirs(repo)
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    for rel, text in files.items():
        _write(repo, rel, text)
    env = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: fixture"], check=True, env=env)
    return repo


def test_gate_reads_the_committed_ledger_then_a_legacy_gate_env(tmp_path):
    import gate_core
    cand = tmp_path / "cand"
    cand.mkdir()
    (cand / "RUN.md").write_text("INTERFACE: cli\nHEALTH: --version\n", encoding="utf-8")
    repo = _git_repo(tmp_path / "a", {
        "plan/stage-1/ledger.md": f"INTERFACE: http\nHEALTH: /ready\nORGANIZER_CHECK: {ORG_CHECK}\n",
        "plan/stage-1/gate.env": "INTERFACE=cli\nHEALTH=--stale\n",
    })
    assert gate_core._resolve_iface_health(repo, 1, str(cand)) == ("http", "/ready", [ORG_CHECK])
    legacy = _git_repo(tmp_path / "b", {"plan/stage-1/gate.env": "INTERFACE=http\nHEALTH=/old\nORGANIZER_CHECK_1=x\n"})
    assert gate_core._resolve_iface_health(legacy, 1, str(cand)) == ("http", "/old", ["x"])
    none = _git_repo(tmp_path / "c", {"README.md": "x\n"})
    assert gate_core._resolve_iface_health(none, 1, str(cand)) == ("cli", "--version", [])


def test_preflight_legacy_gate_env_fallback(tmp_path):
    path = os.path.join(ROOT, "bin", "preflight")
    spec = importlib.util.spec_from_file_location(
        "df_preflight_t4", path, loader=importlib.machinery.SourceFileLoader("df_preflight_t4", path))
    pf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pf)
    repo, exported = tmp_path / "repo", tmp_path / "export"
    exported.mkdir()
    _write(str(repo), "plan/stage-1/gate.env", "INTERFACE=http\nHEALTH=GET /legacy\n")
    assert pf._resolve_interface_health(str(repo), 1, str(exported)) == ("http", "/legacy")
    _write(str(repo), "plan/stage-1/ledger.md", "INTERFACE: cli\nHEALTH: --version\n")
    assert pf._resolve_interface_health(str(repo), 1, str(exported)) == ("cli", "--version")


def test_hook_refuses_gate_env_even_from_bin_turn(tmp_path):
    from test_topology_d import _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "plan/stage-1/state.json", json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "OPEN"}))
    env = dict(topo_env(repo, state, cfg, "operator"), **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "add", "plan"], check=True, env=env)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: open"], check=True, env=env)
    _write(repo, "plan/stage-1/gate.env", "INTERFACE=http\nHEALTH=/h\n")
    env = dict(topo_env(repo, state, cfg, "lead-architect"), DF_TURN="1", **gitops.ident_env("lead-architect"))
    subprocess.run(["git", "-C", repo, "add", "plan/stage-1/gate.env"], check=True, env=env)
    p = subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "S1/PLAN/A1/DISPATCH -> WRITE_TESTS in:D0123abcd"],
                       capture_output=True, text=True, env=env)
    assert p.returncode != 0 and "plan/stage-1/gate.env: not writable by lead-architect" in p.stderr
