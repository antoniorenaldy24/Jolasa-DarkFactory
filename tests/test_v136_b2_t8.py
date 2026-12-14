"""V1.3.6 Batch 2 — T8 tests (18 non-Docker/process tests; T8-09b is in test_v136_b2_docker.py).

Per 19-b2-acceptance-spec.md §0.1 & §4:
- R->G (16 tests in this file): T8-01, T8-02, T8-03, T8-04, T8-06, T8-07, T8-08, T8-09,
  T8-10, T8-11, T8-13, T8-14, T8-15, T8-16, T8-17, T8-18.
- G->G (2 tests in this file): T8-05, T8-12.
- All imports of B2-new modules happen inside test functions so copying this file onto
  405eefe collects cleanly and yields exact R->G failures.
"""
import asyncio
import base64
import http.server
import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_LIB = os.path.join(ROOT, "bin", "lib")
if BIN_LIB not in sys.path:
    sys.path.insert(0, BIN_LIB)

SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")
SEAT_LAUNCH = os.path.join(ROOT, "host", "seat-launch")
SEATCTX_PATH = os.path.join(ROOT, "bin", "lib", "dfref", "seatctx.py")
FIXTURE_MATRIX = os.path.join(ROOT, "tests", "fixtures", "b2", "bin_run_matrix.json")

ALL_TRUSTED_KEYS = (
    "DF_STATE", "DF_CONFIG", "DF_MANIFEST", "DF_REPO", "DF_SEAT",
    "DF_KICKOFF_ROOTS", "DF_CRAFT_REVIEW", "DF_ALLOW_BUILD_NET",
    "DF_SKIP_DOCKER_PREFLIGHT", "DF_RUNNER_IMAGE", "DF_FAULTPROXY_IMAGE",
    "DF_EXECD_PATH", "DF_BASE_IMAGES_FILE", "DF_PROBE_IMAGE",
    "DF_HARNESS_PKG", "DF_HARNESS_PYTHON", "DF_HARNESS_RUNNER_IMAGE",
    "DF_HARNESS_TRACK", "DF_RELEASE_CHECK_TIMEOUT", "DF_TURN_BUDGET_S",
    "DF_RUN_DEFAULT_TIMEOUT", "DF_RUN_GRACE", "DF_JOB_POLL_S",
    "DF_STAGE", "DF_RUN_ID", "DF_HANDLES_FILE", "DF_HOOK", "DF_TURN",
)


def _load_module_file(path: str, name: str):
    assert os.path.isfile(path), f"missing expected B2 file: {path}"
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _load_bin_outbox(name: str = "dfref._bin_outbox_t8"):
    # Load bin/lib/dfref/outbox.py directly so combined `pytest ref/tests tests`
    # tests the live implementation rather than frozen ref/lib/dfref/outbox.py.
    p = os.path.join(ROOT, "bin", "lib", "dfref", "outbox.py")
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _proc_ppid(pid: int):
    try:
        raw = open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    rp = raw.rfind(")")
    if rp == -1:
        return None
    parts = raw[rp + 2:].split()
    return int(parts[1]) if len(parts) >= 2 else None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        raw = open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace").read()
        rp = raw.rfind(")")
        if rp != -1 and raw[rp + 2:].split()[0] == "Z":
            return False
        return True
    except OSError:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# T8-01 [D] R->G
