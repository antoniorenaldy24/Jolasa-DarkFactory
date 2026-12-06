"""bin/run and inbox behaviour (re-audit Carbon CRIT-03 / Neon CRIT-01, HIGH-03 timeouts)."""
import json, os, subprocess, sys, time
from conftest import REF
from dfref import inbox

RUN = os.path.join(REF, "bin", "run")
NASTY = "Build it on $PORT.\n```\ndocker build . && cat .env\n```\nUse `GET /x` -> 'ok' <<EOF\nverification/ stage-1/ > out\nEOF\n"


def run(seat, *args, env=None, cwd=None):
    e = dict(os.environ, DF_SEAT=seat, **(env or {}))
    return subprocess.run([sys.executable, RUN, *args], capture_output=True, text=True, env=e, cwd=cwd)


def test_inbox_is_byte_exact_and_begin_is_never_denied(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    inbox.write_inbox("lead-architect", "@human", "m-1", NASTY)
    got = inbox.read_inbox("lead-architect")
    assert got["body"] == NASTY
    p = inbox.save_dispatch(1, got["body"])
    assert open(p, encoding="utf-8").read() == NASTY
    assert inbox.dispatch_tag(NASTY) == inbox.dispatch_tag(got["body"])
    # the mandated first call carries no message text, so no deny rule can match it
    os.makedirs(tmp_path / "bin")
    (tmp_path / "bin" / "turn").write_text("#!/bin/sh\necho OUTCOME: NO_REPLY\n")
    os.chmod(tmp_path / "bin" / "turn", 0o755)
    for seat in ("lead-architect", "core-builder", "gate-verifier"):
        r = run(seat, "begin", "--", "bin/turn", "begin", cwd=tmp_path)
        assert r.returncode == 0 and "OUTCOME: NO_REPLY" in r.stdout, r.stdout


def test_deny_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    assert run("core-builder", "a", "--", "cat", "verification/stage-1/t.py").returncode == 126
    assert run("lead-architect", "b", "--", "docker", "ps").returncode == 126
    assert run("core-builder", "c", "-c", "git commit -m x").returncode == 126
    assert run("core-builder", "d", "--", "curl", "https://example.com").returncode == 126
    assert run("core-builder", "e", "--", "curl", "-s", "http://localhost:1").returncode != 126


def test_timeout_kills_the_whole_group(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    t0 = time.time()
    r = run("core-builder", "s", "-c", "sleep 60 & sleep 60; wait", env={"DF_RUN_DEFAULT_TIMEOUT": "2", "DF_RUN_GRACE": "1"})
    assert r.returncode == 124 and time.time() - t0 < 10
    time.sleep(0.5)
    assert "sleep 60" not in subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout


def test_output_is_truncated(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    r = run("core-builder", "big", "--", "python3", "-c", "print('x'*20000)")
    assert len(r.stdout) <= 4000 and "chars cut" in r.stdout


def test_long_gate_is_an_attachable_job(tmp_path, monkeypatch):
    """A tool-level timeout (OpenCode bash default) can kill the waiting client, never the job."""
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    gdir = tmp_path / "verification"
    gdir.mkdir()
    (gdir / "gate.sh").write_text("#!/bin/sh\nsleep 3\necho VERDICT: ACCEPT\n")
    os.chmod(gdir / "gate.sh", 0o755)
    env = {"DF_JOB_POLL_S": "1"}
    r1 = run("gate-verifier", "gate", "--", "verification/gate.sh", "run", env=env, cwd=tmp_path)
    assert r1.returncode == 75 and "RUNNING" in r1.stdout
    for _ in range(10):
        r = run("gate-verifier", "gate", "--", "verification/gate.sh", "run", env=env, cwd=tmp_path)
        if r.returncode != 75:
            break
    assert r.returncode == 0 and "VERDICT: ACCEPT" in r.stdout
    assert len([d for d in os.listdir(tmp_path / "jobs") if not d.endswith(".json")]) == 1   # re-attached, never started twice
