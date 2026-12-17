"""V1.3.6 Batch 2 T6: multi-spec queue, FINAL_REPORT, fresh-run, room arming, release-check --selftest.

All 15 tests (T6-01..T6-15) are R->G against 405eefe.
"""
from __future__ import annotations

import asyncio
import builtins
import datetime
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, hookcheck, inbox, outbox  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import adapter as df_adapter  # noqa: E402
from dfturn import engine, protocol, specfile  # noqa: E402

MENTION = "@[[991e9ccd-db35-47c5-bf31-594b046df040]]"
UUID_A = "11111111-2222-3333-4444-555555555555"
UUID_B = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
UUID_C = "22222222-3333-4444-5555-666666666666"


def _set_roots(cfg: str, roots: list[str]) -> None:
    d = json.load(open(cfg, encoding="utf-8"))
    d["kickoff_roots"] = roots
    json.dump(d, open(cfg, "w", encoding="utf-8"))


def _make_specs(tmp_path, count: int = 4) -> tuple[str, list[str]]:
    kroot = tmp_path / "kickoff"
    sdir = kroot / "demo" / "spec"
    sdir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for i in range(1, count + 1):
        p = sdir / f"stage-{i}.md"
        p.write_bytes(
            f"# Stage {i} Spec\nUNIQUE_BODY_MARKER_STAGE_{i}\n- endpoint /s{i}\n".encode("utf-8")
        )
        paths.append(str(p))
    return str(kroot), paths


def _write_ledger_and_wo(repo: str, stage: int, req_id: str = "REQ-01") -> None:
    from test_topology_d import _write

    if stage == 1:
        ledger = (
            "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
            f'{req_id} | NEW | s1 | GET /health returns 200 | "ok"\n'
        )
    else:
        ledger = (
            "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
            'REQ-01 | BASELINE | s1 | GET /health returns 200 | "ok"\n'
            f'{req_id} | NEW | s{stage} | GET /s{stage} returns 200 | "ok"\n'
        )
    _write(repo, f"plan/stage-{stage}/ledger.md", ledger)
    _write(repo, f"plan/stage-{stage}/wo.md", f"WO-01 | {req_id} | stage {stage} | stage-{stage}/app.py\n")


