"""Regression tests for the 4 live-rehearsal surgical fixes:
1. df_req.py injects X-DF-Test-Id on raw requests.get/post, requests.Session(), and ThreadPoolExecutor workers.
2. engine.py BUILD task instructs native `read` tool and unchanged-stage VERIFY commit.
3. bin/run appends verbatim-adapter note when `bin/turn commit` stdout exceeds 3,900 chars.
4. gate_core.py records mutant timeout (rc=124) honestly as 'timeout' (killed=None), not 'killed'.
"""
import http.server
import os
import shutil
import subprocess
import sys
import threading

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfturn import protocol  # noqa: E402


def _python_with_requests_and_pytest():
    for py in (sys.executable, "/usr/bin/python3", "python3"):
        p = subprocess.run([py, "-c", "import requests, pytest"], capture_output=True)
        if p.returncode == 0:
            return py
    return None


def test_df_req_auto_injects_test_id_on_raw_requests_and_threadpool(tmp_path):
    """Run a real mini-pytest with -p df_req against a local echo server to prove raw
    requests.get(), requests.Session(), and ThreadPoolExecutor workers all carry X-DF-Test-Id.
    """
    py = _python_with_requests_and_pytest()
    if not py:
        pytest.skip("no host python with requests+pytest")

    seen_headers: list[str | None] = []
    lock = threading.Lock()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                seen_headers.append(self.headers.get("X-DF-Test-Id"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        test_file = tmp_path / "test_raw_requests.py"
        test_file.write_text(
            "import concurrent.futures, pytest, requests\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_raw_session_and_threads(base_url):\n"
            "    assert requests.get(base_url + '/a').status_code == 200\n"
            "    with requests.Session() as s:\n"
            "        assert s.get(base_url + '/b').status_code == 200\n"
            "    def _worker(i):\n"
            "        with requests.Session() as ws:\n"
            "            return ws.get(base_url + f'/w/{i}').status_code\n"
            "    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:\n"
            "        assert list(pool.map(_worker, range(4))) == [200, 200, 200, 200]\n",
            encoding="utf-8",
        )
        env = dict(
            os.environ,
            PYTHONPATH=os.path.join(REPO_ROOT, "verification", "lib"),
            DF_BASE_URL=f"http://127.0.0.1:{port}",
        )
        p = subprocess.run(
            [py, "-m", "pytest", "-p", "df_req", str(test_file), "-q"],
            env=env,
            capture_output=True,
            text=True,
        )
        assert p.returncode == 0, p.stdout + p.stderr
        assert len(seen_headers) == 6
        assert all(h and h.endswith("::test_raw_session_and_threads") for h in seen_headers), seen_headers
    finally:
        srv.shutdown()
        srv.server_close()


def test_build_prompt_guides_native_read_and_unchanged_verify():
    src = open(os.path.join(REPO_ROOT, "bin", "lib", "dfturn", "engine.py"), encoding="utf-8").read()
    assert "native `read` tool" in src
    assert "valid even when stage-" in src


def test_bin_run_commit_truncation_note_preserves_parse_header(tmp_path):
    """When `bin/turn commit` emits >3900 chars, bin/run appends the adapter-verbatim hint
    and the truncated output still passes matches_slot().
    """
    from test_topology_d import _env, _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    sha = "a" * 40
    base = protocol.format_message(
        "@core-builder", 1, "WO-01", 1, sha, "plan/stage-1/ledger.md", "BUILD", "NONE", ["ok"]
    )
    big_msg = base + "\n\n== HANDOFF BUILD S1/WO-01 ==\n" + ("REQ line detail.\n" * 350)
    assert len(big_msg) > 5000

    turn_stub = os.path.join(repo, "bin", "turn")
    with open(turn_stub, "w", encoding="utf-8") as f:
        f.write(
            "#!/usr/bin/env python3\n"
            f"print('OUTCOME: SEND\\nTO: @core-builder\\nMESSAGE:\\n' + {big_msg!r})\n"
        )
    os.chmod(turn_stub, 0o755)

    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "commit", "--", "bin/turn", "commit"],
        cwd=repo,
        env=_env(repo, state, cfg, "lead-architect"),
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "Do NOT read the LOG path" in p.stdout
    msg_part = p.stdout.split("MESSAGE:\n", 1)[1]
    slot = {"mode": "SEND", "to": "@core-builder", "message": big_msg}
    assert protocol.matches_slot(slot, msg_part, ["@core-builder"])


def test_gate_core_mutant_timeout_124_is_not_counted_as_killed():
    src = open(os.path.join(REPO_ROOT, "verification", "lib", "gate_core.py"), encoding="utf-8").read()
    assert 'if m_res["rc"] == 124:' in src
    assert 'mutant_status[m_name] = "timeout"' in src

def test_bin_run_blocks_factory_docs_ref_and_self_tests_without_blocking_app_tests(tmp_path):
    """Rehearsal 2 hardening: seats cannot waste turns snooping FACTORY.md, ref/lib, or
    factory pytest files via bin/run, while a service's own stage-1/tests/ stays allowed."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    shutil.copytree(os.path.join(REPO_ROOT, "bin"), repo / "bin")
    (repo / "FACTORY.md").write_text("internal\n", encoding="utf-8")
    (repo / "ref" / "lib").mkdir(parents=True)
    (repo / "ref" / "lib" / "route.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_gate_docker.py").write_text("pass\n", encoding="utf-8")
    (repo / "stage-1" / "tests").mkdir(parents=True)
    (repo / "stage-1" / "tests" / "test_items.py").write_text("ok = True\n", encoding="utf-8")

    env = dict(os.environ)
    env["DF_SEAT"] = "core-builder"
    env["DF_STATE"] = str(tmp_path / "state")
    os.makedirs(env["DF_STATE"], exist_ok=True)

    for tag, cmd in [
        ("doc", ["bin/run", "d1", "--", "cat", "FACTORY.md"]),
        ("adr", ["bin/run", "d2", "--", "cat", "ADR-009-MULTI-MODEL-PROFILES.md"]),
        ("ref", ["bin/run", "d3", "--", "cat", "ref/lib/route.py"]),
        ("selftest", ["bin/run", "d4", "--", "cat", "tests/test_gate_docker.py"]),
    ]:
        p = subprocess.run(cmd, cwd=str(repo), env=env, capture_output=True, text=True)
        assert p.returncode != 0, f"{tag} should be denied: {p.stdout} {p.stderr}"
        assert "DENIED" in (p.stdout + p.stderr), f"{tag} missing DENIED: {p.stdout} {p.stderr}"

    # Service's own tests directory MUST remain allowed (both relative to root and after cd stage-1)
    p_ok1 = subprocess.run(["bin/run", "ok1", "--", "cat", "stage-1/tests/test_items.py"],
                           cwd=str(repo), env=env, capture_output=True, text=True)
    assert p_ok1.returncode == 0 and "ok = True" in p_ok1.stdout, p_ok1.stdout + p_ok1.stderr

    p_ok2 = subprocess.run(["bin/run", "ok2", "-c", "cd stage-1 && cat tests/test_items.py"],
                           cwd=str(repo), env=env, capture_output=True, text=True)
    assert p_ok2.returncode == 0 and "ok = True" in p_ok2.stdout, p_ok2.stdout + p_ok2.stderr
