"""V1.3.4 T5: bin/run denies operator and credential paths for every seat, hands commands an
allowlisted environment, exits 127/126 like a shell, and the adapter is non-dumpable. Paths are
fake (under tmp_path) and environment checks look at variable names only."""
import ast
import os
import re
import subprocess
import sys
import textwrap
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")


@pytest.fixture()
def factory(tmp_path):
    from test_topology_d import _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    fake = tmp_path / "fake"
    for rel in ("opt/darkfactory/seats.env", "home/.local/share/opencode/auth.json", "cfg/opencode/auth.json"):
        (fake / rel).parent.mkdir(parents=True, exist_ok=True)
        (fake / rel).write_text("FAKE_CONTENT_MARKER\n")

    def run(seat, *args, extra=None):
        env = topo_env(repo, state, cfg, seat)
        env.update(extra or {})
        return subprocess.run([os.path.join(repo, "bin", "run"), *args], capture_output=True, text=True,
                              cwd=repo, env=env)
    return repo, fake, run


@pytest.mark.parametrize("seat", SEATS)
def test_operator_and_credential_paths_denied_for_every_seat(factory, seat):
    repo, fake, run = factory
    targets = [
        str(fake / "opt/darkfactory/seats.env"),
        str(fake / "opt/darkfactory"),
        str(fake / "home/.local/share/opencode/auth.json"),
        str(fake / "cfg/opencode/auth.json"),
        "/proc/self/environ",
        "/proc/1/environ",
    ]
    for t in targets:
        r = run(seat, "t1", "--", "cat", t)
        assert r.returncode == 126 and r.stdout.startswith("DENIED:"), (seat, t, r.stdout)
        assert "FAKE_CONTENT_MARKER" not in r.stdout
    r = run(seat, "t2", "-c", f"cat {fake}/opt/darkfactory/seats.env | head -1")
    assert r.returncode == 126 and "FAKE_CONTENT_MARKER" not in r.stdout


def test_a_service_auth_json_stays_readable(factory):
    repo, fake, run = factory
    os.makedirs(os.path.join(repo, "stage-1"), exist_ok=True)
    with open(os.path.join(repo, "stage-1", "auth.json"), "w") as f:
        f.write('{"users": []}\n')
    r = run("core-builder", "t1", "--", "cat", "stage-1/auth.json")
    assert r.returncode == 0 and '{"users": []}' in r.stdout


def _names(stdout):
    return {m.group(1) for m in re.finditer(r"^([A-Za-z_][A-Za-z0-9_]*)=", stdout, re.M)}


def test_commands_get_an_allowlisted_environment(factory):
    repo, fake, run = factory
    parent = {
        "BAND_API_KEY_LEAD_ARCHITECT": "x" * 8, "BAND_API_KEY": "x" * 8, "BAND_REST_URL": "u",
        "BAND_AGENT_ID_CORE_BUILDER": "a", "OPENCODE_MODEL_ID_CORE_BUILDER": "m", "OPENCODE_CONFIG": "c",
        "OPENROUTER_API_KEY": "x" * 8, "GITHUB_TOKEN": "x" * 8, "DF_SOME_TOKEN": "x" * 8,
        "DF_TURN_BUDGET_S": "1200", "DF_ROOM_ID": "r", "DF_HANDLE_CORE_BUILDER": "h",
        "GIT_AUTHOR_NAME": "core-builder", "HTTPS_PROXY": "http://proxy.invalid:3128",
        "RANDOM_VAR": "1", "PYTHONPATH": "/x", "LC_ALL": "C.UTF-8",
    }
    r = run("core-builder", "t1", "--", "env", extra=parent)
    assert r.returncode == 0, r.stdout
    names = _names(r.stdout)
    for gone in ("BAND_API_KEY_LEAD_ARCHITECT", "BAND_API_KEY", "BAND_REST_URL", "BAND_AGENT_ID_CORE_BUILDER",
                 "OPENCODE_MODEL_ID_CORE_BUILDER", "OPENCODE_CONFIG", "OPENROUTER_API_KEY", "GITHUB_TOKEN",
                 "DF_SOME_TOKEN", "RANDOM_VAR", "PYTHONPATH"):
        assert gone not in names, gone
    for kept in ("PATH", "HOME", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "DF_SEAT", "DF_STATE", "DF_REPO",
                 "DF_TURN_BUDGET_S", "DF_ROOM_ID", "DF_HANDLE_CORE_BUILDER", "GIT_AUTHOR_NAME", "HTTPS_PROXY", "LC_ALL"):
        assert kept in names, kept


