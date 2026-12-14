"""Adversarial tests for Batch 2 Commit 7 (A6 part 1):
Craft-only bin/release-check official harness runner, separate byte-identical
release-check.json receipt, Stage N+1 overshoot hygiene, zero leakage, and R3-S1 ln -t fix.
"""
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfturn import secretscan  # noqa: E402
from dfturn.protocol import format_message, parse_header  # noqa: E402
from test_topology_d import _commit, _env, _preturn, _setup_repo, _write  # noqa: E402


def _make_fake_docker(bin_dir, has_runner_image=True):
    path = os.path.join(bin_dir, "docker")
    img_rc = "0" if has_runner_image else "1"
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"image\" ] && [ \"$2\" = \"inspect\" ]; then\n"
            f"  exit {img_rc}\n"
            "fi\n"
            "exit 0\n"
        )
    os.chmod(path, 0o755)
    return path


def _make_fake_kickoff(tmp_path, track="dispatch", overshoot=False, stage_status="pass", claimed_stage=2):
    pkg = tmp_path / "kickoff-pkg"
    (pkg / "harness").mkdir(parents=True)
    spec_dir = pkg / "challenges" / track / "spec"
    test_dir = pkg / "challenges" / track / "test"
    spec_dir.mkdir(parents=True)
    test_dir.mkdir(parents=True)
    spec_file = spec_dir / "stage-2.md"
    spec_file.write_text("# Stage 2 spec\n", encoding="utf-8")

    cfg_path = pkg / "fake_cfg.json"
    cfg_path.write_text(
        json.dumps({
            "overshoot": overshoot,
            "stage_status": stage_status,
            "claimed_stage": (str(claimed_stage) if claimed_stage is not None else None),
        }),
        encoding="utf-8",
    )

    (pkg / "harness" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "harness" / "cli.py").write_text("# mock cli\n", encoding="utf-8")
    (pkg / "harness" / "__main__.py").write_text(
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('--out') + 1]\n"
        "stage = int(args[args.index('--stage') + 1])\n"
        "track = args[args.index('--track') + 1]\n"
        "if os.path.exists(out):\n"
        "    sys.stderr.write('already exists\\n')\n"
        "    sys.exit(2)\n"
        "os.makedirs(out)\n"
        "cfg = json.load(open('fake_cfg.json', encoding='utf-8'))\n"
        "print('FAILED test_secret_held_back_trap_xyz_999 - api_key=leakme999')\n"
        "open(os.path.join(out, f'stage-{stage+1}.log'), 'w').write('SECRET_STAGE_NEXT_PROBE_TEST')\n"
        "open(os.path.join(out, f'stage-{stage+1}.counts.json'), 'w').write('{\"collected\": 12}')\n"
        "st_val = cfg['stage_status']\n"
        "stages = {str(k): ('pass' if k < stage else st_val) for k in range(1, stage + 1)}\n"
        "ov = (stage + 1) if cfg['overshoot'] else None\n"
        "cs = None if ov else cfg['claimed_stage']\n"
        "report = {\n"
        "    'track': track,\n"
        "    'stages': stages,\n"
        "    'highest_contiguous': stage if st_val == 'pass' else stage - 1,\n"
        "    'claimed_stage': cs,\n"
        "    'overshoot': (str(ov) if ov is not None else None),\n"
        "    'probe': {'suite': stage + 1, 'status': 'pass' if ov else 'fail', 'checks': {'collected': 12}},\n"
        "    'share': 1.0,\n"
        "    'note': 'url?token=secret123&x=y',\n"
        "}\n"
        "open(os.path.join(out, 'report.json'), 'w').write(json.dumps(report))\n"
        "sys.exit(0 if st_val == 'pass' else 1)\n",
        encoding="utf-8",
    )
    return pkg, spec_file


