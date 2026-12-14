"""V1.3.4 T13: the WRITE_TESTS task states the exact runner fixtures, never recommends
wait_for_function, and bin/turn refuses tests that use it or that would raise NameError; the
verifier cannot read the gate's own code through bin/run."""
import ast
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfturn import engine  # noqa: E402


def _undef(src):
    return [n for n, _ in engine._undefined_names(ast.parse(src))]


def test_undefined_names_catches_real_nameerrors_only():
    ok = (
        "import json, os.path\nimport pytest\nfrom re import compile as rx\n"
        "LIMIT: int = 3\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_a(http, base_url, page) -> None:\n"
        "    r = http.get(base_url + '/x', timeout=5)\n"
        "    data = json.loads(r.text)\n"
        "    ids = [d['id'] for d in data if d]\n"
        "    total = sum(x for x in range(LIMIT))\n"
        "    with open(os.path.join('a', 'b')) as fh:\n"
        "        pass\n"
        "    try:\n        rx('x')\n    except ValueError as exc:\n        str(exc)\n"
        "    if (n := len(ids)) > 0:\n        assert n\n"
        "    f = lambda q: q + 1\n"
        "    def helper():\n        nonlocal total\n        total += 1\n"
        "    match data:\n        case {'a': aa, **rest}:\n            print(aa, rest)\n        case [first, *others]:\n            print(first, others)\n"
        "    assert isinstance(ids, list) and f(1) == 2 and __name__\n"
        "class TestX:\n    def test_b(self):\n        assert self\n"
    )
    assert _undef(ok) == []
    bad = (
        "import pytest\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_a(http, base_url):\n"
        "    r = requests.get(base_url)\n"
        "    assert json.loads(r.text) == expected\n"
        "    page.goto(base_url)\n"
    )
    assert _undef(bad) == ["requests", "json", "expected", "page"]
    assert _undef("from os import *\nprint(anything)\n") == []                     # star import: no check
    assert _undef("def f(x: Missing) -> AlsoMissing:\n    return x\n") == []         # annotations skipped


def test_ast_check_refuses_wait_for_function_and_nameerrors():
    src = {"verification/stage-1/test_ui.py": (
        "import pytest\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_ui(page, base_url):\n"
        "    page.goto(base_url + '/')\n"
        "    page.wait_for_function('() => window.ready', arg=None)\n"
        "    assert page.locator('#n').text_content() == count\n"
    )}
    errs = engine._check_verifier_test_ast(src, interface="http")
    assert any("test_ui.py:5: page.wait_for_function always throws under the mandated CSP" in e for e in errs)
    assert any("test_ui.py:6: name 'count' is never defined or imported" in e for e in errs)
    good = {"verification/stage-1/test_ui.py": src["verification/stage-1/test_ui.py"]
            .replace("    page.wait_for_function('() => window.ready', arg=None)\n", "    page.wait_for_selector('#n')\n")
            .replace("== count", "== '3'")}
    assert engine._check_verifier_test_ast(good, interface="http") == []


def test_write_tests_task_states_the_fixture_contract(tmp_path):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _setup_repo, _write
    from dfturn.protocol import parse_header
    repo, state, cfg = _setup_repo(tmp_path)
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", "Build a service with GET /health")
    _write(repo, "plan/stage-1/ledger.md", 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /health 200 | status 200 | "health"\n')
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | health | green\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg)["commit_sha"])
    res = _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt", msg)
    task = res["raw_output"]
    assert "run_cli(args: list[str], stdin: str | None = None, timeout: int = 20) -> (exit_code: int, stdout: str, stderr: str)" in task
    assert "10 s timeout" in task and "1280x720" in task and "FAILS on any console error" in task
    assert "pytest 9.0.2, requests 2.32.3, playwright 1.50.0 (no httpx)" in task
    assert "never page.wait_for_function" in task and "arg=` keyword" not in task
    assert "[truncated" not in task
    _write(repo, "verification/stage-1/test_s1.py",
           "import pytest\n@pytest.mark.req('REQ-01')\ndef test_h(http, base_url):\n"
           "    assert requests.get(base_url + '/health').status_code == 200\n")
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 3 and "name 'requests' is never defined or imported" in out


def test_fixture_contract_matches_df_req():
    with open(os.path.join(ROOT, "verification", "lib", "df_req.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    fixtures = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)
                and any("fixture" in ast.unparse(d) for d in n.decorator_list) and not n.name.startswith("_")}
    assert sorted(fixtures) == ["base_url", "concurrent", "df_restart", "http", "page", "previous_base_url", "request_limit", "run_cli"]
    inner = next(n for n in ast.walk(fixtures["run_cli"]) if isinstance(n, ast.FunctionDef) and n.name == "_run")
    assert ast.unparse(inner.args) == "args, stdin=None, timeout=20"
    assert "timeout=10.0" in ast.unparse(fixtures["http"])
    for name in fixtures:
        assert f"  {name}" in engine.FIXTURE_CONTRACT


@pytest.mark.parametrize("cmd", [
    ["--", "cat", "verification/lib/df_req.py"],
    ["--", "cat", "verification/gate.sh"],
    ["--", "cat", "verification/./lib/gate_core.py"],
    ["--", "git", "show", "HEAD:verification/lib/faultproxy/proxy.py"],
    ["--", "grep", "-rn", "MUTANT", "verification"],
    ["--", "cat", "verification/l*/x.py"],
    ["-c", "cd verification && cat lib/x.py"],
    ["-c", "find verification/ -name '*.py' | head"],
])
def test_verifier_cannot_read_gate_code(tmp_path, cmd):
    from test_topology_d import _env, _setup_repo
    repo, state, cfg = _setup_repo(tmp_path)
    r = subprocess.run([os.path.join(repo, "bin", "run"), "t1", *cmd], capture_output=True, text=True,
                       cwd=repo, env=_env(repo, state, cfg, "gate-verifier"))
    assert r.returncode == 126 and "the gate's own code is unreadable by gate-verifier" in r.stdout, r.stdout


@pytest.mark.parametrize("cmd", [
    ["--", "cat", "verification/stage-1/test_s1.py"],
    ["-c", "cat verification/stage-1/*.py"],
    ["--", "ls", "verification"],
    ["--", "ls", "verification/stage-1"],
])
def test_verifier_still_reads_its_own_tests(tmp_path, cmd):
    from test_topology_d import _env, _setup_repo, _write
    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "verification/stage-1/test_s1.py", "x = 1\n")
    r = subprocess.run([os.path.join(repo, "bin", "run"), "t1", *cmd], capture_output=True, text=True,
                       cwd=repo, env=_env(repo, state, cfg, "gate-verifier"))
    assert r.returncode == 0 and "DENIED" not in r.stdout, r.stdout


def test_gate_run_stays_allowlisted_for_the_verifier(tmp_path):
    from test_topology_d import _env, _setup_repo
    repo, state, cfg = _setup_repo(tmp_path)
    env = _env(repo, state, cfg, "gate-verifier")
    entry = subprocess.run([sys.executable, "-c",
                            "import importlib.machinery, importlib.util, sys; "
                            f"p = {os.path.join(repo, 'bin', 'run')!r}; "
                            "l = importlib.machinery.SourceFileLoader('binrun', p); "
                            "s = importlib.util.spec_from_loader('binrun', l); m = importlib.util.module_from_spec(s); "
                            "sys.argv = ['x']; l.exec_module(m); "
                            "print(m.allow_entry(['verification/gate.sh', 'run'], None) is not None)"],
                           capture_output=True, text=True, env=env)
    assert entry.stdout.strip().endswith("True"), entry.stdout + entry.stderr
