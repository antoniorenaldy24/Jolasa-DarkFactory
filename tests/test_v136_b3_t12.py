"""V1.3.6 Batch 3 Commit 2 (T12): EVALUATOR: directive + isolated bin/score-lab (unit tests).

Contract: 22-b3-acceptance-spec.md §3.2 & §4 (12 pytest items: 11 R->G, 1 G->G).
G->G item: test_t12_03_requested_paths_unchanged.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import time

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import specfile  # noqa: E402
from test_topology_d import _commit, _env, _preturn, _setup_repo, _write  # noqa: E402

FIXTURES_B3 = os.path.join(REPO_ROOT, "tests", "fixtures", "b3")


def _set_roots(cfg: str, roots: list[str]) -> None:
    doc = read_json(cfg, {}) or {}
    doc["kickoff_roots"] = list(roots)
    write_json(cfg, doc)


def _seed_stage1(repo: str, state: str, *, eval_body: str | None = None) -> tuple[str, str]:
    _write(repo, "stage-1/Dockerfile", "FROM python:3.12-alpine\nCMD [\"python3\", \"-V\"]\n")
    _write(repo, "stage-1/app.py", "print('ok')\n")
    _write(repo, "plan/stage-1/ledger.md",
           "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
           "REQ-01 | NEW | ok | ok | \"ok\"\n")
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | ok | stage-1/app.py\n")
    st = {
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "current": "WO-01",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "keep", "accepted_sha": None}},
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed stage 1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    if eval_body is not None:
        os.makedirs(os.path.join(state, "inbox"), exist_ok=True)
        ep = os.path.join(state, "inbox", "evaluator-stage-1")
        with open(ep, "w", encoding="utf-8") as f:
            f.write(eval_body)
        os.chmod(ep, 0o444)
    head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    tree = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD:stage-1"], check=True, capture_output=True, text=True).stdout.strip()
    return head, tree


def _write_fake_docker(fake_bin: str, log_path: str, *, mode: str = "pass",
                       score_json: str = '{"value": 12.5, "baseline_value": 10}',
                       canary_stdout: str = "", marker_file: str = "", sleep_s: int = 0) -> str:
    path = os.path.join(fake_bin, "docker")
    script = f"""#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
rec = {{"args": args, "env": dict(os.environ)}}
with open({log_path!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec) + "\\n")

if args[:2] == ["image", "inspect"]:
    if "--format" in args:
        print("65532:65532")
    sys.exit(0)
if args[:2] == ["ps", "-aq"]:
    print("fake-cid-score")
    sys.exit(0)
if args[:2] == ["network", "ls"]:
    print("fake-net-score")
    sys.exit(0)
if args[:2] == ["images", "-q"]:
    sys.exit(0)
if "/eval/evaluator.py" in args:
    if {marker_file!r}:
        open({marker_file!r}, "w", encoding="utf-8").write("started\\n")
    if {canary_stdout!r}:
        print({canary_stdout!r}, flush=True)
        print({canary_stdout!r}, file=sys.stderr, flush=True)
    if {sleep_s} > 0:
        time.sleep({sleep_s})
    out_dir = None
    for i, a in enumerate(args):
        if a == "-v" and i + 1 < len(args) and args[i + 1].endswith(":/out"):
            out_dir = args[i + 1].rsplit(":/out", 1)[0]
    if {mode!r} == "pass" and out_dir:
        open(os.path.join(out_dir, "score.json"), "w", encoding="utf-8").write({score_json!r})
        sys.exit(0)
    sys.exit(1)
sys.exit(0)
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(script)
    os.chmod(path, 0o755)
    return path