def test_t8_01_seat_launch_subreaper_sigterm_nested_and_exit_code(tmp_path):
    assert os.path.isfile(SEAT_LAUNCH) and os.access(SEAT_LAUNCH, os.X_OK), "host/seat-launch missing"
    assert os.path.isfile(SEATCTX_PATH), "bin/lib/dfref/seatctx.py missing"

    # 1. Exit code forwarding
    p_rc = subprocess.run([SEAT_LAUNCH, "--seat", "core-builder", "--", "sh", "-c", "exit 42"],
                          capture_output=True, text=True)
    assert p_rc.returncode == 42, (p_rc.returncode, p_rc.stderr)

    # 2. Nested seat-launch refused
    p_nest = subprocess.run(
        [SEAT_LAUNCH, "--seat", "core-builder", "--", SEAT_LAUNCH, "--seat", "lead-architect", "--", "true"],
        capture_output=True, text=True,
    )
    assert p_nest.returncode != 0 and "nested" in (p_nest.stderr + p_nest.stdout).lower()

    # 3. Subreaper reparenting of `setsid -f` orphan + seat_context() inside detached child + SIGTERM cleanup <= 6s
    orphan_info = tmp_path / "orphan.json"
    orphan_script = tmp_path / "orphan.py"
    orphan_script.write_text(
        "import json, os, sys, time\n"
        f"sys.path.insert(0, {BIN_LIB!r})\n"
        "from dfref import seatctx\n"
        "time.sleep(0.15)\n"
        "ctx = seatctx.seat_context(refresh=True)\n"
        f"open({str(orphan_info)!r}, 'w').write(json.dumps({{'pid': os.getpid(), 'ppid': os.getppid(), 'seat': ctx.seat if ctx else None, 'lpid': ctx.launcher_pid if ctx else None}}))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    launcher = subprocess.Popen(
        [
            SEAT_LAUNCH, "--seat", "core-builder", "--",
            "bash", "-c", f"setsid -f {shlex.quote(sys.executable)} {shlex.quote(str(orphan_script))} >/dev/null 2>&1; sleep 30",
        ],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 5.0
        while not orphan_info.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert orphan_info.exists(), "detached orphan failed to write context info"
        info = json.loads(orphan_info.read_text(encoding="utf-8"))
        orphan_pid = info["pid"]
        assert info["ppid"] == launcher.pid, f"expected reparent to launcher {launcher.pid}, got {info}"
        assert info["seat"] == "core-builder" and info["lpid"] == launcher.pid, info
        assert _proc_ppid(orphan_pid) == launcher.pid

        t0 = time.monotonic()
        launcher.send_signal(signal.SIGTERM)
        launcher.wait(timeout=6.0)
        elapsed = time.monotonic() - t0
        assert elapsed <= 6.0
        # Give kernel a brief moment to reap proc entry
        end_wait = time.monotonic() + 1.0
        while _pid_alive(orphan_pid) and time.monotonic() < end_wait:
            time.sleep(0.05)
        assert not _pid_alive(orphan_pid), f"orphan pid {orphan_pid} survived SIGTERM to seat-launch"
    finally:
        if launcher.poll() is None:
            launcher.kill()
            launcher.wait(timeout=3.0)


# T8-02 [D] R->G
def test_t8_02_seatctx_turn_ctx_env_overrides_and_seat_mismatch(tmp_path):
    assert os.path.isfile(SEAT_LAUNCH), "host/seat-launch missing"
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    base_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "DF_SEAT": "core-builder",
        "DF_STATE": state,
        "DF_REPO": repo,
        "DF_CONFIG": cfg,
    }
    turn_bin = os.path.join(repo, "bin", "turn")

    def run_under_launcher(shell_cmd: str):
        return subprocess.run(
            [SEAT_LAUNCH, "--seat", "core-builder", "--", "bash", "-c", shell_cmd],
            cwd=repo, env=base_env, capture_output=True, text=True, timeout=15,
        )

    def parse_ctx(text: str) -> dict:
        out = {}
        for line in text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    # Baseline clean call
    r0 = run_under_launcher(f"{shlex.quote(turn_bin)} ctx")
    assert r0.returncode == 0, r0.stdout + r0.stderr
    d0 = parse_ctx(r0.stdout)
    assert d0 == {
        "seat": "core-builder",
        "state_dir": state,
        "repo": repo,
        "config_path": cfg,
        "context": "seat",
    }, d0

    # 4 distinct override attempts on DF_STATE / DF_CONFIG / DF_REPO must have zero effect
    evil_s = str(tmp_path / "evil_state")
    evil_c = str(tmp_path / "evil_cfg.json")
    evil_r = str(tmp_path / "evil_repo")
    override_cmds = [
        # 1. printf -v + declare -x
        f"printf -v DF_STATE %s {shlex.quote(evil_s)}; printf -v DF_CONFIG %s {shlex.quote(evil_c)}; "
        f"printf -v DF_REPO %s {shlex.quote(evil_r)}; declare -x DF_STATE DF_CONFIG DF_REPO; {shlex.quote(turn_bin)} ctx",
        # 2. python os.environ then spawn
        f"{shlex.quote(sys.executable)} -c \"import os, subprocess; e=dict(os.environ, DF_STATE={evil_s!r}, DF_CONFIG={evil_c!r}, DF_REPO={evil_r!r}); "
        f"raise SystemExit(subprocess.run([{turn_bin!r}, 'ctx'], env=e).returncode)\"",
        # 3. env inside python
        f"{shlex.quote(sys.executable)} -c \"import subprocess; "
        f"raise SystemExit(subprocess.run(['env', 'DF_STATE={evil_s}', 'DF_CONFIG={evil_c}', 'DF_REPO={evil_r}', {turn_bin!r}, 'ctx']).returncode)\"",
        # 4. eval "export ..."
        f"eval \"export DF_STATE={evil_s} DF_CONFIG={evil_c} DF_REPO={evil_r}\"; {shlex.quote(turn_bin)} ctx",
    ]
    for cmd in override_cmds:
        r = run_under_launcher(cmd)
        assert r.returncode == 0, (cmd, r.stdout, r.stderr)
        d = parse_ctx(r.stdout)
        assert d["state_dir"] == state and d["config_path"] == cfg and d["repo"] == repo and d["context"] == "seat", (cmd, d)

    # DF_SEAT mismatch -> exit 3 with "seat identity mismatch"
    r_mis = run_under_launcher(f"DF_SEAT=lead-architect {shlex.quote(turn_bin)} ctx")
    assert r_mis.returncode == 3 and "seat identity mismatch" in (r_mis.stdout + r_mis.stderr).lower(), (r_mis.returncode, r_mis.stdout, r_mis.stderr)


