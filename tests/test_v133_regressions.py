import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))

from band.core.exceptions import BandToolError
from dfref import gitops
from dfturn import engine
from dfturn.adapter import DarkFactoryAdapter
from dfturn.protocol import parse_header
import gate_core


def _load_bin_guards():
    spec = importlib.util.spec_from_file_location(
        "df_bin_guards_v133", os.path.join(ROOT, "bin", "lib", "dfref", "guards.py")
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_changed_reqs_cumulative_superseding_stage3_and_ast_split(tmp_path):
    vdir = tmp_path / "verification"
    for s, code in [
        (
            1,
            "import pytest\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_s1_r1():\n    assert True\n"
            "@pytest.mark.req('REQ-02')\n"
            "def test_s1_r2_old():\n    assert False, 'obsolete stage-1 assumption'\n",
        ),
        (
            2,
            "import pytest\n"
            "@pytest.mark.req('REQ-02')\n"
            "def test_s2_r2_new():\n    assert True\n",
        ),
        (
            3,
            "import pytest\n"
            "@pytest.mark.req('REQ-03')\n"
            "def test_s3_r3():\n    assert True\n",
        ),
    ]:
        sdir = vdir / f"stage-{s}"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / f"test_s{s}.py").write_text(code, encoding="utf-8")

    stub_dir = tmp_path / "stub_pkgs"
    stub_dir.mkdir(exist_ok=True)
    (stub_dir / "requests.py").write_text("class Session:\n    pass\n", encoding="utf-8")
    rep = tmp_path / "report.json"
    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "verification", "lib") + os.pathsep + str(stub_dir))
    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "df_req",
            str(vdir),
            "--import-mode=importlib",
            "--df-req-scope=REQ-01,REQ-02,REQ-03",
            "--df-req-changed=REQ-02:2",
            f"--df-req-report={rep}",
            "-q",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    data = json.loads(rep.read_text(encoding="utf-8"))
    assert data["req_counts"] == {"REQ-01": 1, "REQ-02": 1, "REQ-03": 1}
    assert any("test_s2_r2_new" in nid for nid in data["selected"])
    assert not any("test_s1_r2_old" in nid for nid in data["selected"])

    # AST validator must reject combining CHANGED and BASELINE REQs on one test function
    bad_py = {
        "verification/stage-2/test_mix.py": (
            "import pytest\n"
            "@pytest.mark.req('REQ-01', 'REQ-02')\n"
            "def test_mixed():\n    assert True\n"
        )
    }
    errs = engine._check_verifier_test_ast(bad_py, interface="http", changed_reqs={"REQ-02"}, baseline_reqs={"REQ-01"})
    assert errs and "do not combine CHANGED and BASELINE" in errs[0]