# ---------------------------------------------------------------------------
# T12-01 [U] R->G: parse_dispatch_directives valid forms (any order, mentions stripped)
# ---------------------------------------------------------------------------
def test_t12_01_parse_dispatch_directives_valid():
    fn = getattr(specfile, "parse_dispatch_directives", None)
    assert fn is not None, "specfile.parse_dispatch_directives missing"

    assert fn("Ordinary inline prompt") == {"spec_paths": [], "evaluator_path": None}
    assert fn("@lead-architect SPEC_FILE: /k/s1.md") == {
        "spec_paths": ["/k/s1.md"], "evaluator_path": None,
    }
    assert fn("@[[uid-1]] SPEC_FILE: /k/s1.md\nEVALUATOR: /k/eval.py\n") == {
        "spec_paths": ["/k/s1.md"], "evaluator_path": "/k/eval.py",
    }
    assert fn("@lead-architect EVALUATOR: /k/eval.py\nSPEC_FILE: /k/s1.md\nSPEC_FILE: /k/s2.md") == {
        "spec_paths": ["/k/s1.md", "/k/s2.md"], "evaluator_path": "/k/eval.py",
    }
    assert fn("SPEC_FILE: /k/s1.md\nEVALUATOR: /k/eval.py\nSPEC_FILE: /k/s2.md") == {
        "spec_paths": ["/k/s1.md", "/k/s2.md"], "evaluator_path": "/k/eval.py",
    }


# ---------------------------------------------------------------------------
# T12-02 [U] R->G: parse_dispatch_directives errors
# ---------------------------------------------------------------------------
def test_t12_02_parse_dispatch_directives_errors():
    fn = getattr(specfile, "parse_dispatch_directives", None)
    assert fn is not None, "specfile.parse_dispatch_directives missing"

    bad_bodies = [
        "EVALUATOR: /k/eval.py",                                         # without SPEC_FILE
        "SPEC_FILE: /k/s1.md\nEVALUATOR: /k/e1.py\nEVALUATOR: /k/e2.py", # >1 EVALUATOR
        "SPEC_FILE: /k/s1.md\nEVALUATOR: rel/eval.py",                   # relative evaluator
        "SPEC_FILE: rel/s1.md\nEVALUATOR: /k/eval.py",                   # relative spec
        "SPEC_FILE: /k/s1.md\nEVALUATOR:   ",                            # empty evaluator
        "SPEC_FILE: \nEVALUATOR: /k/eval.py",                            # empty spec
        "SPEC_FILE: /k/s1.md\nEVALUATOR: /k/eval.py\nextra prose",       # mixed prose
    ]
    for body in bad_bodies:
        with pytest.raises(specfile.SpecFileError):
            fn(body)


# ---------------------------------------------------------------------------
# T12-03 [U] G->G: requested_paths() still refuses EVALUATOR: and SPEC_FILE parsing unchanged
# ---------------------------------------------------------------------------
def test_t12_03_requested_paths_unchanged():
    assert specfile.requested_paths("@lead-architect SPEC_FILE: /k/s1.md\nSPEC_FILE: /k/s2.md") == [
        "/k/s1.md", "/k/s2.md",
    ]
    assert specfile.requested_paths("Plain text dispatch") == []
    with pytest.raises(specfile.SpecFileError):
        specfile.requested_paths("SPEC_FILE: /k/s1.md\nEVALUATOR: /k/eval.py")