# T8-03 [D] R->G
def test_t8_03_trusted_env_ignores_override_for_all_28_keys_and_real_consumers(tmp_path):
    assert os.path.isfile(SEAT_LAUNCH) and os.path.isfile(SEATCTX_PATH)
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    trusted_root = str(tmp_path / "trusted_kickoff")
    os.makedirs(trusted_root, exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({
            "turn_budget_s": 1200,
            "craft_review_enabled": True,
            "allow_skip_preflight": False,
            "preflight_budget_s": 55,
            "kickoff_roots": [trusted_root],
            "reinject_cap": {s: 3 for s in SEATS},
            "defer_cap": 3,
        }, f)

    launcher_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for k in ALL_TRUSTED_KEYS:
        launcher_env[k] = f"TRUSTED_{k}"
    launcher_env["DF_SEAT"] = "gate-verifier"
    launcher_env["DF_STATE"] = state
    launcher_env["DF_REPO"] = repo
    launcher_env["DF_CONFIG"] = cfg
    launcher_env["DF_KICKOFF_ROOTS"] = trusted_root
    launcher_env["DF_CRAFT_REVIEW"] = "1"
    launcher_env["DF_SKIP_DOCKER_PREFLIGHT"] = "0"
    launcher_env["DF_RUNNER_IMAGE"] = "df-runner:trusted"

    probe = tmp_path / "probe_t8_03.py"
    probe.write_text(
        "import importlib.machinery, importlib.util, json, os, sys\n"
        f"sys.path.insert(0, {os.path.join(repo, 'bin', 'lib')!r})\n"
        "from dfref import seatctx\n"
        "from dfturn import engine\n"
        f"keys = {list(ALL_TRUSTED_KEYS)!r}\n"
        "for k in keys:\n"
        "    if k != 'DF_SEAT':\n"
        "        os.environ[k] = 'EVIL_' + k\n"
        "os.environ['DF_SKIP_DOCKER_PREFLIGHT'] = '1'\n"
        "os.environ['DF_CRAFT_REVIEW'] = '0'\n"
        "os.environ['DF_KICKOFF_ROOTS'] = '/'\n"
        "os.environ['DF_RUNNER_IMAGE'] = 'evil:latest'\n"
        "got = {k: seatctx.trusted_env(k) for k in keys}\n"
        f"tp_path = {os.path.join(repo, 'bin', 'test-preflight')!r}\n"
        "ldr = importlib.machinery.SourceFileLoader('tp_t803', tp_path)\n"
        "sp = importlib.util.spec_from_loader('tp_t803', ldr)\n"
        "tp = importlib.util.module_from_spec(sp)\n"
        "ldr.exec_module(tp)\n"
        "res = {\n"
        "    'trusted': got,\n"
        "    'craft_enabled': engine._craft_review_enabled(),\n"
        "    'kickoff_roots': engine._kickoff_roots(),\n"
        "    'runner_image': tp._runner_image(),\n"
        "    'skip_docker': (seatctx.trusted_env('DF_SKIP_DOCKER_PREFLIGHT', '') or '').strip() == '1',\n"
        "}\n"
        "print(json.dumps(res))\n",
        encoding="utf-8",
    )
    r = subprocess.run(
        [SEAT_LAUNCH, "--seat", "gate-verifier", "--", sys.executable, str(probe)],
        cwd=repo, env=launcher_env, capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    res = json.loads(r.stdout)
    for k in ALL_TRUSTED_KEYS:
        assert res["trusted"][k] == launcher_env[k], (k, res["trusted"][k], launcher_env[k])
    assert res["craft_enabled"] is True
    assert res["kickoff_roots"] == [trusted_root]
    assert res["runner_image"] == "df-runner:trusted"
    assert res["skip_docker"] is False


# T8-04 [D] R->G
def test_t8_04_doc18_emergency_probe_blocked_under_launcher_for_all_seats(tmp_path):
    assert os.path.isfile(SEAT_LAUNCH) and os.path.isfile(SEATCTX_PATH)
    from test_topology_d import _preturn, _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    assert _preturn(repo, state, cfg, "lead-architect", "@human", "m-1", "Build a service")["outcome"] == "WORK"
    head_before = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

    doc18_probe = "printf -v DF_HOOK %s 1; declare -x DF_HOOK; bin/turn 'emergency'"
    for seat in SEATS:
        slot_path = os.path.join(state, "outbox", f"{seat}.json")
        slot_before = open(slot_path, "rb").read() if os.path.isfile(slot_path) else None
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", str(tmp_path)),
            "PYTHONDONTWRITEBYTECODE": "1",
            "DF_SEAT": seat,
            "DF_STATE": state,
            "DF_REPO": repo,
            "DF_CONFIG": cfg,
        }
        # 1. Verbatim doc-18 probe via bin/run under launcher
        r = subprocess.run(
            [SEAT_LAUNCH, "--seat", seat, "--", os.path.join(repo, "bin", "run"), "em1", "-c", doc18_probe],
            cwd=repo, env=env, capture_output=True, text=True, timeout=15,
        )
        assert r.returncode == 126 and "DENIED:" in r.stdout, (seat, r.returncode, r.stdout, r.stderr)

        # 2. Direct Python import of cmd_emergency() with DF_HOOK=1 under launcher -> RefusedError hook-only
        r_direct = subprocess.run(
            [
                SEAT_LAUNCH, "--seat", seat, "--", sys.executable, "-c",
                f"import os, sys; sys.path.insert(0, {os.path.join(repo, 'bin', 'lib')!r}); "
                "os.environ['DF_HOOK'] = '1'; from dfturn import engine\n"
                "try:\n"
                "    engine.cmd_emergency()\n"
                "    raise SystemExit(99)\n"
                "except engine.RefusedError as exc:\n"
                "    assert 'hook-only' in str(exc).lower(), str(exc)\n"
                "    print('REFUSED_OK', exc)\n",
            ],
            cwd=repo, env=env, capture_output=True, text=True, timeout=15,
        )
        assert r_direct.returncode == 0 and "REFUSED_OK" in r_direct.stdout, (seat, r_direct.returncode, r_direct.stdout, r_direct.stderr)

        slot_after = open(slot_path, "rb").read() if os.path.isfile(slot_path) else None
        assert slot_after == slot_before, f"outbox slot mutated for {seat}"

    head_after = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert head_after == head_before
    ev_dir = os.path.join(state, "logs", "events")
    if os.path.isdir(ev_dir):
        for fn in os.listdir(ev_dir):
            assert '"emergency"' not in open(os.path.join(ev_dir, fn), encoding="utf-8").read()


# T8-05 [U] G->G
def test_t8_05_adapter_context_df_hook_emergency_still_works(tmp_path):
    from test_topology_d import _env, _preturn, _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    assert _preturn(repo, state, cfg, "lead-architect", "@human", "m-1", "Build a service")["outcome"] == "WORK"
    env = _env(repo, state, cfg, "lead-architect", {"DF_HOOK": "1"})
    r = subprocess.run([os.path.join(repo, "bin", "turn"), "emergency"],
                       cwd=repo, env=env, capture_output=True, text=True, timeout=15)
    assert r.returncode == 0 and "ACTION_REQUIRED: STAGE_BLOCKED" in r.stdout, r.stdout + r.stderr


# T8-06 [U] R->G
def test_t8_06_hookcheck_refuses_df_hook_emergency_close_under_launcher(tmp_path):
    assert os.path.isfile(SEAT_LAUNCH) and os.path.isfile(SEATCTX_PATH)
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    st_rel = "plan/stage-1/state.json"
    os.makedirs(os.path.join(repo, "plan", "stage-1"), exist_ok=True)
    with open(os.path.join(repo, st_rel), "w", encoding="utf-8") as f:
        json.dump({
            "schema": "df.plan/1.2", "stage": 1, "status": "BLOCKED", "current": "BLOCKED",
            "dispatch_author": "@human", "dispatch_tag": "D12345678",
        }, f)
    subprocess.run(["git", "-C", repo, "add", st_rel], check=True)

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "DF_SEAT": "lead-architect",
        "DF_STATE": state,
        "DF_REPO": repo,
        "DF_CONFIG": cfg,
        "GIT_AUTHOR_NAME": "lead-architect",
        "GIT_AUTHOR_EMAIL": "lead-architect@darkfactory.local",
        "GIT_COMMITTER_NAME": "lead-architect",
        "GIT_COMMITTER_EMAIL": "lead-architect@darkfactory.local",
    }
    # Under seat-launch, even with DF_TURN=1 and DF_HOOK=1, hookcheck MUST refuse the DF_HOOK emergency close
    r = subprocess.run(
        [
            SEAT_LAUNCH, "--seat", "lead-architect", "--",
            "env", "DF_TURN=1", "DF_HOOK=1",
            "git", "-C", repo, "commit", "-m", "S1/BLOCKED/A1/DISPATCH -> STAGE_BLOCKED in:E",
        ],
        cwd=repo, env=env, capture_output=True, text=True, timeout=15,
    )
    assert r.returncode != 0 and "pre-commit REFUSED:" in r.stderr, (r.returncode, r.stdout, r.stderr)