def test_bin_turn_still_works_through_the_allowlist(tmp_path):
    from test_topology_d import _preturn, _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    assert _preturn(repo, state, cfg, "lead-architect", "@human", "m-1", "Build a service")["outcome"] == "WORK"
    env = topo_env(repo, state, cfg, "lead-architect", {"BAND_API_KEY": "x" * 8, "OPENCODE_CONFIG": "c"})
    r = subprocess.run([os.path.join(repo, "bin", "run"), "begin", "--", "bin/turn", "begin"],
                       capture_output=True, text=True, cwd=repo, env=env)
    assert r.returncode == 0 and "Traceback" not in r.stdout + r.stderr, r.stdout
    assert "OUTCOME: WORK" in r.stdout and "CASE: DISPATCH" in r.stdout


def test_missing_and_non_executable_commands_exit_like_a_shell(factory):
    repo, fake, run = factory
    r = run("core-builder", "t1", "--", "no-such-command-v134")
    assert r.returncode == 127 and "EXIT: 127" in r.stdout and "command not found" in r.stdout
    assert "Traceback" not in r.stdout + r.stderr
    script = os.path.join(repo, "stage-1", "tool.sh")
    os.makedirs(os.path.dirname(script), exist_ok=True)
    with open(script, "w") as f:
        f.write("#!/bin/sh\necho hi\n")
    os.chmod(script, 0o644)
    r = run("core-builder", "t2", "--", "stage-1/tool.sh")
    assert r.returncode == 126 and "EXIT: 126" in r.stdout and "not executable" in r.stdout
    r = run("core-builder", "t3", "-c", "no-such-command-v134 --x")
    assert r.returncode == 127


def _harden_source():
    with open(os.path.join(ROOT, "bin", "band-adapter"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    keep = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name == "_harden_process")
            or (isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "PR_SET_DUMPABLE" for t in n.targets))]
    assert len(keep) == 2
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    first = main.body[0]
    assert isinstance(first, ast.Expr) and getattr(first.value.func, "id", "") == "_harden_process"
    return "import sys\n" + "\n".join(ast.unparse(n) for n in keep)


def test_adapter_is_non_dumpable_and_its_environ_unreadable(tmp_path):
    child = tmp_path / "child.py"
    child.write_text(_harden_source() + textwrap.dedent("""
        import ctypes, subprocess, time
        ok = _harden_process()
        libc = ctypes.CDLL(None, use_errno=True)
        print("HARDENED", ok, libc.prctl(3, 0, 0, 0, 0), flush=True)   # PR_GET_DUMPABLE
        subprocess.run(["true"], check=True)                            # children still spawn
        print("SPAWN_OK", flush=True)
        time.sleep(30)
    """))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", V134_FAKE_SECRET_NAME="present")
    p = subprocess.Popen([sys.executable, str(child)], stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert p.stdout.readline().split() == ["HARDENED", "True", "0"]
        assert p.stdout.readline().strip() == "SPAWN_OK"
        time.sleep(0.1)
        with pytest.raises(PermissionError):
            open(f"/proc/{p.pid}/environ", "rb").read()
    finally:
        p.kill()
        p.wait()


def test_adapter_hook_env_drops_credential_names(monkeypatch):
    from dfturn.adapter import DarkFactoryAdapter
    monkeypatch.setenv("BAND_API_KEY", "x" * 8)
    monkeypatch.setenv("BAND_API_KEY_CORE_BUILDER", "x" * 8)
    monkeypatch.setenv("DF_TURN_BUDGET_S", "1200")
    ad = DarkFactoryAdapter.__new__(DarkFactoryAdapter)
    ad._seat, ad._repo = "core-builder", "/tmp/repo-v134"
    env = ad._hook_env()
    assert "BAND_API_KEY" not in env and "BAND_API_KEY_CORE_BUILDER" not in env
    assert env["DF_SEAT"] == "core-builder" and env["DF_TURN_BUDGET_S"] == "1200" and "PATH" in env