def _seed_stage2_state(repo, spec_path):
    st = {
        "schema": "df.plan/1",
        "stage": 2,
        "status": "OPEN",
        "current": "CRAFT",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "keep", "accepted_sha": "a" * 40}},
        "dispatch_source": {"path": str(spec_path), "bytes": 15, "sha256": "0" * 64},
    }
    _write(repo, "plan/stage-2/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, "plan/stage-2/ledger.md", 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | ok | "ok"\n')
    _write(repo, "plan/stage-2/wo.md", "WO-01 | REQ-01 | ok | stage-2/app.py\n")
    _write(repo, "stage-2/Dockerfile", "FROM scratch\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed stage 2"], check=True, env=env)
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def test_release_check_mocked_official_harness_hygiene_and_tamper_rejection(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff(tmp_path, track="dispatch", overshoot=False, stage_status="pass", claimed_stage=2)
    head_sha = _seed_stage2_state(repo, spec_file)

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker(str(fake_bin), has_runner_image=True)

    # Pre-turn CRAFT_REVIEW task MUST surface bin/release-check command
    cr_msg = format_message(
        "@craft-reviewer", 2, "CRAFT", 1, head_sha, "stage-2/", "CRAFT_REVIEW", "NONE", ["Ready for craft review"]
    )
    res_w = _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", "m-cr-rel", cr_msg)
    assert res_w["outcome"] == "WORK"
    assert "bin/run rel -- bin/release-check 2" in res_w["raw_output"]

    env = _env(repo, state, cfg, "craft-reviewer", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DF_HARNESS_PYTHON": sys.executable,
    })
    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "rel-pass", "--", "bin/release-check", "2"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "RELEASE_CHECK: PASS" in p.stdout
    assert "OVERSHOOT: false" in p.stdout
    assert "CLAIMED_STAGE: 2" in p.stdout
    assert "test_secret_held_back_trap_xyz_999" not in p.stdout
    assert "SECRET_STAGE_NEXT_PROBE_TEST" not in p.stdout
    assert "leakme999" not in p.stdout

    # Byte-identical master & repo receipt, passes strict secretscan
    master = os.path.join(state, "receipts", "2-release-check.json")
    copy = os.path.join(repo, "review", "stage-2", "release-check.json")
    assert os.path.isfile(master)
    assert os.path.isfile(copy)
    m_bytes = open(master, "rb").read()
    c_bytes = open(copy, "rb").read()
    assert m_bytes == c_bytes
    assert secretscan.scan_path("review/stage-2/release-check.json", c_bytes) == []
    doc = json.loads(c_bytes.decode("utf-8"))
    assert doc["status"] == "PASS"
    assert doc["claimed_stage"] == 2
    assert doc["overshoot"] is False
    assert "3" not in (doc.get("stages") or {})

    # Tampered release-check.json is rejected by BOTH bin/turn commit AND pre-commit hookcheck
    _write(repo, "review/stage-2/craft-review.md", "VERDICT: APPROVED\nClean release.\n")
    _write(repo, "review/stage-2/release-check.json", json.dumps({"status": "FORGED"}) + "\n")
    rc_bad, out_bad = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc_bad != 0
    assert "byte-identical" in out_bad

    subprocess.run(["git", "-C", repo, "add", "review/stage-2/release-check.json", "review/stage-2/craft-review.md"], check=True)
    c_env = dict(_env(repo, state, cfg, "craft-reviewer", {"DF_TURN": "1"}), **gitops.ident_env("craft-reviewer"))
    bad_hook = subprocess.run(
        ["git", "-C", repo, "commit", "-m", "S2/CRAFT/A1/CRAFT_REVIEW -> CRAFT_APPROVED in:B"],
        env=c_env,
        capture_output=True,
        text=True,
    )
    assert bad_hook.returncode != 0
    assert "byte-identical" in (bad_hook.stdout + bad_hook.stderr)
    subprocess.run(["git", "-C", repo, "reset", "-q"], check=True)

    # Restore exact master bytes -> bin/turn commit succeeds and commits BOTH craft-review.md and release-check.json
    with open(copy, "wb") as f:
        f.write(m_bytes)
    rc_ok, out_ok = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc_ok == 0, out_ok
    assert "review/stage-2/release-check.json" in out_ok
    assert "Release check: status=PASS" in out_ok
    hdr = parse_header(out_ok.split("MESSAGE:\n", 1)[1])
    assert hdr is not None and hdr["action"] == "CRAFT_APPROVED"