# ---------------------------------------------------------------------------
# T12-04 [U] R->G: Invalid evaluator file -> entire dispatch refused with 0 side effects
# ---------------------------------------------------------------------------
def test_t12_04_invalid_evaluator_refused_zero_side_effects(tmp_path):
    root = tmp_path / "kickoff"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    spec1 = root / "stage-1.md"
    spec1.write_text("# Stage 1\nBuild simple service.\n", encoding="utf-8")

    # Prepare 7 invalid evaluator inputs
    ev_out = outside / "eval.py"
    ev_out.write_text("print(1)\n", encoding="utf-8")
    ev_empty = root / "empty.py"
    ev_empty.write_text("", encoding="utf-8")
    ev_dir = root / "adir"
    ev_dir.mkdir()
    ev_nul = root / "nul.py"
    ev_nul.write_bytes(b"abc\x00def")
    ev_badutf = root / "badutf.py"
    ev_badutf.write_bytes(b"\xff\xfe\xfd")
    ev_big = root / "big.py"
    ev_big.write_bytes(b"a" * (1024 * 1024 + 10))
    ev_sym = root / "sym_out.py"
    os.symlink(str(ev_out), str(ev_sym))

    cases = [
        (ev_out, "outside"),
        (ev_empty, "empty"),
        (ev_dir, "regular"),
        (ev_nul, "text"),
        (ev_badutf, "UTF-8"),
        (ev_big, "larger"),
        (ev_sym, "outside"),
    ]
    for idx, (bad_ev, expect_substr) in enumerate(cases, 1):
        sub = tmp_path / f"case_{idx}"
        sub.mkdir()
        repo, state, cfg = _setup_repo(sub)
        _set_roots(cfg, [str(root)])
        head_before = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        body = f"@lead-architect\nSPEC_FILE: {spec1}\nEVALUATOR: {bad_ev}\n"
        res = _preturn(repo, state, cfg, "lead-architect", "@human", f"m-bad-{idx}", body)
        assert res["outcome"] == "NO_REPLY", f"case {idx} ({bad_ev}): {res}"
        raw_out = res.get("raw_output", "")
        assert "not supported" not in raw_out.lower(), f"case {idx}: EVALUATOR directive was unsupported instead of validated: {raw_out}"
        assert expect_substr.lower() in raw_out.lower(), f"case {idx} expected {expect_substr!r} in {raw_out!r}"
        assert not os.path.exists(os.path.join(repo, "plan", "stage-1")), f"case {idx} created plan/stage-1"
        assert not os.path.exists(os.path.join(state, "inbox", "evaluator-stage-1")), f"case {idx} materialized evaluator"
        assert not os.path.exists(os.path.join(state, "inbox", "dispatch-stage-1.md")), f"case {idx} saved dispatch"
        head_after = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        assert head_after == head_before