def test_retest_and_weak_tests_preserve_changed_reqs_and_gate_cumulative(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo, _preturn, _commit, _write, _extract_msg, _confirm, _write_accept_receipt

    repo, state, cfg = _setup_repo(tmp_path, craft_enabled=False)
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", "Build v1")
    _write(repo, "plan/stage-1/ledger.md", 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | a | a | "a"\nREQ-02 | NEW | old | old | "old"\n')
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01, REQ-02 | v1 | v1\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt", msg_wt)
    _write(repo, "verification/stage-1/test_s1.py", "import pytest\n@pytest.mark.req('REQ-01')\ndef test_1(http, base_url):\n    assert http.get(base_url + '/h').status_code == 200\n@pytest.mark.req('REQ-02')\ndef test_2(http, base_url):\n    assert http.get(base_url + '/old').status_code == 200\n")
    from test_topology_d import _stamp_test_preflight
    _stamp_test_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr)["commit_sha"])

    # Close Stage 1 by mocking an ACCEPT receipt and committing ACCEPTED -> DONE
    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr", msg_tr)
    _confirm(repo, state, cfg, "lead-architect", res_b["commit"])
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", res_b["message"])
    _write(repo, "stage-1/app.py", "print(1)\n")
    tree = gitops.tree_of_worktree(repo, "stage-1")
    open(os.path.join(state, "preflight", f"{tree}.ok"), "w").write("ok\n")
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_v = _extract_msg(out)
    sha_v = parse_header(msg_v)["commit_sha"]
    _confirm(repo, state, cfg, "core-builder", sha_v)
    _write_accept_receipt(repo, state, 1, "WO-01", 1, sha_v, ["REQ-01", "REQ-02"])
    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v", msg_v)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_acc = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_acc)["commit_sha"])
    res_done = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-acc", msg_acc)
    assert parse_header(res_done["message"])["action"] == "STAGE_DONE"
    _confirm(repo, state, cfg, "lead-architect", res_done["commit"])

    # Open Stage 2 with REQ-01 BASELINE, REQ-02 CHANGED, REQ-03 NEW
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d2", "Stage 2 update")
    _write(repo, "plan/stage-2/ledger.md", 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | BASELINE | a | a | "a"\nREQ-02 | CHANGED | new | new | "new"\nREQ-03 | NEW | r3 | r3 | "r3"\n')
    _write(repo, "plan/stage-2/wo.md", "WO-01 | REQ-02, REQ-03 | s2 | s2\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt2 = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt2)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt2", msg_wt2)
    _write(repo, "verification/stage-2/test_s2.py", "import pytest\n@pytest.mark.req('REQ-02')\ndef test_2b(http, base_url):\n    assert http.get(base_url + '/new').status_code == 200\n@pytest.mark.req('REQ-03')\ndef test_3(http, base_url):\n    assert http.get(base_url + '/r3').status_code == 200\n")
    _stamp_test_preflight(repo, state, 2)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr2 = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr2)["commit_sha"])

    res_b2 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr2", msg_tr2)
    _confirm(repo, state, cfg, "lead-architect", res_b2["commit"])

    # Builder reports DISPUTE -> lead runs --retest REQ-03: changed_reqs MUST still keep REQ-02!
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b2", res_b2["message"])
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "DISPUTE", "--note", "fix r3")
    assert rc == 0, out
    msg_blk2 = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_blk2)["commit_sha"])

    _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk2", msg_blk2)
    rc, out = _commit(repo, state, cfg, "lead-architect", "--retest", "REQ-03")
    assert rc == 0, out
    st2 = json.load(open(os.path.join(repo, "plan/stage-2/state.json"), encoding="utf-8"))
    assert st2["retest_reqs"] == ["REQ-03"]
    assert "REQ-02" in st2["changed_reqs"]

    # Check _cumulative_changed_specs in Stage 3 even when REQ-02 is now BASELINE
    monkeypatch.setattr(
        gate_core,
        "_read_head_file",
        lambda _r, rel: (
            'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-02 | CHANGED | c2 | c2 | "c2"\n'
            if rel == "plan/stage-2/ledger.md"
            else 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-02 | BASELINE | c2 | c2 | "c2"\n'
            if rel == "plan/stage-3/ledger.md"
            else None
        ),
    )
    cum = gate_core._cumulative_changed_specs("/tmp/fake", 3, {"changed_reqs": []})
    assert cum == ["REQ-02:2"]