def test_release_check_overshoot_detected_and_reported(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff(tmp_path, track="dispatch", overshoot=True, stage_status="pass", claimed_stage=None)
    _seed_stage2_state(repo, spec_file)

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker(str(fake_bin), has_runner_image=True)

    env = _env(repo, state, cfg, "craft-reviewer", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DF_HARNESS_PYTHON": sys.executable,
    })
    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "rel-ov", "--", "bin/release-check", "2"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "RELEASE_CHECK: OVERSHOOT" in p.stdout
    assert "OVERSHOOT: true" in p.stdout
    assert "CLAIMED_STAGE: none" in p.stdout
    assert "SECRET_STAGE_NEXT_PROBE_TEST" not in p.stdout


def test_release_check_unavailable_graceful_and_non_craft_denied(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    # Case A: No dispatch_source in stage-1 -> UNAVAILABLE cleanly (exit 0)
    st = {"schema": "df.plan/1", "stage": 1, "status": "OPEN", "current": "CRAFT", "wo_order": [], "wo": {}}
    _write(repo, "plan/stage-1/state.json", json.dumps(st) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed stage 1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )

    env_craft = _env(repo, state, cfg, "craft-reviewer")
    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "rel-unav", "--", "bin/release-check", "1"],
        cwd=repo,
        env=env_craft,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "RELEASE_CHECK: UNAVAILABLE" in p.stdout
    assert "OVERSHOOT: n/a" in p.stdout
    rc_path = os.path.join(repo, "review", "stage-1", "release-check.json")
    assert os.path.isfile(rc_path)
    assert json.loads(open(rc_path, encoding="utf-8").read())["status"] == "UNAVAILABLE"

    # Case B: Official kickoff exists, but df-harness-runner image missing -> UNAVAILABLE cleanly
    pkg, spec_file = _make_fake_kickoff(tmp_path, track="dispatch")
    _seed_stage2_state(repo, spec_file)
    fake_bin = tmp_path / "fakebin-noimg"
    fake_bin.mkdir()
    _make_fake_docker(str(fake_bin), has_runner_image=False)
    p2 = subprocess.run(
        [os.path.join(repo, "bin", "run"), "rel-noimg", "--", "bin/release-check", "2"],
        cwd=repo,
        env=_env(repo, state, cfg, "craft-reviewer", {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "DF_HARNESS_PYTHON": sys.executable,
        }),
        capture_output=True,
        text=True,
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert "RELEASE_CHECK: UNAVAILABLE" in p2.stdout
    assert "df-harness-runner" in p2.stdout

    # Non-craft seats MUST be denied bin/release-check via bin/run
    for seat in ("core-builder", "lead-architect", "gate-verifier"):
        p_deny = subprocess.run(
            [os.path.join(repo, "bin", "run"), f"deny-{seat[:4]}", "--", "bin/release-check", "1"],
            cwd=repo,
            env=_env(repo, state, cfg, seat),
            capture_output=True,
            text=True,
        )
        assert p_deny.returncode != 0, f"{seat} should be denied bin/release-check"
        assert "craft-reviewer" in (p_deny.stdout + p_deny.stderr).lower() or "denied" in (p_deny.stdout + p_deny.stderr).lower()


def test_bin_run_ln_target_directory_r3_s1_blocked(tmp_path):
    """R3-S1 defense-in-depth: GNU `ln -s -t <own_tmp> <outside>` must be denied."""
    repo, state, cfg = _setup_repo(tmp_path)
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    env = _env(repo, state, cfg, "core-builder")
    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "ln-t", "-c", f'ln -s -t "$TMPDIR" "{outside}"'],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert p.returncode != 0
    assert "off limits" in (p.stdout + p.stderr).lower() or "denied" in (p.stdout + p.stderr).lower()