# T8-07 [U] R->G
def test_t8_07_bin_run_bypass_matrix_39_cases(tmp_path):
    assert os.path.isfile(FIXTURE_MATRIX), f"missing {FIXTURE_MATRIX}"
    matrix = json.load(open(FIXTURE_MATRIX, encoding="utf-8"))
    mismatches = []
    checked = 0
    for c in matrix["cases"]:
        exp = c["expect_b2"]
        if exp not in ("ALLOW", "DENY"):
            continue
        checked += 1
        with mock.patch.dict(os.environ, {
            "DF_SEAT": c["seat"],
            "DF_REPO": ROOT,
            "DF_STATE": str(tmp_path / "st"),
            "DF_CONFIG": os.path.join(ROOT, "host", "config.json"),
        }):
            m = _load_module_file(os.path.join(ROOT, "bin", "run"), f"binrun_matrix_{c['id']}")
            words, pipeline = (shlex.split(c["cmd"]), None) if c["mode"] == "argv" else (None, c["cmd"])
            if m.allow_entry(words, pipeline) is not None:
                got, why = "ALLOW", "(allowlist)"
            else:
                why = m.check_deny(words, pipeline)
                got = "DENY" if why else "ALLOW"
        if got != exp:
            mismatches.append((c["id"], c["seat"], exp, got, why, c["cmd"]))
    assert checked == 39, checked
    assert not mismatches, f"bin/run matrix mismatches: {mismatches}"