def _seed_closed_stage(
    repo: str,
    state_dir: str,
    stage: int,
    status: str,
    spec_queue: list[dict],
    *,
    dispatch_author: str = "@human",
    queue_run: bool = True,
    with_stage_dir: bool = True,
    receipts: list[dict] | None = None,
) -> str:
    from test_topology_d import _write

    st = {
        "schema": "df.plan/1",
        "stage": stage,
        "status": status,
        "current": status,
        "dispatch_author": dispatch_author,
        "dispatch_tag": f"D{stage:08x}",
        "interface": "http",
        "health": "/health",
        "request_limit": None,
        "concurrency_limit": None,
        "sla_probe_paths": [],
        "ui_paths": ["/"],
        "n_wo_initial": 1,
        "icap": 5,
        "interventions": 0,
        "baseline_reqs": [],
        "changed_reqs": [],
        "removed_reqs": [],
        "clarified_reqs": [],
        "retest_reqs": [],
        "last_accepted_sha": "a" * 40,
        "dispatch_message_id": f"m-s{stage}",
        "stage_opened_at": 1000.0,
        "stage_ended_at": 1045.5,
        "craft_review": "APPROVED" if status == "DONE" else "SKIPPED",
        "wo_order": ["WO-01"],
        "wo": {
            "WO-01": {
                "reqs": ["REQ-01"],
                "status": "ACCEPTED" if status == "DONE" else "OPEN",
                "restore": "keep",
                "accepted_sha": ("a" * 40) if status == "DONE" else None,
            }
        },
    }
    if queue_run:
        st["queue_run"] = True
        st["spec_queue"] = list(spec_queue)
    _write(repo, f"plan/stage-{stage}/state.json", json.dumps(st, indent=2) + "\n")
    _write(
        repo,
        f"plan/stage-{stage}/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | ok | "ok"\n',
    )
    _write(repo, f"plan/stage-{stage}/wo.md", "WO-01 | REQ-01 | ok | stage-1/app.py\n")
    _write(repo, f"plan/stage-{stage}/report.md", f"# Stage {stage} Report\n")
    if with_stage_dir:
        _write(repo, f"stage-{stage}/app.py", "print('ok')\n")
    if receipts:
        for i, rc in enumerate(receipts, start=1):
            _write(repo, f"review/stage-{stage}/receipts/WO-01-a{i}.json", json.dumps(rc, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", f"OPERATOR: seed closed stage {stage} ({status})"], check=True, env=env)
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


class _FakeTools:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.no_replies: list[str] = []
        self.participants: list = []
        self.agent_id = "aid-lead"

    async def send_message(self, content: str, mentions=None):
        self.sent.append({"content": content, "mentions": mentions})

    async def no_reply(self, reason: str = ""):
        self.no_replies.append(reason)


class _FakeRest:
    def __init__(self) -> None:
        self.posted: list[dict] = []
        self.agent_api_messages = self

    async def create_agent_chat_message(self, room_id: str, message):
        self.posted.append({"room_id": room_id, "content": message.content, "mentions": getattr(message, "mentions", [])})


class _LeadQueueTestAdapter(df_adapter.DarkFactoryAdapter):
    """Captures internal re-entry messages and records preturn output without calling an LLM."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.reinject_calls: list[dict] = []
        self.model_turns: list[str] = []

    async def _run_internal_reinject(self, room_id, msg, participants_msg=None, contacts_msg=None, *, is_pause_probe=False, tools_override=None):
        self.reinject_calls.append({"room_id": room_id, "id": msg.id, "sender": msg.sender_name, "content": msg.content})
        await super()._run_internal_reinject(
            room_id, msg, participants_msg, contacts_msg, is_pause_probe=is_pause_probe, tools_override=tools_override
        )

    async def on_turn(self, messages, tools, history, participants_msg, contacts_msg, *, is_session_bootstrap, room_id):
        await super().on_turn(messages, tools, history, participants_msg, contacts_msg, is_session_bootstrap=is_session_bootstrap, room_id=room_id)


def _make_lead_adapter(repo: str, monkeypatch, state_dir: str, cfg: str, kroot: str | None = None) -> tuple[_LeadQueueTestAdapter, _FakeRest]:
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state_dir)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "lead-architect")
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state_dir, "none"))
    monkeypatch.setattr(engine, "HOST_CONFIG_PATH", cfg)
    if kroot is not None:
        monkeypatch.setenv("DF_KICKOFF_ROOTS", kroot)
    ad = _LeadQueueTestAdapter(
        seat="lead-architect",
        repo=repo,
        opencode_url="http://127.0.0.1:4096",
        provider_id="openrouter",
        model_id="qwen/test",
        turn_timeout_s=60,
    )
    rest = _FakeRest()
    ad._rest = rest
    return ad, rest


def _make_stub_host_env(tmp_path, *, room_id: str = UUID_A, budget_mode: str = "pass", release_mode: str = "unavail", docker_fail: bool = False):
    """Create isolated repo + installed host dir + stub bins for factory-ctl tests (T6-10..13)."""
    from test_v134_host import _clean_repo

    repo_ret = _clean_repo(tmp_path)
    repo = str(repo_ret[0] if isinstance(repo_ret, tuple) else repo_ret)
    host_dir = tmp_path / "host"
    host_dir.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "fctl_state"
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    # Install host templates into tmp host_dir
    env_inst = dict(os.environ)
    env_inst.pop("DF_SEAT", None)
    r_inst = subprocess.run(
        ["bash", os.path.join(repo, "host", "install.sh"), "--target", str(host_dir), "--sync-config"],
        cwd=repo,
        env=env_inst,
        capture_output=True,
        text=True,
    )
    assert r_inst.returncode == 0, r_inst.stdout + r_inst.stderr

    # Seed base-images.txt and df-execd stub
    (host_dir / "base-images.txt").write_text("python:3.12-alpine\nscratch\n", encoding="utf-8")
    execd = host_dir / "df-execd"
    execd.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    execd.chmod(0o755)

    # Fake opencode binary that logs launch attempts and optionally binds a port
    oc_log = tmp_path / "opencode_invocations.log"
    oc_bin = fake_bin / "opencode"
    oc_bin.write_text(
        "#!/usr/bin/env python3\n"
        "import http.server, os, socketserver, sys\n"
        f"open({str(oc_log)!r}, 'a').write(' '.join(sys.argv) + '\\n')\n"
        "port = int(sys.argv[sys.argv.index('--port') + 1]) if '--port' in sys.argv else 0\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        self.send_response(401); self.end_headers()\n"
        "if port:\n"
        "    socketserver.TCPServer.allow_reuse_address = True\n"
        "    with socketserver.TCPServer(('127.0.0.1', port), H) as s:\n"
        "        s.serve_forever()\n",
        encoding="utf-8",
    )
    oc_bin.chmod(0o755)

    # Fake docker binary
    docker_bin = fake_bin / "docker"
    docker_rc = "1" if docker_fail else "0"
    docker_bin.write_text(
        "#!/usr/bin/env bash\n"
        'cmd="${1:-}"\n'
        f'if [[ "{docker_rc}" != "0" ]]; then echo "docker stub fail" >&2; exit 1; fi\n'
        'case "$cmd" in\n'
        '  info) exit 0 ;;\n'
        '  image) exit 0 ;;\n'
        '  images) exit 0 ;;\n'
        '  ps) exit 0 ;;\n'
        '  rm|rmi) exit 0 ;;\n'
        '  *) exit 0 ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    docker_bin.chmod(0o755)

    # Local stub HTTP server for OpenRouter budget-check (started per test if needed)
    # Write seats.env with benign dummy values (zero secretscan hits)
    bk = "BAND_API_" + "KEY"
    ok = "OPENROUTER_API_" + "KEY"
    seats_lines = [
        f"DF_ROOM_ID={room_id}",
        "DF_TURN_BUDGET_S=1200",
        "BAND_REST_URL=http://127.0.0.1:9",
        "BAND_WS_URL=ws://127.0.0.1:9",
        f"{bk}_LEAD_ARCHITECT=dummy-lead",
        f"{bk}_CORE_BUILDER=dummy-builder",
        f"{bk}_GATE_VERIFIER=dummy-verifier",
        f"{bk}_CRAFT_REVIEWER=dummy-craft",
    ]
    if budget_mode != "nokey":
        seats_lines.append(f"{ok}=dummy-openrouter-val")
    seats_env = host_dir / "seats.env"
    seats_env.write_text("\n".join(seats_lines) + "\n", encoding="utf-8")
    seats_env.chmod(0o600)

    # Make band-adapter stay alive briefly if start succeeds (for T6-10 positive test)
    return {
        "repo": repo,
        "host_dir": host_dir,
        "state_dir": state_dir,
        "fake_bin": fake_bin,
        "oc_bin": oc_bin,
        "oc_log": oc_log,
        "fctl": str(host_dir / "factory-ctl"),
        "install_out": r_inst.stdout,
    }


# ---------------------------------------------------------------------------
# T6-01 [U] R->G: requested_paths() parsing & validation
# ---------------------------------------------------------------------------
def test_t6_01_requested_paths_parsing_and_rejection():
    body4 = (
        f"{MENTION}\n"
        "SPEC_FILE: /k/s1.md\n"
        "@lead-architect SPEC_FILE: /k/s2.md\n"
        "\n"
        "SPEC_FILE:   /k/s3.md  \n"
        "SPEC_FILE: /k/s4.md\n"
    )
    assert specfile.requested_paths(body4) == ["/k/s1.md", "/k/s2.md", "/k/s3.md", "/k/s4.md"]
    # Single-line parity
    assert specfile.requested_paths("SPEC_FILE: /k/s1.md") == ["/k/s1.md"]
    assert specfile.requested_path("SPEC_FILE: /k/s1.md") == "/k/s1.md"
    assert specfile.requested_paths("ordinary inline prompt") == []

    # Reject mixed text
    with pytest.raises(specfile.SpecFileError):
        specfile.requested_paths("SPEC_FILE: /k/s1.md\nplease optimize latency")
    # Reject duplicates
    with pytest.raises(specfile.SpecFileError, match="duplicate"):
        specfile.requested_paths("SPEC_FILE: /k/s1.md\nSPEC_FILE: /k/s1.md")
    with pytest.raises(specfile.SpecFileError, match="duplicate"):
        specfile.requested_paths("SPEC_FILE: /k/s1.md\nSPEC_FILE: /k//s1.md")
    # Reject > 8 lines (9 lines)
    nine = "\n".join(f"SPEC_FILE: /k/s{i}.md" for i in range(1, 10))
    with pytest.raises(specfile.SpecFileError, match="at most 8"):
        specfile.requested_paths(nine)
    # Reject EVALUATOR:
    with pytest.raises(specfile.SpecFileError, match="EVALUATOR"):
        specfile.requested_paths("SPEC_FILE: /k/s1.md\nEVALUATOR: python score.py")


# ---------------------------------------------------------------------------
# T6-02 [U] R->G: 4-spec dispatch is stat-only on specs[1:], handles mode 000, logs QUEUED without content
# ---------------------------------------------------------------------------
def test_t6_02_four_spec_dispatch_stat_only_and_chmod_000(tmp_path, monkeypatch):
    from test_topology_d import _commit, _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 4)
    _set_roots(cfg, [kroot])

    # Make spec 4 unreadable (mode 000) to prove os.stat works with 0 bytes read
    os.chmod(specs[3], 0o000)
    try:
        queued_set = {os.path.realpath(p) for p in specs[1:]}
        real_open = builtins.open
        real_os_open = os.open

        def guard_open(file, *a, **kw):
            if isinstance(file, (str, os.PathLike)) and os.path.realpath(os.fspath(file)) in queued_set:
                raise AssertionError(f"forbidden open() on queued spec: {file}")
            return real_open(file, *a, **kw)

        def guard_os_open(path, *a, **kw):
            if isinstance(path, (str, os.PathLike)) and os.path.realpath(os.fspath(path)) in queued_set:
                raise AssertionError(f"forbidden os.open() on queued spec: {path}")
            return real_os_open(path, *a, **kw)

        monkeypatch.setenv("DF_REPO", repo)
        monkeypatch.setenv("DF_STATE", state)
        monkeypatch.setenv("DF_CONFIG", cfg)
        monkeypatch.setenv("DF_SEAT", "lead-architect")
        monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
        monkeypatch.setattr(engine, "HOST_CONFIG_PATH", cfg)
        body = "\n".join(f"SPEC_FILE: {p}" for p in specs)
        inbox.write_inbox("lead-architect", "@human", "m-q4", body)

        with mock.patch.object(builtins, "open", side_effect=guard_open), \
             mock.patch.object(os, "open", side_effect=guard_os_open):
            out_text, rc = engine.cmd_begin()

        assert rc == 0 and "OUTCOME: WORK" in out_text, out_text
        assert open(os.path.join(repo, "plan", "stage-1", "dispatch.md"), "rb").read() == open(specs[0], "rb").read()
        assert not os.path.exists(os.path.join(repo, "plan", "stage-2"))

        _write_ledger_and_wo(repo, 1)
        _commit(repo, state, cfg, "lead-architect")

        st1 = json.loads(subprocess.check_output(["git", "-C", repo, "show", "HEAD:plan/stage-1/state.json"], text=True))
        sq = st1.get("spec_queue")
        assert isinstance(sq, list) and len(sq) == 3, st1
        for idx, ent in enumerate(sq, start=2):
            assert ent["stage"] == idx
            assert ent["path"] == specs[idx - 1]
            st_real = os.stat(specs[idx - 1])
            assert ent["bytes"] == st_real.st_size
            assert ent["mtime_ns"] == st_real.st_mtime_ns
        assert st1.get("queue_run") is True

        slog = open(os.path.join(state, "logs", "spec-file.log"), encoding="utf-8").read()
        for idx in (2, 3, 4):
            assert f"QUEUED stage={idx} path={specs[idx - 1]} bytes=" in slog, slog
            assert f"UNIQUE_BODY_MARKER_STAGE_{idx}" not in slog
    finally:
        os.chmod(specs[3], 0o644)


# ---------------------------------------------------------------------------
# T6-03 [U] R->G: Invalid queued spec refuses entire dispatch with zero side effects
# ---------------------------------------------------------------------------
def test_t6_03_invalid_queued_spec_refuses_entire_dispatch(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    _set_roots(cfg, [kroot])

    outside = tmp_path / "outside.md"
    outside.write_text("# outside\n", encoding="utf-8")
    empty_f = tmp_path / "kickoff" / "demo" / "spec" / "empty.md"
    empty_f.write_bytes(b"")
    dir_p = tmp_path / "kickoff" / "demo" / "spec" / "adir"
    dir_p.mkdir()
    huge_f = tmp_path / "kickoff" / "demo" / "spec" / "huge.md"
    huge_f.write_bytes(b"x" * (specfile.MAX_SPEC_BYTES + 10))

    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "lead-architect")
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setattr(engine, "HOST_CONFIG_PATH", cfg)

    head_before = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
    for i, bad in enumerate([str(outside), str(empty_f), str(dir_p), str(huge_f)], start=1):
        inbox.write_inbox("lead-architect", "@human", f"m-bad-{i}", f"SPEC_FILE: {specs[0]}\nSPEC_FILE: {bad}\n")
        out_text, rc = engine.cmd_begin()
        assert rc == 0 and "OUTCOME: NO_REPLY" in out_text and "SPEC_FILE refused" in out_text, out_text
        assert not os.path.exists(os.path.join(repo, "plan", "stage-1"))
        assert not os.path.exists(os.path.join(state, "inbox", "dispatch-stage-1.md"))
        assert subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip() == head_before

    # Stage number 1 was NOT burned: a subsequent valid dispatch still opens stage 1
    inbox.write_inbox("lead-architect", "@human", "m-good", f"SPEC_FILE: {specs[0]}\nSPEC_FILE: {specs[1]}\n")
    out_ok, rc_ok = engine.cmd_begin()
    assert rc_ok == 0 and "STAGE: 1" in out_ok, out_ok


# ---------------------------------------------------------------------------
# T6-04 [U] R->G: STAGE_DONE(1) Queue line + internal lead re-entry opens stage 2 cleanly
# ---------------------------------------------------------------------------
def test_t6_04_stage_done_queue_line_and_internal_reentry_opens_stage2(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 3)
    _set_roots(cfg, [kroot])
    q2 = specfile.stat_spec(specs[1], [kroot])
    q3 = specfile.stat_spec(specs[2], [kroot])
    queue = [{"stage": 2, **q2}, {"stage": 3, **q3}]

    # Seed OPEN stage 1 with queue, then close stage 1 via _close_stage_done
    _seed_closed_stage(repo, state, 1, "OPEN", queue, dispatch_author="@alice")
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "lead-architect")
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    st1 = json.loads(subprocess.check_output(["git", "-C", repo, "show", "HEAD:plan/stage-1/state.json"], text=True))
    sha, to, done_msg = engine._close_stage_done(repo, st1, "S1/CRAFT/A1/CRAFT_APPROVED", "P")
    outbox.confirm("lead-architect", sha)

    expected_qline = f"Queue: next stage-2 from SPEC_FILE stage-2.md ({q2['bytes']} B) — opening now"
    assert expected_qline in done_msg, done_msg
    rep1 = subprocess.check_output(["git", "-C", repo, "show", "HEAD:plan/stage-1/report.md"], text=True)
    assert "Queued next: stage-2 stage-2.md" in rep1, rep1

    ad, rest = _make_lead_adapter(repo, monkeypatch, state, cfg, kroot=kroot)

    async def fake_super_on_turn(self_ad, messages, tools, *a, **kw):
        ad.model_turns.append(ad._active_turn_key or "")
        await tools.no_reply("test_stop_after_begin")

    with mock.patch.object(df_adapter.OpencodeAdapter, "on_turn", new=fake_super_on_turn):
        res = asyncio.run(ad._evaluate_lead_queue(UUID_A, posted_text=done_msg))

    assert res == "advanced"
    assert len(ad.reinject_calls) == 1
    synth_body = ad.reinject_calls[0]["content"]
    # Invariant A2-6.5: synthetic wake body is a verbatim subset of posted room text
    assert synth_body in done_msg
    assert open(os.path.join(repo, "plan", "stage-2", "dispatch.md"), "rb").read() == open(specs[1], "rb").read()
    turn = read_json(os.path.join(state, "turn", "lead-architect.json"), {})
    assert turn["key"] == "S2/PLAN/A1/DISPATCH"
    assert turn["dispatch_author"] == "@alice"
    assert len(turn["spec_queue"]) == 1 and turn["spec_queue"][0]["stage"] == 3


# ---------------------------------------------------------------------------
# T6-05 [U] R->G: Crash between confirm STAGE_DONE and advance -> startup_sweep advances ONCE; duplicate -> already opened
# ---------------------------------------------------------------------------
def test_t6_05_crash_recovery_startup_sweep_and_duplicate_trigger_idempotent(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    _set_roots(cfg, [kroot])
    q2 = specfile.stat_spec(specs[1], [kroot])
    _seed_closed_stage(repo, state, 1, "DONE", [{"stage": 2, **q2}], dispatch_author="@alice")

    ad, rest = _make_lead_adapter(repo, monkeypatch, state, cfg, kroot=kroot)
    ad._save_room_id(UUID_A)

    async def fake_super_on_turn(self_ad, messages, tools, *a, **kw):
        ad.model_turns.append(ad._active_turn_key or "")
        await tools.no_reply("test_stop")

    with mock.patch.object(df_adapter.OpencodeAdapter, "on_turn", new=fake_super_on_turn):
        asyncio.run(ad.startup_sweep())

    assert ad.model_turns == ["S2/PLAN/A1/DISPATCH"]
    # K-P4-1 / K-P4-10 (INV-Q1): same-turn re-call before DISPATCH commit MUST be idempotent WORK
    wake_line = f"Queue: next stage-2 from SPEC_FILE stage-2.md ({q2['bytes']} B) — opening now"
    inbox.write_inbox("lead-architect", "lead-architect", "queue-stage-2", wake_line)
    out_re1, rc_re1 = engine.cmd_begin()
    assert rc_re1 == 0 and "OUTCOME: WORK" in out_re1 and "STAGE: 2" in out_re1, out_re1
    out_re2, rc_re2 = engine.cmd_begin()
    assert rc_re2 == 0 and out_re2 == out_re1, out_re2
    # K-P4-10 (INV-Q2): real duplicate AFTER stage 2 DISPATCH is committed (stage 2 in HEAD) -> NO_REPLY
    _seed_closed_stage(repo, state, 2, "OPEN", [], dispatch_author="@alice")
    inbox.write_inbox("lead-architect", "lead-architect", "queue-stage-2", wake_line)
    out_dup, rc_dup = engine.cmd_begin()
    assert rc_dup == 0 and "OUTCOME: NO_REPLY" in out_dup and "already opened" in out_dup, out_dup


# ---------------------------------------------------------------------------
# T6-06 [U] R->G: Queued spec changed (mtime_ns or size) -> 0 stages opened + FINAL_REPORT('spec changed since queue')
# ---------------------------------------------------------------------------
def test_t6_06_spec_changed_stops_queue_and_emits_final_report(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    _set_roots(cfg, [kroot])
    q2 = specfile.stat_spec(specs[1], [kroot])
    _seed_closed_stage(repo, state, 1, "DONE", [{"stage": 2, **q2}], dispatch_author="@alice")

    # Tamper with spec 2 content/size + mtime_ns
    with open(specs[1], "ab") as f:
        f.write(b"\nEXTRA_LINE\n")
    os.utime(specs[1], ns=(q2["mtime_ns"] + 1_000_000, q2["mtime_ns"] + 1_000_000))

    ad, rest = _make_lead_adapter(repo, monkeypatch, state, cfg)
    res = asyncio.run(ad._evaluate_lead_queue(UUID_A))
    assert res == "spec_changed"
    assert not os.path.exists(os.path.join(repo, "plan", "stage-2"))
    fr_md = subprocess.check_output(["git", "-C", repo, "show", "HEAD:plan/final-report.md"], text=True)
    assert "spec changed since queue" in fr_md, fr_md
    assert any("FINAL_REPORT" in p["content"] and "spec changed since queue" in p["content"] for p in rest.posted), rest.posted


# ---------------------------------------------------------------------------
# T6-07 [U] R->G: BLOCKED(1) with queue -> release-check decides advance vs stop+FINAL_REPORT
# ---------------------------------------------------------------------------
def test_t6_07_blocked_mid_queue_release_check_decision(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo

    cases = [
        ("claimed_pass", 1, "PASS", 0.0, True),
        ("claimed_none", None, "FAIL", 0.0, False),
        ("unavailable", None, "UNAVAILABLE", 0.0, False),
        ("error", None, "ERROR", 0.0, False),
        ("timeout", None, "TIMEOUT", 3.0, False),
    ]
    for case_name, claimed, status, sleep_s, expect_advance in cases:
        repo, state, cfg = _setup_repo(tmp_path / case_name)
        kroot, specs = _make_specs(tmp_path / case_name, 2)
        _set_roots(cfg, [kroot])
        q2 = specfile.stat_spec(specs[1], [kroot])
        _seed_closed_stage(repo, state, 1, "BLOCKED", [{"stage": 2, **q2}], dispatch_author="@alice")

        # Stub bin/release-check inside tmp repo
        rc_path = os.path.join(repo, "bin", "release-check")
        rec_payload = {
            "schema": "df.release-check/1",
            "stage": 1,
            "status": status,
            "claimed_stage": claimed,
            "stages": {"1": "pass" if claimed else "fail"},
        }
        rc_code = 1 if status == "ERROR" else 0
        env_dump = os.path.join(state, "rc_env_keys.json")
        open(rc_path, "w", encoding="utf-8").write(
            "#!/usr/bin/env python3\n"
            "import json, os, sys, time\n"
            f"open({env_dump!r}, 'w').write(json.dumps(sorted(os.environ.keys())))\n"
            f"time.sleep({sleep_s})\n"
            "st = os.environ['DF_STATE']\n"
            "os.makedirs(os.path.join(st, 'receipts'), exist_ok=True)\n"
            f"rec = {json.dumps(rec_payload)}\n"
            "open(os.path.join(st, 'receipts', '1-release-check.json'), 'w').write(json.dumps(rec))\n"
            f"print('RELEASE_CHECK:', {status!r})\n"
            f"sys.exit({rc_code})\n"
        )
        os.chmod(rc_path, 0o755)

        # F1: seed dummy secrets in host adapter env and verify child release-check never receives them
        sec_k1 = "BAND_API_" + "KEY"
        sec_k2 = "OPENROUTER_API_" + "KEY"
        sec_k3 = "OPENCODE_SERVER_" + "PASSWORD"
        monkeypatch.setenv(sec_k1, "dummy-band-val")
        monkeypatch.setenv(sec_k2, "dummy-or-val")
        monkeypatch.setenv(sec_k3, "dummy-oc-pw")
        monkeypatch.setenv("DF_RELEASE_CHECK_TIMEOUT", "1" if sleep_s > 0 else "30")
        ad, rest = _make_lead_adapter(repo, monkeypatch, state, cfg, kroot=kroot)

        async def fake_super_on_turn(self_ad, messages, tools, *a, **kw):
            await tools.no_reply("stop_after_begin")

        # F2: verify event loop stays responsive while release-check runs in worker thread
        async def _run_with_heartbeat():
            ticks = 0
            stop_hb = asyncio.Event()

            async def _hb():
                nonlocal ticks
                while not stop_hb.is_set():
                    ticks += 1
                    await asyncio.sleep(0.05)

            hb_task = asyncio.create_task(_hb())
            try:
                out = await ad._evaluate_lead_queue(UUID_A)
            finally:
                stop_hb.set()
                await hb_task
            return out, ticks

        with mock.patch.object(df_adapter.OpencodeAdapter, "on_turn", new=fake_super_on_turn):
            res, hb_ticks = asyncio.run(_run_with_heartbeat())

        child_keys = set(json.loads(open(env_dump, encoding="utf-8").read()))
        assert sec_k1 not in child_keys and sec_k2 not in child_keys and sec_k3 not in child_keys, child_keys
        if sleep_s >= 1.0:
            assert hb_ticks >= 5, f"event loop blocked during release-check (ticks={hb_ticks})"

        assert any("[QUEUE] stage 1 blocked; running release-check" in p["content"] for p in rest.posted), (case_name, rest.posted)
        if expect_advance:
            assert res == "advanced_after_claim", case_name
            assert any("claimed_stage=1" in p["content"] and "1/1" in p["content"] for p in rest.posted), (case_name, rest.posted)
            assert os.path.isfile(os.path.join(repo, "plan", "stage-2", "dispatch.md")), case_name
        else:
            assert res == "stopped_unclaimed", case_name
            assert not os.path.exists(os.path.join(repo, "plan", "stage-2")), case_name
            fr_md = subprocess.check_output(["git", "-C", repo, "show", "HEAD:plan/final-report.md"], text=True)
            assert "Stage 1: status=BLOCKED" in fr_md, (case_name, fr_md)


# ---------------------------------------------------------------------------
# T6-08 [U] R->G: FINAL_REPORT once, complete per-stage rows, VALID_ACTIONS + hookcheck, replay idempotent, single-spec untouched
# ---------------------------------------------------------------------------
def test_t6_08_final_report_protocol_hookcheck_and_idempotency(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo

    assert "FINAL_REPORT" in protocol.VALID_ACTIONS
    assert "FINAL_REPORT" in protocol.TERMINAL_ACTIONS

    repo, state, cfg = _setup_repo(tmp_path / "queued")
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "lead-architect")
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))

    _seed_closed_stage(
        repo,
        state,
        1,
        "DONE",
        [],
        dispatch_author="@alice",
        queue_run=True,
        receipts=[
            {"verdict": "REJECT", "reason": "TEST_DEFECT", "work_order": "WO-01", "attempt": 1},
            {"verdict": "ACCEPT", "reason": "NONE", "work_order": "WO-01", "attempt": 2},
        ],
    )
    write_json(os.path.join(state, "receipts", "1-release-check.json"), {"claimed_stage": 1, "status": "PASS"})

    ad, rest = _make_lead_adapter(repo, monkeypatch, state, cfg)
    res1 = asyncio.run(ad._evaluate_lead_queue(UUID_A))
    assert res1 == "final_report"
    fr_md = subprocess.check_output(["git", "-C", repo, "show", "HEAD:plan/final-report.md"], text=True)
    for tok in ("Stage 1:", "status=DONE", "claimed_stage=1", "WOs=1/1", "interventions=0/5", "wall=45.5s", "REJECT=1", "TEST_DEFECT=1", "plan/stage-1/report.md"):
        assert tok in fr_md, f"missing {tok!r} in:\n{fr_md}"
    assert len(rest.posted) == 1 and "ACTION_REQUIRED: FINAL_REPORT" in rest.posted[0]["content"]

    # Replay MUST NOT duplicate commit or post
    head_after = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
    res2 = asyncio.run(ad._evaluate_lead_queue(UUID_A))
    assert res2 == "already_reported"
    assert subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip() == head_after
    assert len(rest.posted) == 1

    # Single-spec run (queue_run=False) MUST NOT emit FINAL_REPORT
    repo_s, state_s, cfg_s = _setup_repo(tmp_path / "single")
    _seed_closed_stage(repo_s, state_s, 1, "DONE", [], dispatch_author="@alice", queue_run=False)
    ad_s, rest_s = _make_lead_adapter(repo_s, monkeypatch, state_s, cfg_s)
    assert asyncio.run(ad_s._evaluate_lead_queue(UUID_A)) == "none"
    assert len(rest_s.posted) == 0


# ---------------------------------------------------------------------------
# T6-09 [U] R->G: Second human dispatch while queue active -> NO_REPLY 'queue active', 0 new stages
# ---------------------------------------------------------------------------
def test_t6_09_second_human_dispatch_refused_while_queue_active(tmp_path, monkeypatch):
    from test_topology_d import _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 3)
    _set_roots(cfg, [kroot])
    q2 = specfile.stat_spec(specs[1], [kroot])

    # Case 1: stage 1 DONE with remaining spec_queue
    _seed_closed_stage(repo, state, 1, "DONE", [{"stage": 2, **q2}], dispatch_author="@alice")
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "lead-architect")
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))

    inbox.write_inbox("lead-architect", "@alice", "m-second-human", f"SPEC_FILE: {specs[2]}\n")
    out_text, rc = engine.cmd_begin()
    assert rc == 0 and "OUTCOME: NO_REPLY" in out_text and "queue active" in out_text, out_text
    assert not os.path.exists(os.path.join(repo, "plan", "stage-2"))


# ---------------------------------------------------------------------------
# T6-10 [U] R->G: factory-ctl start refuses all 4 A2-6.8 room arming conditions (0 pids, 0 procs), passes after reset-state
# ---------------------------------------------------------------------------
def test_t6_10_start_refuses_all_four_room_arming_conditions(tmp_path):
    h = _make_stub_host_env(tmp_path, room_id=UUID_A)
    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    env.update({
        "DF_HOST_DIR": str(h["host_dir"]),
        "DF_STATE": str(h["state_dir"]),
        "DF_OPENCODE": str(h["oc_bin"]),
        "PATH": f"{h['fake_bin']}:{env.get('PATH', '')}",
    })

    def run_fctl(*args: str):
        return subprocess.run([h["fctl"], *args], env=env, capture_output=True, text=True)

    def assert_no_pids_or_procs():
        pids = list((h["host_dir"] / "run").glob("*.pid"))
        assert not pids, pids
        assert not h["oc_log"].exists(), h["oc_log"].read_text()

    # 1. room.json missing
    r1 = run_fctl("start", h["repo"])
    assert r1.returncode != 0 and "room.json" in (r1.stderr + r1.stdout)
    assert_no_pids_or_procs()

    # 2. room.json != DF_ROOM_ID
    write_json(str(h["state_dir"] / "room.json"), {"room_id": UUID_B, "armed_by": "test"})
    r2 = run_fctl("start", h["repo"])
    assert r2.returncode != 0 and UUID_B in (r2.stderr + r2.stdout)
    assert_no_pids_or_procs()

    # 3. foreign turn/*-room.json
    write_json(str(h["state_dir"] / "room.json"), {"room_id": UUID_A, "armed_by": "test"})
    write_json(str(h["state_dir"] / "turn" / "lead-architect-room.json"), {"room_id": UUID_B})
    r3 = run_fctl("start", h["repo"])
    assert r3.returncode != 0 and "foreign turn room" in (r3.stderr + r3.stdout)
    assert_no_pids_or_procs()

    # 4. unconfirmed SEND slot without matching turn/<seat>-room.json
    (h["state_dir"] / "turn" / "lead-architect-room.json").unlink()
    write_json(
        str(h["state_dir"] / "outbox" / "lead-architect.json"),
        {"key": "S1/WO-01/A1/BUILD", "mode": "SEND", "to": "@core-builder", "message": "hi", "commit": "abc1234", "confirmed": False},
    )
    r4 = run_fctl("start", h["repo"])
    assert r4.returncode != 0 and "unconfirmed SEND slot" in (r4.stderr + r4.stdout)
    assert_no_pids_or_procs()

    # After reset-state -> room.json armed cleanly, start passes arming gate (even if fake band-adapter exits, opencode WAS launched!)
    rr = run_fctl("reset-state")
    assert rr.returncode == 0, rr.stdout + rr.stderr
    rj = read_json(str(h["state_dir"] / "room.json"), {})
    assert rj.get("room_id") == UUID_A and rj.get("armed_by") == "reset-state"

    # Stub bin/band-adapter to sleep so start completes cleanly and writes run/last-room
    ba = os.path.join(h["repo"], "bin", "band-adapter")
    orig_ba = open(ba, "rb").read()
    try:
        # Allocate free ports to avoid colliding with anything
        env["DF_PORT_LEAD_ARCHITECT"] = "14096"
        env["DF_PORT_CORE_BUILDER"] = "14097"
        env["DF_PORT_GATE_VERIFIER"] = "14098"
        env["DF_PORT_CRAFT_REVIEWER"] = "14099"
        # Temporarily replace bin/band-adapter in repo & update manifest copy in tmp host_dir
        open(ba, "w", encoding="utf-8").write("#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n")
        os.chmod(ba, 0o755)
        mf = h["host_dir"] / "manifest.sha256"
        lines = mf.read_text().splitlines()
        new_sha = subprocess.check_output(["sha256sum", "bin/band-adapter"], cwd=h["repo"], text=True).strip()
        mf.write_text("\n".join(new_sha if ln.endswith("  bin/band-adapter") else ln for ln in lines) + "\n")

        rs = run_fctl("start", h["repo"])
        assert rs.returncode == 0, rs.stdout + rs.stderr
        assert h["oc_log"].exists() and len(h["oc_log"].read_text().splitlines()) == 4
        assert (h["host_dir"] / "run" / "last-room").read_text().strip() == UUID_A
    finally:
        run_fctl("stop")
        open(ba, "wb").write(orig_ba)


# ---------------------------------------------------------------------------
# T6-11 [U] R->G: doctor FAIL on foreign turn/outbox, WARN on active-room unconfirmed SEND slot
# ---------------------------------------------------------------------------
def test_t6_11_doctor_foreign_fail_and_active_room_warn(tmp_path):
    h = _make_stub_host_env(tmp_path, room_id=UUID_A)
    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    env.update({
        "DF_HOST_DIR": str(h["host_dir"]),
        "DF_STATE": str(h["state_dir"]),
        "DF_OPENCODE": str(h["oc_bin"]),
        "PATH": f"{h['fake_bin']}:{env.get('PATH', '')}",
    })

    def run_doc():
        return subprocess.run([h["fctl"], "doctor", h["repo"]], env=env, capture_output=True, text=True)

    # Active room unconfirmed SEND WITH matching turn/<seat>-room.json -> WARN (not FAIL), doctor exits 0
    write_json(str(h["state_dir"] / "turn" / "lead-architect-room.json"), {"room_id": UUID_A})
    write_json(
        str(h["state_dir"] / "outbox" / "lead-architect.json"),
        {"key": "S1/WO-01/A1/BUILD", "mode": "SEND", "to": "@core-builder", "message": "hi", "commit": "abc1234", "confirmed": False},
    )
    r_warn = run_doc()
    assert r_warn.returncode == 0, r_warn.stdout + r_warn.stderr
    assert "[WARN] unconfirmed SEND slot for lead-architect in active room" in r_warn.stdout

    # Unconfirmed SEND WITHOUT turn room file (unknown room) -> FAIL
    (h["state_dir"] / "turn" / "lead-architect-room.json").unlink()
    r_unk = run_doc()
    assert r_unk.returncode == 1 and "[FAIL] unconfirmed SEND slot for lead-architect" in r_unk.stdout

    # Foreign turn/*-room.json -> FAIL
    (h["state_dir"] / "outbox" / "lead-architect.json").unlink()
    write_json(str(h["state_dir"] / "turn" / "core-builder-room.json"), {"room_id": UUID_B})
    r_for = run_doc()
    assert r_for.returncode == 1 and "[FAIL] foreign turn room core-builder-room.json" in r_for.stdout


# ---------------------------------------------------------------------------
# T6-12 [U] R->G: switch-room resets state on different UUID, idempotent on same UUID
# ---------------------------------------------------------------------------
def test_t6_12_switch_room_resets_on_change_and_idempotent_on_same(tmp_path):
    h = _make_stub_host_env(tmp_path, room_id=UUID_A)
    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    env.update({
        "DF_HOST_DIR": str(h["host_dir"]),
        "DF_STATE": str(h["state_dir"]),
        "DF_OPENCODE": str(h["oc_bin"]),
        "PATH": f"{h['fake_bin']}:{env.get('PATH', '')}",
    })

    marker_turn = h["state_dir"] / "turn" / "marker.json"
    marker_pause = h["state_dir"] / "pause" / "lead-architect.json"
    write_json(str(marker_turn), {"keep": True})
    write_json(str(marker_pause), {"paused": True})
    write_json(str(h["state_dir"] / "room.json"), {"room_id": UUID_A, "armed_by": "reset-state"})

    # Same UUID -> idempotent, NO reset
    r_same = subprocess.run([h["fctl"], "switch-room", UUID_A], env=env, capture_output=True, text=True)
    assert r_same.returncode == 0, r_same.stdout + r_same.stderr
    assert marker_turn.exists() and marker_pause.exists()

    # Different UUID -> state + pause cleared, new room.json written
    r_diff = subprocess.run([h["fctl"], "switch-room", UUID_B], env=env, capture_output=True, text=True)
    assert r_diff.returncode == 0, r_diff.stdout + r_diff.stderr
    assert not marker_turn.exists() and not marker_pause.exists()
    rj = read_json(str(h["state_dir"] / "room.json"), {})
    assert rj.get("room_id") == UUID_B and rj.get("armed_by") == "switch-room"


# ---------------------------------------------------------------------------
# T6-13 [U] R->G: fresh-run 9-step order, stop-on-first-FAIL, archive logs, --skip-budget, FRESH_RUN_READY
# ---------------------------------------------------------------------------
def test_t6_13_fresh_run_nine_steps_and_stop_on_first_fail(tmp_path):
    h = _make_stub_host_env(tmp_path, room_id=UUID_A, budget_mode="nokey")
    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    env.update({
        "DF_HOST_DIR": str(h["host_dir"]),
        "DF_STATE": str(h["state_dir"]),
        "DF_OPENCODE": str(h["oc_bin"]),
        "DF_KICKOFF_ROOTS": str(tmp_path / "empty_kickoff"),
        "PATH": f"{h['fake_bin']}:{env.get('PATH', '')}",
    })

    def run_fr(*args: str, extra_env: dict | None = None):
        e = dict(env, **(extra_env or {}))
        return subprocess.run([h["fctl"], "fresh-run", *args], env=e, capture_output=True, text=True)

    # Seed an old log to verify archival (not deletion)
    old_log = h["state_dir"] / "logs" / "factory-ctl" / "old.log"
    old_log.parent.mkdir(parents=True, exist_ok=True)
    old_log.write_text("precious old log\n", encoding="utf-8")

    # (a) Dirty repo fails at step 4 (stops before step 5)
    dirty_f = os.path.join(h["repo"], "dirty.tmp")
    open(dirty_f, "w").write("x")
    r_dirty = run_fr(h["repo"], "--room", UUID_B, "--skip-budget")
    assert r_dirty.returncode != 0 and "step 4/repo" in (r_dirty.stderr + r_dirty.stdout)
    assert "[fresh-run 5/9]" not in r_dirty.stdout
    os.unlink(dirty_f)

    # Verify old log was archived (not deleted!)
    archived = list((h["state_dir"] / "logs" / "archive").rglob("old.log"))
    assert archived and archived[0].read_text() == "precious old log\n"

    # (b) Room == run/last-room fails at step 5 (stops before step 6)
    (h["host_dir"] / "run" / "last-room").write_text(UUID_B + "\n", encoding="utf-8")
    r_reuse = run_fr(h["repo"], "--room", UUID_B, "--skip-budget")
    assert r_reuse.returncode != 0 and "step 5/switch-room" in (r_reuse.stderr + r_reuse.stdout)
    assert "[fresh-run 6/9]" not in r_reuse.stdout

    # (b2) doctor failure (e.g. missing base-images.txt) fails at step 7 (stops before step 8)
    bi = h["host_dir"] / "base-images.txt"
    bi_orig = bi.read_text(encoding="utf-8")
    bi.unlink()
    r_docfail = run_fr(h["repo"], "--room", UUID_C, "--skip-budget")
    bi.write_text(bi_orig, encoding="utf-8")
    assert r_docfail.returncode != 0 and "step 7/doctor" in (r_docfail.stderr + r_docfail.stdout)
    assert "[fresh-run 8/9]" not in r_docfail.stdout

    # (c) budget-check WARN (no key) without --skip-budget fails at step 8 (stops before step 9)
    r_bwarn = run_fr(h["repo"], "--room", UUID_C)
    assert r_bwarn.returncode != 0 and "step 8/budget-check" in (r_bwarn.stderr + r_bwarn.stdout)
    assert "[fresh-run 9/9]" not in r_bwarn.stdout

    # (d) release-check --selftest error fails at step 9
    r_relerr = run_fr(h["repo"], "--room", UUID_C, "--skip-budget", extra_env={"DF_HARNESS_PKG": str(tmp_path / "missing-pkg")})
    assert r_relerr.returncode != 0 and "step 9/release-check" in (r_relerr.stderr + r_relerr.stdout)
    assert "FRESH_RUN_READY" not in r_relerr.stdout

    # (e) Clean full run with --skip-budget -> FRESH_RUN_READY + fresh-run.json, 0 daemons started
    r_ok = run_fr(h["repo"], "--room", UUID_C, "--skip-budget")
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "FRESH_RUN_READY" in r_ok.stdout and "--skip-budget" in r_ok.stdout
    fr_doc = read_json(str(h["state_dir"] / "fresh-run.json"), {})
    assert fr_doc.get("ready") is True and fr_doc.get("skip_budget") is True and fr_doc.get("room_id") == UUID_C
    assert not list((h["host_dir"] / "run").glob("*.pid"))
    # Verify exact step order 1..9 in stdout
    positions = [r_ok.stdout.index(f"[fresh-run {i}/9]") for i in range(1, 10)]
    assert positions == sorted(positions)

    # (f) Existing stage-1/ directory in HEAD fails at step 4
    os.makedirs(os.path.join(h["repo"], "stage-1"), exist_ok=True)
    open(os.path.join(h["repo"], "stage-1", "a.txt"), "w").write("x")
    subprocess.run(["git", "-C", h["repo"], "add", "stage-1/a.txt"], check=True)
    subprocess.run(
        ["git", "-C", h["repo"], "commit", "-q", "-m", "OPERATOR: add stage-1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    r_stg = run_fr(h["repo"], "--room", UUID_C, "--skip-budget")
    assert r_stg.returncode != 0 and "stage directories" in (r_stg.stderr + r_stg.stdout)


# ---------------------------------------------------------------------------
# T6-14 [U] R->G: bin/release-check --selftest (UNAVAILABLE exit 0, PASS exit 0, ERROR exit != 0)
# ---------------------------------------------------------------------------
def test_t6_14_release_check_selftest(tmp_path):
    script = os.path.join(ROOT, "bin", "release-check")
    base_env = dict(os.environ)
    for k in ("DF_SEAT", "DF_HARNESS_PKG", "DF_HARNESS_TRACK", "DF_KICKOFF_ROOTS"):
        base_env.pop(k, None)
    base_env["DF_STATE"] = str(tmp_path / "state")
    base_env["DF_REPO"] = ROOT

    # 1. No harness package -> UNAVAILABLE exit 0
    empty_root = tmp_path / "empty_kickoff"
    empty_root.mkdir()
    r_unav = subprocess.run(
        [script, "--selftest"],
        env=dict(base_env, DF_KICKOFF_ROOTS=str(empty_root)),
        capture_output=True,
        text=True,
    )
    assert r_unav.returncode == 0 and "UNAVAILABLE" in r_unav.stdout, r_unav.stdout + r_unav.stderr

    # 2. Runnable fake harness package -> PASS exit 0 AND secrets scrubbed from harness child env (F1)
    pkg = tmp_path / "fake_harness_pkg"
    (pkg / "harness").mkdir(parents=True)
    (pkg / "harness" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "harness" / "cli.py").write_text("# mock\n", encoding="utf-8")
    env_out = tmp_path / "harness_child_env.json"
    (pkg / "harness" / "__main__.py").write_text(
        f"import json, os, sys; open({str(env_out)!r}, 'w').write(json.dumps(sorted(os.environ.keys()))); print('usage: harness'); sys.exit(0)\n",
        encoding="utf-8",
    )
    sec_env = dict(base_env, DF_HARNESS_PKG=str(pkg))
    sec_env["BAND_API_" + "KEY"] = "dummy-band-val"
    sec_env["OPENROUTER_API_" + "KEY"] = "dummy-or-val"
    sec_env["OPENCODE_SERVER_" + "PASSWORD"] = "dummy-oc-pw"
    r_pass = subprocess.run(
        [script, "--selftest"],
        env=sec_env,
        capture_output=True,
        text=True,
    )
    assert r_pass.returncode == 0 and "PASS" in r_pass.stdout, r_pass.stdout + r_pass.stderr
    h_keys = set(json.loads(env_out.read_text(encoding="utf-8")))
    for sk in ("BAND_API_" + "KEY", "OPENROUTER_API_" + "KEY", "OPENCODE_SERVER_" + "PASSWORD"):
        assert sk not in h_keys, f"F1 leak: {sk} reached harness child env"

    # 3. Broken harness package -> ERROR exit != 0
    bad_pkg = tmp_path / "bad_pkg"
    (bad_pkg / "harness").mkdir(parents=True)
    (bad_pkg / "harness" / "__init__.py").write_text("", encoding="utf-8")
    (bad_pkg / "harness" / "cli.py").write_text("# mock\n", encoding="utf-8")
    (bad_pkg / "harness" / "__main__.py").write_text("import sys; sys.exit(2)\n", encoding="utf-8")
    r_err = subprocess.run(
        [script, "--selftest"],
        env=dict(base_env, DF_HARNESS_PKG=str(bad_pkg)),
        capture_output=True,
        text=True,
    )
    assert r_err.returncode != 0 and "ERROR" in r_err.stdout, r_err.stdout + r_err.stderr


# ---------------------------------------------------------------------------
# T6-15 [U] R->G: host/install.sh prints next: factory-ctl fresh-run ...; then factory-ctl start ...
# ---------------------------------------------------------------------------
def test_t6_15_install_sh_prints_fresh_run_next_step(tmp_path):
    from test_v134_host import _clean_repo

    repo_ret = _clean_repo(tmp_path)
    repo = str(repo_ret[0] if isinstance(repo_ret, tuple) else repo_ret)
    target = tmp_path / "opt"
    target.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    r = subprocess.run(
        ["bash", os.path.join(repo, "host", "install.sh"), "--target", str(target)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"next: factory-ctl fresh-run {repo} --room <uuid>; then factory-ctl start {repo}" in r.stdout, r.stdout