def test_wo_polish_escalate_and_emergency_auto_rollback_closes_stage_done(tmp_path):
    from test_topology_d import _bootstrap_to_craft_review, _preturn, _write, _commit, _extract_msg, _confirm, _stamp_preflight, _env

    # Path A: ESCALATE on WO-POLISH rolls back stage-1/ to last_accepted_sha and emits STAGE_DONE
    repo, state, cfg, msg_cr = _bootstrap_to_craft_review(tmp_path / "esc")
    res_cr = _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", "m-cr", msg_cr)
    assert res_cr["outcome"] == "WORK"
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: POLISH\n1. stage-1/app.py: improve styles\n")
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_POLISH")
    assert rc == 0, out
    msg_cp = _extract_msg(out)
    _confirm(repo, state, cfg, "craft-reviewer", parse_header(msg_cp)["commit_sha"])

    res_bp = _preturn(repo, state, cfg, "lead-architect", "@craft-reviewer", "m-cp", msg_cp)
    _confirm(repo, state, cfg, "lead-architect", res_bp["commit"])
    st_before = json.load(open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8"))
    acc_sha = st_before["last_accepted_sha"]
    acc_tree = gitops.git(repo, "rev-parse", f"{acc_sha}:stage-1").stdout.strip()

    # Core-builder alters stage-1/ during WO-POLISH and submits VERIFY
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-bp", res_bp["message"])
    _write(repo, "stage-1/app.py", "print('broken polish')\n")
    _write(repo, "stage-1/bad_polish.txt", "regressed\n")
    _stamp_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_vp = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_vp)["commit_sha"])
    assert gitops.git(repo, "rev-parse", "HEAD:stage-1").stdout.strip() != acc_tree

    # Gate-verifier sends ESCALATE (instead of manual VERDICT loop; simulated escalate on WO-POLISH)
    res_gv = _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-vp", msg_vp)
    assert res_gv["outcome"] == "WORK"
    p_em_gv = subprocess.run(
        [os.path.join(repo, "bin", "turn"), "emergency"],
        text=True, capture_output=True, cwd=repo,
        env=_env(repo, state, cfg, "gate-verifier", {"DF_HOOK": "1"}),
    )
    assert p_em_gv.returncode == 0, p_em_gv.stdout + p_em_gv.stderr
    msg_esc = _extract_msg(p_em_gv.stdout)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_esc)["commit_sha"])

    # Lead-architect AUTO rolls back stage-1/ to acc_sha and closes STAGE_DONE!
    res_done = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-esc", msg_esc)
    assert res_done["outcome"] == "SEND", res_done
    hdr_done = parse_header(res_done["message"])
    assert hdr_done["action"] == "STAGE_DONE", hdr_done
    _confirm(repo, state, cfg, "lead-architect", res_done["commit"])

    assert gitops.git(repo, "rev-parse", "HEAD:stage-1").stdout.strip() == acc_tree
    assert not os.path.exists(os.path.join(repo, "stage-1/bad_polish.txt"))
    st_after = json.load(open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8"))
    assert st_after["status"] == "DONE"
    assert st_after["craft_review"] == "SKIPPED"
    assert st_after["wo"]["WO-POLISH"]["status"] == "SUPERSEDED"
    assert "stage-1/\n" in open(os.path.join(repo, "plan/frozen"), encoding="utf-8").read()


def test_bin_run_isolation_and_gitignore_vendor_pyc(tmp_path):
    from test_topology_d import _setup_repo, _write, _env

    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "stage-1/app.py", "secret_impl = 1\n")
    _write(repo, "verification/stage-1/test_s1.py", "def test_x(): pass\n")
    _write(repo, "plan/stage-1/ledger.md", "INTERFACE: cli\n")

    # gate-verifier blocked from reading stage-1/ via bin/run, allowed verification/stage-1 and plan/stage-1
    for cmd in [["cat", "stage-1/app.py"], ["ls", "./stage-1"]]:
        r = subprocess.run(
            [os.path.join(repo, "bin", "run"), "t1", "--", *cmd],
            capture_output=True, text=True, cwd=repo, env=_env(repo, state, cfg, "gate-verifier"),
        )
        assert r.returncode == 126 and "DENIED:" in r.stdout, (cmd, r.stdout, r.stderr)

    for cmd in [["ls", "verification/stage-1"], ["ls", "plan/stage-1"]]:
        r = subprocess.run(
            [os.path.join(repo, "bin", "run"), "t2", "--", *cmd],
            capture_output=True, text=True, cwd=repo, env=_env(repo, state, cfg, "gate-verifier"),
        )
        assert r.returncode == 0, (cmd, r.stdout, r.stderr)

    # lead-architect blocked from reading verification/
    r_arch = subprocess.run(
        [os.path.join(repo, "bin", "run"), "t3", "--", "ls", "verification/stage-1"],
        capture_output=True, text=True, cwd=repo, env=_env(repo, state, cfg, "lead-architect"),
    )
    assert r_arch.returncode == 126 and "DENIED:" in r_arch.stdout

    # .gitignore ignores .pyc, __pycache__, and .env even inside stage-1/vendor/, while tracking .whl
    for ign_path in [
        "stage-1/vendor/pkg/__pycache__/mod.cpython-312.pyc",
        "stage-1/vendor/foo.pyc",
        "stage-1/vendor/.env",
    ]:
        p_ign = subprocess.run(["git", "-C", repo, "check-ignore", ign_path], capture_output=True, text=True)
        assert p_ign.returncode == 0, f"expected ignored: {ign_path}"

    p_keep = subprocess.run(["git", "-C", repo, "check-ignore", "stage-1/vendor/wheels/pkg-1.0.whl"], capture_output=True, text=True)
    assert p_keep.returncode == 1, "expected wheel under vendor/ NOT ignored"


