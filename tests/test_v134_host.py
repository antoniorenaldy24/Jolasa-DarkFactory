"""V1.3.4 T6: host/ templates (OpenCode configs, factory-ctl doctor, install.sh) and the seat
OpenCode ports. OpenCode is only run isolated: a throwaway data directory and a dummy key, so no
credential is read and no prompt can be billed."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = os.path.join(ROOT, "host")
SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")
MODEL = "qwen/qwen3.8-27b"
PINNED = "openrouter/" + MODEL
OPENCODE = os.environ.get("DF_OPENCODE", "/home/wsl/.opencode/bin/opencode")
FORBIDDEN = ("id", "name", "reasoning", "temperature", "tool_call", "interleaved")


def _cfg(seat):
    with open(os.path.join(HOST, "opencode", f"opencode-{seat}.json"), encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.parametrize("seat", SEATS)
def test_opencode_template_rules(seat):
    cfg = _cfg(seat)
    assert cfg["small_model"] == PINNED and cfg["model"] == PINNED
    entry = cfg["provider"]["openrouter"]["models"][MODEL]
    assert sorted(entry) == ["cost", "limit", "options"]
    assert not any(k in entry for k in FORBIDDEN)
    assert sorted(entry["options"]) == ["provider"]
    assert entry["limit"] == {"context": 262144, "output": 16384}
    assert entry["cost"] == {"input": 0.04, "output": 1.35, "cache_read": 0.018, "cache_write": 0}
    prov = entry["options"]["provider"]
    if seat == "craft-reviewer":
        assert prov["order"] == ["Near AI"] and prov["allow_fallbacks"] is False
    else:
        assert prov["order"] == ["Near AI", "Chutes"] and prov["allow_fallbacks"] is True
    reads = cfg["permission"]["read"]
    assert reads["ADR-008-PARADIGM-S.md"] == "deny" and reads["host/**"] == "deny"
    assert reads["/opt/darkfactory/**"] == "deny" and cfg["permission"]["external_directory"]["*"] == "deny"


def test_templates_differ_only_in_seat_permissions_and_craft_routing():
    base = _cfg("lead-architect")
    for seat in SEATS[1:]:
        cfg = _cfg(seat)
        assert {k: v for k, v in cfg.items() if k not in ("permission", "provider")} == \
               {k: v for k, v in base.items() if k not in ("permission", "provider")}
        a = json.loads(json.dumps(cfg["provider"]))
        b = json.loads(json.dumps(base["provider"]))
        for d in (a, b):
            d["openrouter"]["models"][MODEL]["options"]["provider"].pop("order")
            d["openrouter"]["models"][MODEL]["options"]["provider"].pop("allow_fallbacks")
        assert a == b, seat


def test_config_template_kickoff_roots_feed_spec_file(tmp_path, monkeypatch):
    with open(os.path.join(HOST, "config.json"), encoding="utf-8") as f:
        conf = json.load(f)
    roots = conf["kickoff_roots"]
    assert roots == ["/home/wsl/kickoff", "/home/wsl/df-audit-bridge/refs"] and all(os.path.isabs(r) for r in roots)
    sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
    from dfturn import engine
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(conf))
    monkeypatch.setenv("DF_CONFIG", str(cfg))
    monkeypatch.delenv("DF_KICKOFF_ROOTS", raising=False)
    assert engine._kickoff_roots() == roots
    monkeypatch.setenv("DF_KICKOFF_ROOTS", "/a" + os.pathsep + "/b")
    assert engine._kickoff_roots() == ["/a", "/b"]


def test_seats_env_example_lists_the_twenty_names_without_values():
    with open(os.path.join(HOST, "seats.env.example"), encoding="utf-8") as f:
        rows = [l.rstrip("\n") for l in f if l.strip() and not l.startswith("#")]
    names = [r.split("=", 1)[0] for r in rows]
    assert all(r.endswith("=") for r in rows) and len(names) == 20 == len(set(names))
    for sfx in ("LEAD_ARCHITECT", "CORE_BUILDER", "GATE_VERIFIER", "CRAFT_REVIEWER"):
        for pre in ("BAND_AGENT_ID_", "BAND_API_KEY_", "OPENCODE_PROVIDER_ID_", "OPENCODE_MODEL_ID_"):
            assert pre + sfx in names
    assert {"BAND_REST_URL", "BAND_WS_URL", "DF_TURN_BUDGET_S", "DF_ROOM_ID"} <= set(names)


@pytest.mark.skipif(not os.access(OPENCODE, os.X_OK), reason="opencode binary absent")
def test_opencode_resolves_the_craft_template_with_image_input(tmp_path):
    env = dict(os.environ, XDG_DATA_HOME=str(tmp_path / "data"), OPENROUTER_API_KEY="dummy-not-a-key",
               OPENCODE_CONFIG=os.path.join(HOST, "opencode", "opencode-craft-reviewer.json"))
    p = subprocess.run([OPENCODE, "models", "openrouter", "--verbose"], capture_output=True, text=True,
                       env=env, cwd=str(tmp_path), timeout=120)
    assert p.returncode == 0, p.stderr[-1500:]
    text = "\n" + p.stdout
    marker = "\nopenrouter/" + MODEL + "\n{"                 # header line, then the JSON entry
    assert marker in text
    start = text.find(marker) + len(marker) - 1
    depth = 0
    for end, ch in enumerate(text[start:], start):
        depth += {"{": 1, "}": -1}.get(ch, 0)
        if depth == 0:
            break
    entry = json.loads(text[start:end + 1])
    caps = entry["capabilities"]
    assert entry["api"]["id"] == MODEL                       # not the :exacto entry
    assert caps["attachment"] is True and caps["input"]["image"] is True and caps["interleaved"] is False
    assert {"none", "low", "medium", "xhigh"} <= set(entry["variants"])
    assert entry["limit"]["context"] == 262144 and entry["limit"]["output"] == 16384


# ---------------------------------------------------------------- doctor and installer
def _clean_repo(tmp_path):
    """A committed copy of the factory (bin, hooks, verification, mandates, tools, host, FREEZE)."""
    from test_topology_d import _setup_repo
    repo, state, cfg = _setup_repo(tmp_path)
    for rel in ("tools", "host"):
        shutil.copytree(os.path.join(ROOT, rel), os.path.join(repo, rel),
                        ignore=shutil.ignore_patterns("__pycache__"))
    for rel in ("FREEZE.md", "STAGE2-INFRASTRUCTURE-CONTRACT.md"):
        shutil.copy2(os.path.join(ROOT, rel), os.path.join(repo, rel))
    shutil.copytree(os.path.join(ROOT, "ref"), os.path.join(repo, "ref"), ignore=shutil.ignore_patterns("__pycache__"))
    env = dict(os.environ, GIT_AUTHOR_NAME="operator", GIT_AUTHOR_EMAIL="operator@factory.local",
               GIT_COMMITTER_NAME="operator", GIT_COMMITTER_EMAIL="operator@factory.local", PYTHONDONTWRITEBYTECODE="1")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: host fixture"], check=True, env=env)
    return repo, state


def _host_dir(tmp_path, repo):
    host = tmp_path / "opt"
    (host / "run").mkdir(parents=True)
    (host / "seats.env").write_text("UNTOUCHED\n")
    os.chmod(host / "seats.env", 0)                          # nothing may open it
    (host / "handles.json").write_text('{"human": "h"}\n')
    (host / "base-images.txt").write_text("scratch\n")
    (host / "df-execd").write_text("#!/bin/sh\nexit 0\n")
    os.chmod(host / "df-execd", 0o755)
    (host / "config.json").write_text(json.dumps({"turn_budget_s": 900, "craft_review_enabled": True}) + "\n")
    return host


def _install(repo, host, *args):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", DF_PYTHON=sys.executable)
    return subprocess.run([os.path.join(repo, "host", "install.sh"), "--target", str(host), *args],
                          capture_output=True, text=True, env=env)


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def test_install_backs_up_merges_and_never_touches_protected_files(tmp_path):
    repo, _ = _clean_repo(tmp_path)
    host = _host_dir(tmp_path, repo)
    protected = {n: _sha(host / n) for n in ("handles.json", "base-images.txt", "df-execd")}
    seats_stat = os.stat(host / "seats.env")
    p = _install(repo, host, "--dry-run")
    assert p.returncode == 0 and "DRY_RUN: 7 file(s) would change" in p.stdout, p.stdout + p.stderr
    assert not (host / "factory-ctl").exists()

    mirror = tmp_path / "mirror"
    p = _install(repo, host, "--mirror", str(mirror))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "INSTALL_OK" in p.stdout and "changed=7" in p.stdout
    for seat in SEATS:
        assert (host / f"opencode-{seat}.json").read_bytes() == open(os.path.join(repo, "host", "opencode", f"opencode-{seat}.json"), "rb").read()
    assert os.stat(host / "factory-ctl").st_mode & 0o777 == 0o755
    conf = json.loads((host / "config.json").read_text())
    assert conf["turn_budget_s"] == 900 and conf["defer_cap"] == 3 and "reinject_cap" in conf   # installed wins
    assert conf["kickoff_roots"] == ["/home/wsl/kickoff", "/home/wsl/df-audit-bridge/refs"]      # T14: added
    assert "CONFIG_ADD kickoff_roots" in p.stdout
    backups = list((host / "backup").iterdir())
    assert len(backups) == 1 and json.loads((backups[0] / "config.json").read_text())["turn_budget_s"] == 900
    gen = subprocess.run([sys.executable, os.path.join(repo, "tools", "gen_manifest.py"), "--repo", repo, "--rev", "HEAD"],
                         capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    assert (host / "manifest.sha256").read_text() == gen.stdout and gen.stdout
    assert {n: _sha(host / n) for n in protected} == protected
    st = os.stat(host / "seats.env")
    assert (st.st_mode, st.st_mtime_ns, st.st_size) == (seats_stat.st_mode, seats_stat.st_mtime_ns, seats_stat.st_size)
    assert sorted(os.listdir(mirror)) == sorted(["factory-ctl", "config.json", "manifest.sha256"]
                                                + [f"opencode-{s}.json" for s in SEATS])

    p = _install(repo, host)
    assert p.returncode == 0 and "changed=0" in p.stdout and len(list((host / "backup").iterdir())) == 1


def test_install_refuses_dirty_repo_and_running_seats(tmp_path):
    repo, _ = _clean_repo(tmp_path)
    host = _host_dir(tmp_path, repo)
    with open(os.path.join(repo, "bin", "run"), "a") as f:
        f.write("# local edit\n")
    p = _install(repo, host)
    assert p.returncode == 1 and "INSTALL_FAIL" in p.stderr and not (host / "factory-ctl").exists()
    subprocess.run(["git", "-C", repo, "checkout", "-q", "--", "bin/run"], check=True)
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        (host / "run" / "opencode-core-builder.pid").write_text(f"{sleeper.pid}\n")
        p = _install(repo, host)
        assert p.returncode == 1 and "seat processes are running (opencode-core-builder)" in p.stderr
        p = _install(repo, host, "--force")
        assert p.returncode == 0, p.stdout + p.stderr
    finally:
        sleeper.kill()
        sleeper.wait()


def _docker_images_present():
    return all(subprocess.run(["docker", "image", "inspect", img], capture_output=True).returncode == 0
               for img in ("df-runner:v1", "df-faultproxy:v1"))


@pytest.mark.skipif(not (os.access(OPENCODE, os.X_OK) and shutil.which("docker") and _docker_images_present()),
                    reason="needs opencode, docker and the df-runner/df-faultproxy images")
def test_doctor_skip_seats_pass_then_config_failures_and_drift(tmp_path):
    repo, state = _clean_repo(tmp_path)
    host = _host_dir(tmp_path, repo)
    assert _install(repo, host).returncode == 0
    env = dict(os.environ, DF_HOST_DIR=str(host), DF_STATE=state, DF_PYTHON=sys.executable,
               DF_OPENCODE=OPENCODE, PYTHONDONTWRITEBYTECODE="1")
    ctl = os.path.join(str(host), "factory-ctl")
    p = subprocess.run([ctl, "doctor", "--skip-seats", repo], capture_output=True, text=True, env=env)
    out = p.stdout + p.stderr
    assert p.returncode == 0 and "DOCTOR_RESULT: PASS" in out, out
    assert "FREEZE.md (24/24 SHA-256 valid)" in out and "PASS x4" in out
    assert "[SKIP] seats.env checks" in out and "seats.env permissions" not in out
    assert "installed host files equal repo host/ templates" in out

    craft = host / "opencode-craft-reviewer.json"
    cfg = json.loads(craft.read_text())
    entry = cfg["provider"]["openrouter"]["models"][MODEL]
    entry["id"] = MODEL + ":exacto"
    entry["options"]["provider"]["allow_fallbacks"] = True
    del cfg["small_model"]
    craft.write_text(json.dumps(cfg, indent=2))
    p = subprocess.run([ctl, "doctor", "--skip-seats", repo], capture_output=True, text=True, env=env)
    out = p.stdout + p.stderr
    assert p.returncode == 1 and "DOCTOR_RESULT: FAIL" in out
    assert "craft-reviewer: small_model must be " + PINNED in out
    assert "craft-reviewer: model entry has ['id']" in out
    assert "craft-reviewer: provider must be Near AI only" in out
    assert re.search(r"\[WARN\] installed host files differ from repo host/: opencode-craft-reviewer\.json", out)


@pytest.mark.parametrize("cmd", [
    ["curl", "-s", "http://127.0.0.1:4098/session"],
    ["curl", "-s", "localhost:4096/config"],
    ["python3", "-c", "import socket; socket.create_connection(('127.0.0.1', 4097))"],
    ["nc", "localhost", "4099"],
])
def test_seat_opencode_ports_are_denied(tmp_path, cmd):
    from test_topology_d import _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    for seat in SEATS:
        r = subprocess.run([os.path.join(repo, "bin", "run"), "t1", "--", *cmd], capture_output=True, text=True,
                           cwd=repo, env=topo_env(repo, state, cfg, seat))
        assert r.returncode == 126 and "DENIED: the seats' OpenCode servers are off limits" in r.stdout, (seat, r.stdout)


def test_service_ports_on_localhost_stay_allowed(tmp_path):
    from test_topology_d import _setup_repo, _env as topo_env
    repo, state, cfg = _setup_repo(tmp_path)
    r = subprocess.run([os.path.join(repo, "bin", "run"), "t1", "--", "curl", "-s", "-m", "1", "localhost:8080/x"],
                       capture_output=True, text=True, cwd=repo, env=topo_env(repo, state, cfg, "core-builder"))
    assert "DENIED" not in r.stdout