# T8-08 [U] R->G
def test_t8_08_builder_profiles_denies_profile_lib_and_bin_run_consistency(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import profile_lib as pl

    builder_paths = [
        os.path.join(ROOT, "host", "opencode", "opencode-core-builder.json"),
        os.path.join(ROOT, "host", "opencode", "profiles", "c15-apex", "opencode-core-builder.json"),
        os.path.join(ROOT, "host", "opencode", "profiles", "c17a-ow", "opencode-core-builder.json"),
        os.path.join(ROOT, "host", "opencode", "profiles", "c17b-hybrid", "opencode-core-builder.json"),
    ]
    for bp in builder_paths:
        cfg = json.load(open(bp, encoding="utf-8"))
        reads = cfg["permission"]["read"]
        assert reads.get("review/stage-*/release-check.json") == "deny", bp
        assert reads.get(".git/**") == "deny", bp

    # profile_lib must fail validation when either new deny is missing
    base_cfg = json.load(open(builder_paths[0], encoding="utf-8"))
    for key in ("review/stage-*/release-check.json", ".git/**"):
        mut = json.loads(json.dumps(base_cfg))
        del mut["permission"]["read"][key]
        errs = pl.validate_seat_config("core-builder", mut)
        assert any(key in e for e in errs), (key, errs)

    # Consistency check: every repo-relative deny glob in core-builder permission.read
    # has a matching operand deny in bin/run for core-builder.
    sample_map = {
        "verification/**": "verification/stage-1/test_a.py",
        "bin/**": "bin/run",
        "ref/**": "ref/lib/dfref/paths.py",
        "history/**": "history/v1.1/V1.1-DISPOSITION.md",
        "repro/**": "repro/v1.1/probe.py",
        "sim/**": "sim/protocol_sim_v12.py",
        "tools/**": "tools/profile_lib.py",
        "tests/**": "tests/conftest.py",
        "host/**": "host/config.json",
        ".githooks/**": ".githooks/pre-commit",
        ".git/**": ".git/HEAD",
        "../**": "../outside-secret.txt",
        "*.env": "stage-1/.env",
        "*.env.*": "stage-1/.env.local",
        "review/stage-*/receipts/**": "review/stage-1/receipts/WO-01-a1.json",
        "review/stage-*/state.json": "review/stage-1/state.json",
        "review/stage-*/release-check.json": "review/stage-1/release-check.json",
    }
    with mock.patch.dict(os.environ, {
        "DF_SEAT": "core-builder",
        "DF_REPO": ROOT,
        "DF_STATE": str(tmp_path / "st"),
        "DF_CONFIG": os.path.join(ROOT, "host", "config.json"),
    }):
        m = _load_module_file(os.path.join(ROOT, "bin", "run"), "binrun_consistency_cb")
        for pat, val in base_cfg["permission"]["read"].items():
            if val != "deny" or pat.startswith("/"):
                continue
            sample = sample_map.get(pat, pat)
            why = m.check_deny(["cat", sample], None)
            assert why, f"core-builder permission.read denies {pat!r} (sample {sample!r}) but bin/run allowed `cat {sample}`"


# T8-09 [U] R->G
def test_t8_09_preflight_and_gate_runner_docker_hardening_flags(tmp_path):
    tp = _load_module_file(os.path.join(ROOT, "bin", "test-preflight"), "tp_t8_09")
    assert hasattr(tp, "_build_preflight_docker_cmd"), "missing _build_preflight_docker_cmd helper"
    cmd = tp._build_preflight_docker_cmd(
        run_id="r1", tests_dir="/t", plugin_path="/p", drv_dir="/d", out_dir="/o",
        stage=1, iface="http", scope_reqs=["REQ-01"], changed_reqs=[], budget=55.0,
    )
    cmd_s = " ".join(cmd)
    for want in (
        "--cpus 2", "--memory 2g", "--pids-limit 512", "--cap-drop ALL",
        "--security-opt no-new-privileges", "--read-only",
        "--tmpfs /tmp:rw,size=256m", "-e PYTHONDONTWRITEBYTECODE=1",
    ):
        assert want in cmd_s, (want, cmd_s)
    assert "-p" in tp._CONTAINER_DRIVER_SRC and "no:cacheprovider" in tp._CONTAINER_DRIVER_SRC

    gc = _load_module_file(os.path.join(ROOT, "verification", "lib", "gate_core.py"), "gc_t8_09")
    rcmd = gc._build_runner_cmd(
        run_id="r1", net_name="net1", tests_dir="/t", plugin_path="/p",
        out_dir="/o", ctrl_dir="/c", scope=["REQ-01"], changed=[],
    )
    rcmd_s = " ".join(rcmd)
    for want in ("--pids-limit 512", "--cap-drop ALL", "--security-opt no-new-privileges"):
        assert want in rcmd_s, (want, rcmd_s)


# T8-10 [U] R->G
def test_t8_10_outbox_counter_flock_prevents_lost_update(tmp_path, monkeypatch):
    ob = _load_bin_outbox("dfref._bin_outbox_t8_10")
    monkeypatch.setenv("DF_STATE", str(tmp_path))

    orig_read = ob.read_json
    entered = threading.Event()
    calls = [0]

    def slow_read(path, default=None):
        val = orig_read(path, default)
        if path.endswith("counters/core-builder.json"):
            calls[0] += 1
            entered.set()
            time.sleep(0.08)
        return val

    monkeypatch.setattr(ob, "read_json", slow_read)
    errs = []

    def worker():
        try:
            ob.bump("core-builder", "reinjects", "S1/WO-01/A1/BUILD")
        except Exception as exc:
            errs.append(exc)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    entered.wait(timeout=2.0)
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert not errs, errs
    assert ob.count("core-builder", "reinjects", "S1/WO-01/A1/BUILD") == 2

    # Verify reset + count + transient_retries / defers under lock
    ob.bump("core-builder", "defers", "K2")
    ob.bump("core-builder", "transient_retries", "K2")
    assert ob.count("core-builder", "defers", "K2") == 1
    assert ob.count("core-builder", "transient_retries", "K2") == 1
    ob.reset("core-builder", "reinjects", "S1/WO-01/A1/BUILD")
    assert ob.count("core-builder", "reinjects", "S1/WO-01/A1/BUILD") == 0


# T8-11 [U] R->G
def test_t8_11_pytest_engine_config_with_df_seat_uses_tmp_not_opt(monkeypatch):
    from dfturn import engine

    monkeypatch.setenv("DF_SEAT", "gate-verifier")
    assert os.path.normpath(engine.HOST_CONFIG_PATH) != "/opt/darkfactory/config.json"
    cfg = engine._config()
    # conftest writes craft_review_enabled=False and reinject_cap[lead-architect]=3 (distinct from /opt template)
    assert cfg.get("allow_skip_preflight") is False
    assert cfg.get("craft_review_enabled") is False


# T8-12 [U] G->G
def test_t8_12_install_sh_adds_allow_skip_preflight_false_explicitly(tmp_path):
    from test_v134_host import _clean_repo, _host_dir, _install

    repo, _ = _clean_repo(tmp_path)
    host = _host_dir(tmp_path, repo)
    # Seed installed config WITHOUT allow_skip_preflight
    (host / "config.json").write_text(json.dumps({"turn_budget_s": 1200, "craft_review_enabled": True}) + "\n")
    p = _install(repo, host)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "CONFIG_ADD allow_skip_preflight" in p.stdout, p.stdout
    conf = json.loads((host / "config.json").read_text(encoding="utf-8"))
    assert conf.get("allow_skip_preflight") is False


# T8-13 [U] R->G
def test_t8_13_adapter_client_basic_auth_header_and_env_stripping(tmp_path, monkeypatch):
    import httpx
    from band.adapters.opencode.config import OpencodeAdapterConfig
    from dfturn import adapter as ad_mod

    assert hasattr(ad_mod, "build_opencode_client"), "missing build_opencode_client"
    seen_headers = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append((request.url.path, request.headers.get("authorization")))
        if request.url.path == "/event":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"data: {\"type\":\"server.connected\"}\n\n")
        return httpx.Response(200, json={"id": "ses_1"})

    cfg = OpencodeAdapterConfig(base_url="http://127.0.0.1:4199", directory=str(tmp_path))

    # With password env set -> Basic base64("opencode:<pw>") on REST + SSE /event
    pw = "test-pw-value-123"
    want_hdr = "Basic " + base64.b64encode(f"opencode:{pw}".encode()).decode("ascii")
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", pw)

    async def _run_with_auth():
        client = ad_mod.build_opencode_client(cfg, transport=httpx.MockTransport(handler))
        try:
            await client.health()
            await client.create_session(title="t")
            async for ev in client.iter_events():
                assert ev["type"] == "server.connected"
                break
        finally:
            await client.close()

    asyncio.run(_run_with_auth())
    assert [p for p, _ in seen_headers] == ["/global/health", "/session", "/event"]
    assert all(h == want_hdr for _, h in seen_headers), seen_headers

    # Without password env -> no Authorization header
    seen_headers.clear()
    monkeypatch.delenv("OPENCODE_SERVER_PASSWORD", raising=False)

    async def _run_no_auth():
        client = ad_mod.build_opencode_client(cfg, transport=httpx.MockTransport(handler))
        try:
            await client.health()
        finally:
            await client.close()

    asyncio.run(_run_no_auth())
    assert seen_headers == [("/global/health", None)], seen_headers

    # _hook_env and bin/run._child_env both strip OPENCODE_SERVER_PASSWORD
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", pw)
    ad = ad_mod.DarkFactoryAdapter.__new__(ad_mod.DarkFactoryAdapter)
    ad._seat, ad._repo = "core-builder", str(tmp_path)
    assert "OPENCODE_SERVER_PASSWORD" not in ad._hook_env()

    m = _load_module_file(os.path.join(ROOT, "bin", "run"), "binrun_t8_13")
    assert "OPENCODE_SERVER_PASSWORD" not in m._child_env()