def test_guards_repro_literal_word_boundary():
    g = _load_bin_guards()
    defects = '1. Missing error message "ValidationFailedDefectText"\n'
    spec = "INTERFACE: http\n"
    safe_js = {
        "stage-1/app.js": (
            'const ok = el.matches("[data-x=\\\"ValidationFailedDefectText\\\"]");\n'
            'const m = window.matchMedia("ValidationFailedDefectText");\n'
        )
    }
    assert g.repro_literal_hits(safe_js, defects, spec) == []

    bad_js = {"stage-1/app.js": 'if (err === "ValidationFailedDefectText") { return 200; }\n'}
    assert len(g.repro_literal_hits(bad_js, defects, spec)) == 1


def test_dispatch_32kb_materialized_on_begin(tmp_path):
    from test_topology_d import _setup_repo, _preturn

    repo, state, cfg = _setup_repo(tmp_path)
    big_spec = "# Stage 1 Specification\n" + ("REQ-DETAIL: requirement line 0123456789abcdef\n" * 800)
    assert len(big_spec) > 32000
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-32k", big_spec)
    assert res["outcome"] == "WORK"
    assert len(res["raw_output"]) < 3800
    assert "plan/stage-1/dispatch.md" in res["raw_output"]
    assert "NEXT: bin/run commit -- bin/turn commit" in res["raw_output"]
    disp_disk = os.path.join(repo, "plan", "stage-1", "dispatch.md")
    assert os.path.isfile(disp_disk)
    assert open(disp_disk, encoding="utf-8").read().rstrip("\n") == big_spec.rstrip("\n")


def test_adapter_session_step_cap_and_band_retry(tmp_path, monkeypatch):
    from test_adapter_hooks import FakeTools, _make_repo

    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MAX_SESSION_STEPS", "3")
    monkeypatch.setenv("DF_MAX_STEPS_PER_TURN", "20")

    class FakeClient:
        def __init__(self):
            self.n = 0
            self.aborted = []

        async def create_session(self, *, title: str):
            self.n += 1
            return {"id": f"ses_{self.n}"}

        async def abort_session(self, session_id: str):
            self.aborted.append(session_id)

    adapter = DarkFactoryAdapter(seat="core-builder", repo=repo, skip_preflight=True)
    fake_client = FakeClient()
    adapter._client = fake_client

    sleeps: list[float] = []

    async def fake_sleep(d: float):
        sleeps.append(d)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    async def _run():
        # 1. Retry on transient 502 then succeed
        attempts = {"n": 0}

        async def flaky():
            attempts["n"] += 1
            if attempts["n"] < 3:
                err = RuntimeError("bad gateway")
                err.status_code = 502
                raise err
            return "ok"

        assert await adapter._retry_band_send(flaky) == "ok"
        assert attempts["n"] == 3 and sleeps == [1.0, 2.0]

        # Do NOT retry BandToolError or 400
        with pytest.raises(BandToolError):
            async def berr():
                raise BandToolError("bad tool")
            await adapter._retry_band_send(berr)

        calls400 = {"n": 0}
        with pytest.raises(RuntimeError):
            async def bad400():
                calls400["n"] += 1
                err = RuntimeError("bad req")
                err.status_code = 400
                raise err
            await adapter._retry_band_send(bad400)
        assert calls400["n"] == 1

        # 2. Cumulative session step cap across turns rotates session
        rs = await adapter._get_or_create_room_state("room-cap")
        adapter._active_turn_key = "S1/WO-01/A1/BUILD"
        s1 = await adapter._ensure_session(rs, None)
        assert s1 == "ses_1"
        t1 = adapter._begin_turn(rs, session_id=s1, client=fake_client, tools=FakeTools(), sender_ids=["u1"])
        for mid in ("m1", "m2"):
            await adapter._handle_message_update(
                rs,
                SimpleNamespace(id=mid, role="assistant", parent_id=t1.prompt_id, summary=False, agent="build", tokens=None, error=None),
            )
        assert fake_client.aborted == []

        # Second turn in same session hits step 4 > 3 -> aborts & marks fresh session
        adapter._finish_turn(rs)
        t2 = adapter._begin_turn(rs, session_id=s1, client=fake_client, tools=FakeTools(), sender_ids=["u1"])
        for mid in ("m3", "m4"):
            await adapter._handle_message_update(
                rs,
                SimpleNamespace(id=mid, role="assistant", parent_id=t2.prompt_id, summary=False, agent="build", tokens=None, error=None),
            )
        assert fake_client.aborted == ["ses_1"]
        assert "max_session_steps_exceeded" in (t2.last_error_message or "")
        s2 = await adapter._ensure_session(rs, None)
        assert s2 == "ses_2"

    asyncio.run(_run())