def test_release_check_wearedevs_layout_and_stage_int_parsing(tmp_path):
    """CRITICAL-1: Real official harnesses emit claimed_stage as JSON string '1'..'4';
    also test WeAreDevs `<pkg>/<track>/spec/` layout and reject bool claimed_stage=True.
    """
    repo, state, cfg = _setup_repo(tmp_path)
    pkg = tmp_path / "wd-pkg"
    (pkg / "harness").mkdir(parents=True)
    (pkg / "tablekeeper" / "spec").mkdir(parents=True)
    (pkg / "tablekeeper" / "test").mkdir(parents=True)
    spec_file = pkg / "tablekeeper" / "spec" / "stage-1.md"
    spec_file.write_text("# Stage 1\n", encoding="utf-8")
    (pkg / "harness" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "harness" / "cli.py").write_text("# wd cli\n", encoding="utf-8")
    (pkg / "harness" / "__main__.py").write_text(
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('--out') + 1]\n"
        "os.makedirs(out)\n"
        "mode = open('mode.txt').read().strip()\n"
        "cs = '1' if mode == 'str' else (True if mode == 'bool' else 1)\n"
        "rep = {'track': 'tablekeeper', 'stages': {'1': 'pass'}, 'highest_contiguous': '1', 'claimed_stage': cs, 'overshoot': None}\n"
        "open(os.path.join(out, 'report.json'), 'w').write(json.dumps(rep))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    st = {
        "schema": "df.plan/1",
        "stage": 1,
        "status": "OPEN",
        "current": "CRAFT",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "keep", "accepted_sha": "a" * 40}},
        "dispatch_source": {"path": str(spec_file), "bytes": 10, "sha256": "0" * 64},
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed wd stage 1"], check=True,
                   env=dict(os.environ, **gitops.ident_env("operator")))

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker(str(fake_bin), has_runner_image=True)
    base_env = _env(repo, state, cfg, "craft-reviewer", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DF_HARNESS_PYTHON": sys.executable,
    })

    # String '1' -> PASS
    (pkg / "mode.txt").write_text("str", encoding="utf-8")
    p_str = subprocess.run([os.path.join(repo, "bin", "run"), "wd-str", "--", "bin/release-check", "1"],
                           cwd=repo, env=base_env, capture_output=True, text=True)
    assert p_str.returncode == 0, p_str.stdout + p_str.stderr
    assert "RELEASE_CHECK: PASS" in p_str.stdout
    assert "CLAIMED_STAGE: 1" in p_str.stdout

    # Bool True -> rejected as None (FAIL), never coerced to int 1
    (pkg / "mode.txt").write_text("bool", encoding="utf-8")
    p_bool = subprocess.run([os.path.join(repo, "bin", "run"), "wd-bool", "--", "bin/release-check", "1"],
                            cwd=repo, env=base_env, capture_output=True, text=True)
    assert p_bool.returncode == 0, p_bool.stdout + p_bool.stderr
    assert "RELEASE_CHECK: FAIL" in p_bool.stdout
    assert "CLAIMED_STAGE: none" in p_bool.stdout