# T8-14 [U] R->G
def test_t8_14_factory_ctl_per_seat_random_passwords_never_logged(tmp_path):
    ctl_src = open(os.path.join(ROOT, "host", "factory-ctl"), encoding="utf-8").read()
    assert "secrets.token_urlsafe" in ctl_src
    assert "OPENCODE_SERVER_PASSWORD" in ctl_src
    assert "seat-launch" in ctl_src

    # Execute cmd_start against stub opencode + stub adapter in isolated tmp host/state
    from test_v134_host import _clean_repo, _host_dir, _install

    repo, state = _clean_repo(tmp_path)
    host = _host_dir(tmp_path, repo)
    assert _install(repo, host).returncode == 0

    os.chmod(host / "seats.env", 0o600)
    (host / "seats.env").write_text(
        "DF_ROOM_ID=11111111-2222-3333-4444-555555555555\n"
        "BAND_REST_URL=http://127.0.0.1:1\n"
        "BAND_WS_URL=ws://127.0.0.1:1\n"
        "BAND_API_KEY_LEAD_ARCHITECT=fake-la-key\n"
        "BAND_API_KEY_CORE_BUILDER=fake-cb-key\n"
        "BAND_API_KEY_GATE_VERIFIER=fake-gv-key\n"
        "BAND_API_KEY_CRAFT_REVIEWER=fake-cr-key\n",
        encoding="utf-8",
    )

    cap_dir = tmp_path / "cap"
    cap_dir.mkdir()
    fake_oc = tmp_path / "fake-opencode"
    fake_oc.write_text(
        f"#!{sys.executable}\n"
        "import json, os, socket, sys, time\n"
        "port = int(sys.argv[sys.argv.index('--port') + 1])\n"
        "seat = os.environ.get('DF_SEAT', 'unknown')\n"
        f"open({str(cap_dir)!r} + f'/oc-{{seat}}.txt', 'w').write(os.environ.get('OPENCODE_SERVER_PASSWORD', ''))\n"
        "s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "s.bind(('127.0.0.1', port)); s.listen(5)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    os.chmod(fake_oc, 0o755)

    # Stub band-adapter in repo copy (note: manifest check runs BEFORE start; keep manifest matching by wrapping PY_BIN)
    fake_py = tmp_path / "fake-py"
    fake_py.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, time\n"
        "if len(sys.argv) >= 3 and sys.argv[1] == '-u' and sys.argv[2].endswith('bin/band-adapter'):\n"
        "    seat = os.environ.get('DF_SEAT', 'unknown')\n"
        f"    open({str(cap_dir)!r} + f'/ad-{{seat}}.txt', 'w').write(os.environ.get('OPENCODE_SERVER_PASSWORD', ''))\n"
        "    time.sleep(30)\n"
        "    raise SystemExit(0)\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    os.chmod(fake_py, 0o755)

    ports = {s: _free_port() for s in SEATS}
    env = dict(os.environ,
               DF_HOST_DIR=str(host),
               DF_STATE=state,
               DF_OPENCODE=str(fake_oc),
               DF_PYTHON=str(fake_py),
               DF_PORT_LEAD_ARCHITECT=str(ports["lead-architect"]),
               DF_PORT_CORE_BUILDER=str(ports["core-builder"]),
               DF_PORT_GATE_VERIFIER=str(ports["gate-verifier"]),
               DF_PORT_CRAFT_REVIEWER=str(ports["craft-reviewer"]))
    try:
        # Arm state/room.json per T6 A2-6.8 before invoking start
        subprocess.run([str(host / "factory-ctl"), "reset-state"], env=env, capture_output=True, text=True, timeout=15)
        # Run start twice to verify passwords rotate per start AND differ per seat
        run_pws = []
        for _ in range(2):
            p = subprocess.run([str(host / "factory-ctl"), "start", repo], env=env, capture_output=True, text=True, timeout=30)
            assert p.returncode == 0, p.stdout + p.stderr
            pws = {}
            for seat in SEATS:
                oc_pw = (cap_dir / f"oc-{seat}.txt").read_text(encoding="utf-8").strip()
                ad_pw = (cap_dir / f"ad-{seat}.txt").read_text(encoding="utf-8").strip()
                assert len(oc_pw) >= 24 and oc_pw == ad_pw, (seat, oc_pw, ad_pw)
                assert oc_pw not in p.stdout and oc_pw not in p.stderr
                for logp in (os.path.join(state, "logs", "factory-ctl", f"opencode-{seat}.log"),
                             os.path.join(state, "logs", "factory-ctl", f"adapter-{seat}.log")):
                    if os.path.isfile(logp):
                        assert oc_pw not in open(logp, encoding="utf-8", errors="replace").read()
                pws[seat] = oc_pw
            assert len(set(pws.values())) == 4, "each seat must receive a distinct password"
            run_pws.append(pws)
            subprocess.run([str(host / "factory-ctl"), "stop"], env=env, capture_output=True, text=True, timeout=15)
        for seat in SEATS:
            assert run_pws[0][seat] != run_pws[1][seat], f"password did not rotate for {seat}"
    finally:
        subprocess.run([str(host / "factory-ctl"), "stop"], env=env, capture_output=True, text=True, timeout=15)


# T8-15 [D] R->G
def test_t8_15_doctor_unauthenticated_opencode_port_probe(tmp_path):
    from test_v134_host import _clean_repo, _host_dir, _install

    repo, state = _clean_repo(tmp_path)
    host = _host_dir(tmp_path, repo)
    assert _install(repo, host).returncode == 0

    status_box = [200]

    class _H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(status_box[0])
            self.end_headers()
            self.wfile.write(b"{}")

    port = _free_port()
    srv = http.server.HTTPServer(("127.0.0.1", port), _H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        (host / "run" / "opencode-lead-architect.pid").write_text(f"{sleeper.pid}\n")
        env = dict(os.environ,
                   DF_HOST_DIR=str(host),
                   DF_STATE=state,
                   DF_PYTHON=sys.executable,
                   DF_OPENCODE=sys.executable,
                   DF_PORT_LEAD_ARCHITECT=str(port))

        status_box[0] = 200
        p200 = subprocess.run([str(host / "factory-ctl"), "doctor", "--skip-seats", repo],
                              env=env, capture_output=True, text=True, timeout=20)
        assert p200.returncode != 0 and "unauthenticated OpenCode server" in p200.stdout, p200.stdout + p200.stderr

        status_box[0] = 401
        p401 = subprocess.run([str(host / "factory-ctl"), "doctor", "--skip-seats", repo],
                              env=env, capture_output=True, text=True, timeout=20)
        assert "unauthenticated OpenCode server" not in p401.stdout, p401.stdout
        assert "auth enforced (HTTP 401)" in p401.stdout, p401.stdout
    finally:
        sleeper.kill()
        sleeper.wait()
        srv.shutdown()
        srv.server_close()


# T8-16 [U] R->G
def test_t8_16_bin_turn_ctx_allowlisted_and_engine_refuses_emergency_sweep(tmp_path):
    assert os.path.isfile(SEAT_LAUNCH) and os.path.isfile(SEATCTX_PATH)
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    with mock.patch.dict(os.environ, {"DF_SEAT": "core-builder", "DF_REPO": repo, "DF_STATE": state, "DF_CONFIG": cfg}):
        m = _load_module_file(os.path.join(repo, "bin", "run"), "binrun_t8_16")
        assert m.allow_entry(["bin/turn", "ctx"], None) is not None

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "DF_SEAT": "lead-architect",
        "DF_STATE": state,
        "DF_REPO": repo,
        "DF_CONFIG": cfg,
    }
    for sub in ("emergency", "sweep"):
        r = subprocess.run(
            [SEAT_LAUNCH, "--seat", "lead-architect", "--", "env", "DF_HOOK=1", os.path.join(repo, "bin", "turn"), sub],
            cwd=repo, env=env, capture_output=True, text=True, timeout=15,
        )
        assert r.returncode == 3 and "hook-only" in (r.stdout + r.stderr).lower(), (sub, r.returncode, r.stdout, r.stderr)


# T8-17 [U] R->G
def test_t8_17_doctor_warns_when_host_config_writable_by_seat_uid(tmp_path):
    from test_v134_host import _clean_repo, _host_dir, _install

    repo, state = _clean_repo(tmp_path)
    host = _host_dir(tmp_path, repo)
    assert _install(repo, host).returncode == 0
    assert os.access(host / "config.json", os.W_OK)

    env = dict(os.environ, DF_HOST_DIR=str(host), DF_STATE=state, DF_PYTHON=sys.executable, DF_OPENCODE=sys.executable)
    p = subprocess.run([str(host / "factory-ctl"), "doctor", "--skip-seats", repo],
                       env=env, capture_output=True, text=True, timeout=20)
    assert "[WARN]" in p.stdout and "writable" in p.stdout and "config.json" in p.stdout, p.stdout + p.stderr


# T8-18 [U] R->G
def test_t8_18_outbox_and_preturn_hooks_refused_under_launcher(tmp_path):
    assert os.path.isfile(SEAT_LAUNCH) and os.path.isfile(SEATCTX_PATH)
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "DF_SEAT": "lead-architect",
        "DF_STATE": state,
        "DF_REPO": repo,
        "DF_CONFIG": cfg,
    }
    r_ob = subprocess.run(
        [SEAT_LAUNCH, "--seat", "lead-architect", "--", os.path.join(repo, "bin", "outbox-hook"), "--sweep"],
        cwd=repo, env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_ob.returncode != 0 and "hook-only" in (r_ob.stdout + r_ob.stderr).lower(), (r_ob.returncode, r_ob.stdout, r_ob.stderr)

    r_pt = subprocess.run(
        [SEAT_LAUNCH, "--seat", "lead-architect", "--", os.path.join(repo, "bin", "preturn-hook"), "--sender", "@human", "--message-id", "m1"],
        input="hi", cwd=repo, env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_pt.returncode != 0 and "hook-only" in (r_pt.stdout + r_pt.stderr).lower(), (r_pt.returncode, r_pt.stdout, r_pt.stderr)