# ---------------------------------------------------------------------------
# T12-05 [U] R->G: Materialize 0444 + sha; state.json["evaluator"] no abs path; queue inherit & tamper stop
# ---------------------------------------------------------------------------
def test_t12_05_materialize_0444_state_no_host_path_and_queue_tamper(tmp_path, monkeypatch):
    from dfturn import engine

    root = tmp_path / "kickoff"
    root.mkdir()
    s1 = root / "stage-1.md"
    s2 = root / "stage-2.md"
    ev = root / "eval_script.py"
    s1.write_text("# Stage 1\nHTTP service.\n", encoding="utf-8")
    s2.write_text("# Stage 2\nExtended HTTP service.\n", encoding="utf-8")
    ev_text = "import json, os\nopen(os.environ['SCORE_OUT'], 'w').write(json.dumps({'value': 1}))\n"
    ev.write_text(ev_text, encoding="utf-8")
    ev_sha = hashlib.sha256(ev_text.encode("utf-8")).hexdigest()

    repo, state, cfg = _setup_repo(tmp_path)
    _set_roots(cfg, [str(root)])

    body = f"@lead-architect\nSPEC_FILE: {s1}\nSPEC_FILE: {s2}\nEVALUATOR: {ev}\n"
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-ev-1", body)
    assert res["outcome"] == "WORK", res

    mat = os.path.join(state, "inbox", "evaluator-stage-1")
    assert os.path.isfile(mat)
    assert (stat.S_IMODE(os.stat(mat).st_mode)) == 0o444
    assert hashlib.sha256(open(mat, "rb").read()).hexdigest() == ev_sha

    # Lead commits DISPATCH plan for stage 1
    _write(repo, "plan/stage-1/ledger.md",
           "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
           "REQ-01 | NEW | ok | ok | \"ok\"\n")
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | ok | stage-1/app.py\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out

    st1 = read_json(os.path.join(repo, "plan", "stage-1", "state.json"), {})
    assert st1.get("evaluator") == {"file": "eval_script.py", "bytes": len(ev_text.encode()), "sha256": ev_sha}
    assert str(root) not in json.dumps(st1["evaluator"])
    assert st1["spec_queue"][0].get("evaluator") == {"file": "eval_script.py", "bytes": len(ev_text.encode()), "sha256": ev_sha}
    meta1 = read_json(os.path.join(state, "inbox", "dispatch-stage-1.meta.json"), {})
    assert meta1.get("evaluator_path") == str(ev)

    # Mark stage 1 DONE so queue inspection checks stage 2
    st1["status"] = "DONE"
    st1["current"] = "DONE"
    _write(repo, "plan/stage-1/state.json", json.dumps(st1, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "plan/stage-1/state.json"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: close stage 1 done"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )

    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.delenv("DF_SEAT", raising=False)
    info_ok = engine.inspect_queue_state(repo)
    assert info_ok["action"] == "ADVANCE", info_ok

    # Mutate evaluator file -> queue MUST stop with "evaluator changed since queue"
    ev.write_text(ev_text + "# modified\n", encoding="utf-8")
    info_bad = engine.inspect_queue_state(repo)
    assert info_bad["action"] == "SPEC_CHANGED", info_bad
    assert info_bad.get("stop_reason") == "evaluator changed since queue"

    # Restore original evaluator -> opening stage 2 materializes evaluator-stage-2 mode 0444
    ev.write_text(ev_text, encoding="utf-8")
    wake = _preturn(repo, state, cfg, "lead-architect", "lead-architect", "queue-stage-2",
                    "Queue: next stage-2 from SPEC_FILE stage-2.md (33 B) — opening now")
    assert wake["outcome"] == "WORK", wake
    mat2 = os.path.join(state, "inbox", "evaluator-stage-2")
    assert os.path.isfile(mat2)
    assert stat.S_IMODE(os.stat(mat2).st_mode) == 0o444
    assert hashlib.sha256(open(mat2, "rb").read()).hexdigest() == ev_sha


# ---------------------------------------------------------------------------
# T12-06 [U] R->G: bin/run allowlist: builder/craft ALLOW; verifier/lead exit 126
# ---------------------------------------------------------------------------
def test_t12_06_bin_run_seat_allowlist(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _seed_stage1(repo, state, eval_body=None)

    for seat in ("core-builder", "craft-reviewer"):
        p = subprocess.run(
            [os.path.join(repo, "bin", "run"), f"sl-{seat[:3]}", "--", "bin/score-lab", "1"],
            cwd=repo, env=_env(repo, state, cfg, seat), capture_output=True, text=True,
        )
        assert p.returncode == 0, f"{seat} failed: {p.stdout + p.stderr}"
        assert "SCORE_LAB: UNAVAILABLE" in p.stdout

    for seat in ("gate-verifier", "lead-architect"):
        p_run = subprocess.run(
            [os.path.join(repo, "bin", "run"), f"sl-d-{seat[:3]}", "--", "bin/score-lab", "1"],
            cwd=repo, env=_env(repo, state, cfg, seat), capture_output=True, text=True,
        )
        assert p_run.returncode == 126, f"{seat} via bin/run expected 126, got {p_run.returncode}: {p_run.stdout}"
        p_dir = subprocess.run(
            [os.path.join(repo, "bin", "score-lab"), "1"],
            cwd=repo, env=_env(repo, state, cfg, seat), capture_output=True, text=True,
        )
        assert p_dir.returncode == 126, f"{seat} direct expected 126, got {p_dir.returncode}: {p_dir.stderr}"


# ---------------------------------------------------------------------------
# T12-07 [U] R->G: No evaluator -> SCORE_LAB: UNAVAILABLE, exit 0, 0 docker calls, 0 repo writes
# ---------------------------------------------------------------------------
def test_t12_07_no_evaluator_unavailable_zero_docker(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _seed_stage1(repo, state, eval_body=None)
    fake_bin = tmp_path / "fb"
    fake_bin.mkdir()
    log_path = str(tmp_path / "docker.log")
    _write_fake_docker(str(fake_bin), log_path)

    env = _env(repo, state, cfg, "core-builder", {"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"})
    p = subprocess.run([os.path.join(repo, "bin", "score-lab"), "1"], cwd=repo, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stdout.strip() == "SCORE_LAB: UNAVAILABLE"
    assert not os.path.exists(log_path), "expected 0 docker calls when evaluator absent"
    rec = read_json(os.path.join(state, "receipts", "1-score-lab.json"), {})
    assert rec.get("status") == "UNAVAILABLE"
    dirty = subprocess.run(["git", "-C", repo, "status", "--porcelain"], capture_output=True, text=True, check=True).stdout
    assert dirty == "", f"score-lab must never write to repo: {dirty}"


# ---------------------------------------------------------------------------
# T12-08 [U] R->G: Validator parity with all 17 score_output_oracle vectors + summary_line
# ---------------------------------------------------------------------------
def test_t12_08_validator_parity_with_17_oracle_vectors():
    from dfturn import scorelab

    spec = importlib.util.spec_from_file_location("score_output_oracle", os.path.join(FIXTURES_B3, "score_output_oracle.py"))
    oracle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oracle)

    assert len(oracle.VECTORS) == 17
    for raw, want in oracle.VECTORS:
        ok, res = scorelab.validate(raw)
        assert ok is want, f"mismatch on {raw!r}: got={ok} ({res}) want={want}"
        if not ok:
            assert "metrics" not in str(res) and "note" not in str(res)
        else:
            o_ok, o_norm = oracle.validate(raw)
            assert o_ok and res == o_norm

    ok, norm = scorelab.validate(b'{"value": 12.5, "baseline_value": 10}')
    assert ok and scorelab.summary_line("PASS", norm) == oracle.summary_line("PASS", norm)
    assert scorelab.summary_line("UNAVAILABLE") == oracle.summary_line("UNAVAILABLE")


# ---------------------------------------------------------------------------
# T12-09 [U] R->G: Mock docker: exact hardening flags, only 4 -e names, label, secrets scrubbed
# ---------------------------------------------------------------------------
def test_t12_09_mock_docker_exact_flags_env_and_secret_scrub(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _seed_stage1(repo, state, eval_body="print('noop')\n")
    fake_bin = tmp_path / "fb"
    fake_bin.mkdir()
    log_path = str(tmp_path / "docker.log")
    _write_fake_docker(str(fake_bin), log_path, mode="pass")

    sec_k1 = "BAND_API_" + "KEY"
    sec_k2 = "OPENROUTER_API_" + "KEY"
    sec_k3 = "OPENCODE_SERVER_" + "PASSWORD"
    sec_v1, sec_v2, sec_v3 = "canary-band-val-881", "canary-or-val-882", "canary-oc-pw-883"
    env = _env(repo, state, cfg, "core-builder", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        sec_k1: sec_v1,
        sec_k2: sec_v2,
        sec_k3: sec_v3,
    })
    p = subprocess.run([os.path.join(repo, "bin", "score-lab"), "1"], cwd=repo, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stdout.strip() == "SCORE_LAB: PASS value=12.5 baseline=10 delta=2.5"

    calls = [json.loads(ln) for ln in open(log_path, encoding="utf-8") if ln.strip()]
    # Check EVERY docker CLI call has zero canary secrets in argv or child env
    for c in calls:
        joined = " ".join(c["args"])
        for sk, sv in ((sec_k1, sec_v1), (sec_k2, sec_v2), (sec_k3, sec_v3)):
            assert sk not in c["env"], f"F1 leak: {sk} in docker child env"
            assert sv not in joined and sv not in json.dumps(c["env"])

    runner_calls = [c for c in calls if "/eval/evaluator.py" in c["args"]]
    assert len(runner_calls) == 1
    ra = runner_calls[0]["args"]

    def _pair(flag):
        i = ra.index(flag)
        return ra[i + 1]

    assert _pair("--cpus") == "2"
    assert _pair("--memory") == "2g"
    assert _pair("--pids-limit") == "512"
    assert _pair("--cap-drop") == "ALL"
    assert _pair("--security-opt") == "no-new-privileges"
    assert "--read-only" in ra
    assert _pair("--tmpfs") == "/tmp:rw,size=256m"
    assert _pair("--user") not in ("", "0", "0:0", "root")
    assert _pair("--label").startswith("darkfactory.run=score-")

    e_names = {ra[i + 1].split("=", 1)[0] for i, a in enumerate(ra) if a == "-e"}
    assert e_names == {"TARGET_BASE_URL", "STAGE", "SCORE_OUT", "PYTHONDONTWRITEBYTECODE"}, e_names
    v_specs = [ra[i + 1] for i, a in enumerate(ra) if a == "-v"]
    assert any(v.endswith(":/eval/evaluator.py:ro") for v in v_specs), v_specs
    assert sum(1 for v in v_specs if not v.endswith(":ro")) == 1
    assert any(v.endswith(":/out") for v in v_specs), v_specs


# ---------------------------------------------------------------------------
# T12-10 [U] R->G: Evaluator stdout/stderr canary never leaks to stdout, receipt, or $DF_STATE
# ---------------------------------------------------------------------------
def test_t12_10_evaluator_stdout_canary_never_leaks(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _seed_stage1(repo, state, eval_body="print('canary')\n")
    fake_bin = tmp_path / "fb"
    fake_bin.mkdir()
    log_path = str(tmp_path / "docker.log")
    canary = "EVAL_EXFIL_CANARY_XYZZY_7741"
    _write_fake_docker(str(fake_bin), log_path, mode="pass", canary_stdout=canary)

    env = _env(repo, state, cfg, "core-builder", {"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"})
    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "sl-can", "--", "bin/score-lab", "1"],
        cwd=repo, env=env, capture_output=True, text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "SCORE_LAB: PASS" in p.stdout
    assert canary not in p.stdout and canary not in p.stderr

    for root_d, _dirs, files in os.walk(state):
        for fn in files:
            data = open(os.path.join(root_d, fn), "rb").read()
            assert canary.encode() not in data, f"canary leaked into {os.path.join(root_d, fn)}"


# ---------------------------------------------------------------------------
# T12-11 [U] R->G: DF_SCORE_LAB_TIMEOUT=1 and SIGTERM sweep labeled resources; status TIMEOUT/ERROR
# ---------------------------------------------------------------------------
def test_t12_11_timeout_and_sigterm_sweep_labeled_resources(tmp_path):
    # (a) Timeout -> TIMEOUT + docker rm -f & docker network rm
    d1 = tmp_path / "tmo"
    d1.mkdir()
    repo1, state1, cfg1 = _setup_repo(d1)
    _seed_stage1(repo1, state1, eval_body="import time; time.sleep(20)\n")
    fb1 = d1 / "fb"
    fb1.mkdir()
    log1 = str(d1 / "docker.log")
    _write_fake_docker(str(fb1), log1, sleep_s=10)
    env1 = _env(repo1, state1, cfg1, "core-builder", {
        "PATH": f"{fb1}:{os.environ.get('PATH', '')}",
        "DF_SCORE_LAB_TIMEOUT": "1",
    })
    p1 = subprocess.run([os.path.join(repo1, "bin", "score-lab"), "1"], cwd=repo1, env=env1, capture_output=True, text=True, timeout=20)
    assert p1.returncode == 0 and p1.stdout.strip() == "SCORE_LAB: TIMEOUT", p1.stdout + p1.stderr
    assert read_json(os.path.join(state1, "receipts", "1-score-lab.json"), {}).get("status") == "TIMEOUT"
    calls1 = [json.loads(ln)["args"] for ln in open(log1, encoding="utf-8") if ln.strip()]
    assert any(a[:2] == ["rm", "-f"] for a in calls1), calls1
    assert any(a[:2] == ["network", "rm"] for a in calls1), calls1

    # (b) SIGTERM -> ERROR + docker rm -f & docker network rm
    d2 = tmp_path / "term"
    d2.mkdir()
    repo2, state2, cfg2 = _setup_repo(d2)
    _seed_stage1(repo2, state2, eval_body="import time; time.sleep(20)\n")
    fb2 = d2 / "fb"
    fb2.mkdir()
    log2 = str(d2 / "docker.log")
    marker = str(d2 / "started.flag")
    _write_fake_docker(str(fb2), log2, sleep_s=10, marker_file=marker)
    env2 = _env(repo2, state2, cfg2, "core-builder", {
        "PATH": f"{fb2}:{os.environ.get('PATH', '')}",
        "DF_SCORE_LAB_TIMEOUT": "30",
    })
    proc = subprocess.Popen(
        [os.path.join(repo2, "bin", "score-lab"), "1"],
        cwd=repo2, env=env2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    dl = time.monotonic() + 10.0
    while not os.path.exists(marker) and time.monotonic() < dl:
        time.sleep(0.05)
    assert os.path.exists(marker), "mock runner never started"
    proc.send_signal(signal.SIGTERM)
    out2, err2 = proc.communicate(timeout=15)
    assert "SCORE_LAB: ERROR" in out2, out2 + err2
    assert read_json(os.path.join(state2, "receipts", "1-score-lab.json"), {}).get("status") == "ERROR"
    calls2 = [json.loads(ln)["args"] for ln in open(log2, encoding="utf-8") if ln.strip()]
    assert any(a[:2] == ["rm", "-f"] for a in calls2), calls2
    assert any(a[:2] == ["network", "rm"] for a in calls2), calls2


# ---------------------------------------------------------------------------
# T12-12 [U] R->G: Score lab line in CRAFT_REVIEW and STAGE_DONE handoff iff fresh receipt
# ---------------------------------------------------------------------------
def test_t12_12_handoff_score_lab_line_fresh_vs_absent_vs_stale(tmp_path, monkeypatch):
    from dfturn import handoff

    repo, state, cfg = _setup_repo(tmp_path)
    head_sha, tree_sha = _seed_stage1(repo, state)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)

    # Absent -> no Score lab line
    assert "Score lab:" not in handoff.build_handoff(repo, head_sha, 1, "CRAFT", "CRAFT_REVIEW", "NONE")
    assert "Score lab:" not in handoff.build_handoff(repo, head_sha, 1, "DONE", "STAGE_DONE", "NONE")

    # Fresh PASS receipt -> exact Score lab line in both CRAFT_REVIEW and STAGE_DONE
    os.makedirs(os.path.join(state, "receipts"), exist_ok=True)
    rec_path = os.path.join(state, "receipts", "1-score-lab.json")
    write_json(rec_path, {
        "schema": "df.score-lab/1",
        "stage": 1,
        "status": "PASS",
        "stage_tree": tree_sha,
        "normalized": {"value": 12.5, "baseline_value": 10.0},
        "value": 12.5,
        "baseline_value": 10.0,
        "delta": 2.5,
    })
    blk_cr = handoff.build_handoff(repo, head_sha, 1, "CRAFT", "CRAFT_REVIEW", "NONE")
    blk_dn = handoff.build_handoff(repo, head_sha, 1, "DONE", "STAGE_DONE", "NONE")
    assert "Score lab: PASS value=12.5 baseline=10 delta=2.5" in blk_cr, blk_cr
    assert "Score lab: PASS value=12.5 baseline=10 delta=2.5" in blk_dn, blk_dn

    # Stale receipt (stage_tree mismatch) -> omitted
    write_json(rec_path, {
        "schema": "df.score-lab/1",
        "stage": 1,
        "status": "PASS",
        "stage_tree": "0" * 40,
        "normalized": {"value": 12.5, "baseline_value": 10.0},
    })
    assert "Score lab:" not in handoff.build_handoff(repo, head_sha, 1, "CRAFT", "CRAFT_REVIEW", "NONE")
    assert "Score lab:" not in handoff.build_handoff(repo, head_sha, 1, "DONE", "STAGE_DONE", "NONE")