def test_moderate1_and_moderate3_bypass_vectors_blocked_without_false_positives(tmp_path):
    """MODERATE-1: glob/quote/cd bypasses of bin/release-check + direct DF_SEAT check;
    MODERATE-3: ln -sft<dir> and ln -- <outside>; plus zero false positive on `ls stage-1/*`.
    """
    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "stage-1/app.py", "print('ok')\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    env_b = _env(repo, state, cfg, "core-builder")

    # MODERATE-1: glob, quote-concat, and cd+glob must all be denied for core-builder
    for rid, cmd in [
        ("rc-glob", "bin/rel?ase-check 1"),
        ("rc-quote", "bin/rel''ease-check 1"),
        ("rc-cd", "cd bin && ./rel?ase-check 1"),
    ]:
        p = subprocess.run([os.path.join(repo, "bin", "run"), rid, "-c", cmd],
                           cwd=repo, env=env_b, capture_output=True, text=True)
        assert p.returncode != 0, f"{rid} should be denied: {p.stdout + p.stderr}"
        assert "craft-reviewer" in (p.stdout + p.stderr).lower()

    # Direct invocation of bin/release-check with non-craft DF_SEAT -> exit 126
    p_direct = subprocess.run([os.path.join(repo, "bin", "release-check"), "1"],
                              cwd=repo, env=env_b, capture_output=True, text=True)
    assert p_direct.returncode == 126
    assert "craft-reviewer" in p_direct.stderr.lower()

    # Zero false positive: `ls stage-1/*` stays allowed!
    p_ls = subprocess.run([os.path.join(repo, "bin", "run"), "ls-ok", "-c", "ls stage-1/*"],
                          cwd=repo, env=env_b, capture_output=True, text=True)
    assert p_ls.returncode == 0, p_ls.stdout + p_ls.stderr
    assert "stage-1/app.py" in p_ls.stdout

    # MODERATE-3: combined short-flag `ln -sft"$TMPDIR" <outside>` and `ln -s -- <outside> stage-1/x` blocked
    for rid, cmd in [
        ("ln-sft", f'ln -sft"$TMPDIR" "{outside}"'),
        ("ln-dd", f'ln -s -- "{outside}" stage-1/link_x'),
    ]:
        p_ln = subprocess.run([os.path.join(repo, "bin", "run"), rid, "-c", cmd],
                              cwd=repo, env=env_b, capture_output=True, text=True)
        assert p_ln.returncode != 0, f"{rid} should be denied: {p_ln.stdout + p_ln.stderr}"
        assert "off limits" in (p_ln.stdout + p_ln.stderr).lower()


def test_moderate4_non_executable_python_and_sigterm_responsive_cleanup(tmp_path):
    """MODERATE-4: non-executable DF_HARNESS_PYTHON falls back gracefully (or UNAVAILABLE),
    and SIGTERM against a SIGTERM-ignoring child exits promptly and cleans temp dir.
    """
    import signal as _sig
    import time as _time

    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff(tmp_path, track="dispatch")
    _seed_stage2_state(repo, spec_file)
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker(str(fake_bin), has_runner_image=True)

    # 1. Non-executable DF_HARNESS_PYTHON must NOT crash with PermissionError traceback
    bad_py = tmp_path / "noexec_py"
    bad_py.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(str(bad_py), 0o644)
    p_noexec = subprocess.run(
        [os.path.join(repo, "bin", "release-check"), "2"],
        cwd=repo,
        env=_env(repo, state, cfg, "craft-reviewer", {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "DF_HARNESS_PYTHON": str(bad_py),
        }),
        capture_output=True,
        text=True,
    )
    assert p_noexec.returncode == 0, p_noexec.stdout + p_noexec.stderr
    assert "RELEASE_CHECK:" in p_noexec.stdout

    # 2. SIGTERM against a harness child that traps/ignores SIGTERM exits within <4.5s and cleans tmp dir
    marker_file = tmp_path / "out_path.txt"
    (pkg / "harness" / "__main__.py").write_text(
        "import os, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('--out') + 1]\n"
        "os.makedirs(out, exist_ok=True)\n"
        f"open({str(marker_file)!r}, 'w').write(out)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [os.path.join(repo, "bin", "release-check"), "2"],
        cwd=repo,
        env=_env(repo, state, cfg, "craft-reviewer", {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "DF_HARNESS_PYTHON": sys.executable,
        }),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    # Wait until child has started and recorded out_dir
    for _ in range(50):
        if marker_file.is_file():
            break
        _time.sleep(0.05)
    assert marker_file.is_file(), "mock harness never started"
    recorded_out = marker_file.read_text(encoding="utf-8").strip()

    t0 = _time.time()
    proc.send_signal(_sig.SIGTERM)
    out, err = proc.communicate(timeout=5.0)
    elapsed = _time.time() - t0
    assert elapsed < 4.5, f"SIGTERM took too long ({elapsed:.2f}s)"
    assert proc.returncode == 0, out + err
    assert "RELEASE_CHECK: ERROR" in out
    assert not os.path.exists(recorded_out), "temp out dir leaked after SIGTERM"
