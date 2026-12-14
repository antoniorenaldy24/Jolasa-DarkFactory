"""V1.3.6 Batch 2 — T5 acceptance tests (17 non-Docker R->G tests; T5-13b in test_v136_b2_docker.py).

Strict compliance with /home/wsl/df-audit-bridge/19-b2-acceptance-spec.md (A2-5.1 .. A2-5.10).
All new-module imports stay inside test functions so collection succeeds cleanly on 405eefe (G-05).
"""
from __future__ import annotations

import asyncio
import datetime
import http.server
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_LIB = os.path.join(ROOT, "bin", "lib")
if BIN_LIB not in sys.path:
    sys.path.insert(0, BIN_LIB)

FIXTURES_B2 = os.path.join(ROOT, "tests", "fixtures", "b2")
HOST_DIR = os.path.join(ROOT, "host")
OPENCODE = os.environ.get("DF_OPENCODE", "/home/wsl/.opencode/bin/opencode")
SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")


def _load_mod(name: str, path: str):
    import importlib.machinery

    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _git(repo: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )


def _make_git_repo(tmp_path, *, reinject_cap: int = 2, pause_max_s: int = 14400, min_budget_usd: int = 30):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "preflight", "pause", "logs/events"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, "mandates"), os.path.join(repo, "mandates"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(
            {
                "turn_budget_s": 1200,
                "craft_review_enabled": True,
                "reinject_cap": {s: reinject_cap for s in SEATS},
                "defer_cap": 3,
                "allow_build_net": True,
                "allow_skip_preflight": False,
                "preflight_budget_s": 55,
                "min_budget_usd": min_budget_usd,
                "pause_max_s": pause_max_s,
            },
            f,
        )
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "operator")
    _git(repo, "config", "user.email", "operator@factory.local")
    with open(os.path.join(repo, "README.md"), "w", encoding="utf-8") as f:
        f.write("seed\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "OPERATOR: seed")
    return repo, state, cfg


def _msg(mid: str, sender_type: str, sender_name: str, content: str, room_id: str = "room-t5"):
    import band

    return band.PlatformMessage(
        id=mid,
        room_id=room_id,
        content=content,
        sender_id=f"uid-{sender_name}",
        sender_type=sender_type,
        sender_name=sender_name,
        message_type="text",
        metadata={},
        created_at=datetime.datetime.now(datetime.timezone.utc),
    )


class _FakeTools:
    def __init__(self):
        self.sent: list[dict] = []
        self.no_replies: list[str] = []
        self.failures: list[str] = []
        self.participants = []
        self.agent_id = "agent-t5"

    async def send_message(self, content: str, mentions=None, *, attachment_ids=None):
        self.sent.append({"content": content, "mentions": mentions})
        return {"ok": True}

    async def no_reply(self, reason=None):
        self.no_replies.append(str(reason or ""))
        return {"status": "no_reply"}

    async def send_failure(self, failure, *args, **kwargs):
        self.failures.append(str(failure))
        return {"posted_failure": True}


def _make_scripted_adapter(repo: str, *, seat: str = "lead-architect", script_fn, **kwargs):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfturn.adapter import DarkFactoryAdapter

    class _ScriptedAdapter(DarkFactoryAdapter):
        pass

    ad = _ScriptedAdapter(
        seat=seat,
        repo=repo,
        opencode_url="http://127.0.0.1:4999",
        provider_id="openrouter",
        model_id="test/model",
        skip_preflight=True,
        **kwargs,
    )
    ad._script_fn = script_fn
    return ad, OpencodeAdapter


def _read_jsonl(state: str, seat: str) -> list[dict]:
    p = os.path.join(state, "logs", "events", f"{seat}.jsonl")
    if not os.path.isfile(p):
        return []
    return [json.loads(line) for line in open(p, encoding="utf-8") if line.strip()]


# ---------------------------------------------------------------------------
# T5-01 [U] R->G: classify() 26/26 parity with provider_errors.json
# ---------------------------------------------------------------------------
def test_t5_01_classify_parity_26_cases():
    from dfturn import errors

    cases = json.load(open(os.path.join(FIXTURES_B2, "provider_errors.json"), encoding="utf-8"))["cases"]
    assert len(cases) == 26
    for c in cases:
        got = errors.classify(c["input"])
        want = (c["expect_class"], c["expect_subtype"])
        assert got == want, f"{c['id']}: got {got}, want {want}"


# ---------------------------------------------------------------------------
# T5-02 [U] R->G: structured error capture (message.updated & session.error) + turn reset
# ---------------------------------------------------------------------------
def test_t5_02_structured_error_capture_and_turn_reset(tmp_path, monkeypatch):
    from band.integrations.opencode.events import (
        OpencodeErrorInfo,
        OpencodeMessageInfo,
        SessionErrorEvent,
        SessionErrorProps,
    )
    from dfturn.adapter import DarkFactoryAdapter

    repo, state, cfg = _make_git_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    ad = DarkFactoryAdapter(
        seat="lead-architect",
        repo=repo,
        opencode_url="http://127.0.0.1:4999",
        provider_id="openrouter",
        model_id="test/model",
        skip_preflight=True,
    )
    assert hasattr(ad, "_room_errors"), "adapter must track structured per-room errors"

    async def _run():
        from band.adapters.opencode.adapter import RoomState
        rs = RoomState(room_id="room-1")
        rs.session_id = "ses-1"
        ad._room_by_session["ses-1"] = "room-1"
        ad._rooms["room-1"] = rs

        # 1. message.updated with 402 info.error carrying metadata.limit_source
        err_402 = OpencodeErrorInfo(
            name="APIError",
            data={
                "statusCode": 402,
                "message": "Key limit exceeded",
                "metadata": {"limit_source": "in_flight_budget_exhausted"},
            },
        )
        info = OpencodeMessageInfo(
            id="msg-1",
            session_id="ses-1",
            role="assistant",
            error=err_402,
        )
        await ad._handle_message_update(rs, info)
        rec = ad._room_errors.get("room-1")
        assert rec is not None
        assert rec["name"] == "APIError"
        assert rec["data"]["statusCode"] == 402
        assert rec["data"]["metadata"]["limit_source"] == "in_flight_budget_exhausted"

        # 2. session.error with EAI_AGAIN overrides room error cleanly
        ev = SessionErrorEvent(
            type="session.error",
            properties=SessionErrorProps(
                session_id="ses-1",
                error=OpencodeErrorInfo(name="UnknownError", data={"message": "getaddrinfo EAI_AGAIN openrouter.ai"}),
            )
        )
        await ad._handle_event(ev)
        rec2 = ad._room_errors.get("room-1")
        assert rec2 is not None
        assert rec2["name"] == "UnknownError"
        assert "EAI_AGAIN" in rec2["data"]["message"]

        # 3. Starting a new work turn resets _room_errors for that room before super().on_turn
        seen_at_start = {}

        async def _fake_super(self, *args, **kwargs):
            seen_at_start["err"] = self._room_errors.get("room-1")

        from band.adapters.opencode.adapter import OpencodeAdapter
        monkeypatch.setattr(OpencodeAdapter, "on_turn", _fake_super)
        tools = _FakeTools()
        await ad.on_turn(
            [_msg("m-reset", "User", "renaldy", "Build health API", room_id="room-1")],
            tools,
            None,
            None,
            None,
            is_session_bootstrap=False,
            room_id="room-1",
        )
        for t in list(ad._bg_tasks):
            t.cancel()
        assert seen_at_start["err"] is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# T5-03 [U] R->G: EAI_AGAIN x6 then success -> 0 reinjects, 6 retries, backoff +-20%, JSONL
# ---------------------------------------------------------------------------
def test_t5_03_transient_eai_again_6x_then_success(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfref import outbox

    repo, state, cfg = _make_git_repo(tmp_path, reinject_cap=2)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    sleeps: list[float] = []
    now_clock = [1000.0]
    calls = {"n": 0}

    async def fake_sleep(dt: float):
        sleeps.append(float(dt))
        now_clock[0] += float(dt)

    # rand_fn returns 0.5 -> jitter factor = 1.0 (exact center of +-20%)
    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=fake_sleep,
        now_fn=lambda: now_clock[0],
        rand_fn=lambda: 0.5,
    )

    eai_err = {"name": "UnknownError", "data": {"message": "getaddrinfo EAI_AGAIN openrouter.ai"}}

    async def fake_super_on_turn(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        calls["n"] += 1
        if calls["n"] <= 6:
            self._room_errors[room_id] = eai_err
            return
        # Attempt 7 succeeds: settle slot via SEND + band_send_message
        key = self._active_turn_key
        outbox.set_slot("lead-architect", key, "SEND", to="@core-builder", message="STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n", commit="abcdef1")
        await recorder.send_message(
            "STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n",
            mentions=["@core-builder"],
        )

    monkeypatch.setattr(OpencodeAdapter, "on_turn", fake_super_on_turn)

    async def _run():
        tools = _FakeTools()
        await ad.on_turn(
            [_msg("m-eai", "User", "renaldy", "Build health API")],
            tools,
            None,
            None,
            None,
            is_session_bootstrap=False,
            room_id="room-t5",
        )
        while ad._bg_tasks:
            pending = [t for t in list(ad._bg_tasks) if not t.done()]
            if pending:
                await asyncio.gather(*pending)
            await asyncio.sleep(0)
        return tools

    tools = asyncio.run(_run())
    assert calls["n"] == 7
    assert len(sleeps) == 6
    expected_base = [5.0, 10.0, 20.0, 40.0, 80.0, 120.0]
    for got, base in zip(sleeps, expected_base):
        assert base * 0.8 <= got <= base * 1.2, f"delay {got} outside {base}+-20%"

    turn_key = (json.load(open(os.path.join(state, "turn", "lead-architect.json")))).get("key", "")
    assert outbox.count("lead-architect", "reinjects", turn_key) == 0

    evs = _read_jsonl(state, "lead-architect")
    retry_evs = [e for e in evs if e["event"] == "retry_scheduled"]
    end_evs = [e for e in evs if e["event"] == "turn_end"]
    em_evs = [e for e in evs if e["event"] == "emergency"]
    assert len(retry_evs) == 6
    assert len(end_evs) == 1
    assert len(em_evs) == 0
    assert any("BUILD" in m["content"] for m in tools.sent)


# ---------------------------------------------------------------------------
# T5-04 [U] R->G: cumulative transient backoff > 900s -> pause transient_exhausted (not EMERGENCY)
# ---------------------------------------------------------------------------
def test_t5_04_transient_total_backoff_gt_900s_pauses(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfref import outbox

    repo, state, cfg = _make_git_repo(tmp_path, reinject_cap=2)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    sleeps: list[float] = []
    now_clock = [2000.0]

    async def fake_sleep(dt: float):
        sleeps.append(float(dt))
        now_clock[0] += float(dt)

    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=fake_sleep,
        now_fn=lambda: now_clock[0],
        rand_fn=lambda: 0.5,
    )
    eai_err = {"name": "UnknownError", "data": {"message": "getaddrinfo EAI_AGAIN openrouter.ai"}}

    async def always_eai(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        self._room_errors[room_id] = eai_err

    monkeypatch.setattr(OpencodeAdapter, "on_turn", always_eai)

    async def _run():
        tools = _FakeTools()
        await ad.on_turn(
            [_msg("m-cap", "User", "renaldy", "Build health API")],
            tools,
            None,
            None,
            None,
            is_session_bootstrap=False,
            room_id="room-t5",
        )
        while ad._bg_tasks:
            pending = [t for t in list(ad._bg_tasks) if not t.done()]
            if pending:
                await asyncio.gather(*pending)
            await asyncio.sleep(0)
        return tools

    tools = asyncio.run(_run())
    pause_p = os.path.join(state, "pause", "lead-architect.json")
    assert os.path.isfile(pause_p), "must enter pause after >900s cumulative backoff"
    pdoc = json.load(open(pause_p, encoding="utf-8"))
    assert pdoc["class"] == "INFRA_FATAL"
    assert pdoc["subtype"] == "transient_exhausted"
    assert sum(sleeps) <= 900.0
    assert outbox.count("lead-architect", "reinjects", pdoc["turn_key"]) == 0
    evs = _read_jsonl(state, "lead-architect")
    assert not any(e["event"] == "emergency" for e in evs)
    assert any("[INFRA] lead-architect paused: provider transient_exhausted" in m["content"] for m in tools.sent)


# ---------------------------------------------------------------------------
# T5-05 [U] R->G: Retry-After respected (>=30) and clamped to 300s
# ---------------------------------------------------------------------------
def test_t5_05_retry_after_header_and_cap_300s(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfturn import errors

    assert errors.extract_retry_after({"data": {"responseHeaders": {"retry-after": "30"}}}) == 30.0
    assert errors.extract_retry_after({"data": {"responseHeaders": {"Retry-After": "900"}}}) == 300.0

    repo, state, cfg = _make_git_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    for header_val, want_delay in (("30", 30.0), ("900", 300.0)):
        sleeps: list[float] = []

        async def fake_sleep(dt: float):
            sleeps.append(float(dt))

        ad, _ = _make_scripted_adapter(
            repo,
            script_fn=None,
            sleep_fn=fake_sleep,
            now_fn=lambda: 3000.0,
            rand_fn=lambda: 0.5,
        )
        err = {
            "name": "APIError",
            "data": {
                "statusCode": 429,
                "message": "Rate limited",
                "responseHeaders": {"retry-after": header_val},
            },
        }

        async def _emit_429(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
            self._room_errors[room_id] = err

        monkeypatch.setattr(OpencodeAdapter, "on_turn", _emit_429)

        async def _one():
            tools = _FakeTools()
            await ad.on_turn(
                [_msg(f"m-ra-{header_val}", "User", "renaldy", "Build health API")],
                tools,
                None,
                None,
                None,
                is_session_bootstrap=False,
                room_id="room-t5",
            )
            # Let the scheduled task reach sleep, then cancel before infinite loop
            for t in list(ad._bg_tasks):
                t.cancel()

        asyncio.run(_one())
        evs = _read_jsonl(state, "lead-architect")
        sched = [e for e in evs if e["event"] == "retry_scheduled"]
        assert sched and sched[-1]["delay_s"] == want_delay, f"header={header_val} got {sched[-1]}"


# ---------------------------------------------------------------------------
# T5-06 [U] R->G: 402 (E01) -> pause file, 0 commits/emergency/reinjects, 1 notice only
# ---------------------------------------------------------------------------
def test_t5_06_402_credits_pause_single_notice_zero_emergency(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfref import outbox

    repo, state, cfg = _make_git_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    cases = json.load(open(os.path.join(FIXTURES_B2, "provider_errors.json"), encoding="utf-8"))["cases"]
    e01 = next(c["input"] for c in cases if c["id"] == "E01")
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    now_clock = [5000.0]

    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=lambda _d: asyncio.sleep(0),
        now_fn=lambda: now_clock[0],
    )

    async def _emit_402(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        self._room_errors[room_id] = e01

    monkeypatch.setattr(OpencodeAdapter, "on_turn", _emit_402)

    async def _run():
        tools = _FakeTools()
        await ad.on_turn(
            [_msg("m-402", "User", "renaldy", "Build health API")],
            tools,
            None,
            None,
            None,
            is_session_bootstrap=False,
            room_id="room-t5",
        )
        # Second 402 inside same pause episode via +60s probe -> 0 new notices
        now_clock[0] += 60.0
        await ad._pause_probe_step(tools_override=tools)
        return tools

    tools = asyncio.run(_run())
    head_after = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert head_after == head_before, "402 must create 0 commits"

    pause_p = os.path.join(state, "pause", "lead-architect.json")
    assert os.path.isfile(pause_p)
    pdoc = json.load(open(pause_p, encoding="utf-8"))
    for k in ("class", "subtype", "since", "turn_key", "attempts", "next_probe_at"):
        assert k in pdoc, f"missing key {k} in pause file"
    assert pdoc["class"] == "INFRA_FATAL"
    assert pdoc["subtype"] == "credits"
    assert pdoc["attempts"] == 2
    assert outbox.count("lead-architect", "reinjects", pdoc["turn_key"]) == 0

    # Exactly 1 notice across BOTH 402 events; 0 mentions; 0 provider text/URLs
    assert len(tools.sent) == 1, f"expected 1 notice, got {tools.sent}"
    notice = tools.sent[0]
    assert notice["content"] == "[INFRA] lead-architect paused: provider credits (auto-retry every 60 s)"
    assert notice["mentions"] == []
    assert "http://" not in notice["content"] and "https://" not in notice["content"]
    assert "STAGE_BLOCKED" not in notice["content"]
    evs = _read_jsonl(state, "lead-architect")
    assert not any(e["event"] == "emergency" for e in evs)


# ---------------------------------------------------------------------------
# T5-07 [U] R->G: Auto-resume at +60s probe (402 -> stays paused; budget low -> skip; ok -> resume)
# ---------------------------------------------------------------------------
def test_t5_07_pause_auto_resume_60s_probe(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfref import outbox

    repo, state, cfg = _make_git_repo(tmp_path, min_budget_usd=30)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    cases = json.load(open(os.path.join(FIXTURES_B2, "provider_errors.json"), encoding="utf-8"))["cases"]
    e01 = next(c["input"] for c in cases if c["id"] == "E01")
    now_clock = [10000.0]
    budget_val = [None]
    llm_calls = {"n": 0}
    mode = {"fail": True}

    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=lambda _d: asyncio.sleep(0),
        now_fn=lambda: now_clock[0],
        budget_reader=lambda: budget_val[0],
    )

    async def _llm(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        llm_calls["n"] += 1
        if mode["fail"]:
            self._room_errors[room_id] = e01
            return
        key = self._active_turn_key
        outbox.set_slot("lead-architect", key, "SEND", to="@core-builder", message="STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n", commit="1234567")
        await recorder.send_message(
            "STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n",
            mentions=["@core-builder"],
        )

    monkeypatch.setattr(OpencodeAdapter, "on_turn", _llm)

    async def _run():
        tools = _FakeTools()
        # Initial 402 -> pause
        await ad.on_turn(
            [_msg("m-res", "User", "renaldy", "Build health API")],
            tools, None, None, None, is_session_bootstrap=False, room_id="room-t5"
        )
        assert len(tools.sent) == 1
        # +30s -> waiting (0 LLM calls)
        now_clock[0] += 30.0
        assert await ad._pause_probe_step(tools_override=tools) == "waiting"
        assert llm_calls["n"] == 1

        # +30s (t=+60s) -> still 402 -> attempts=2, 0 new notices
        now_clock[0] += 30.0
        assert await ad._pause_probe_step(tools_override=tools) == "probed"
        assert llm_calls["n"] == 2
        assert len(tools.sent) == 1
        pdoc = json.load(open(os.path.join(state, "pause", "lead-architect.json")))
        assert pdoc["attempts"] == 2

        # +60s with known budget < min_budget_usd -> skip LLM retry (0 cost!)
        now_clock[0] += 60.0
        budget_val[0] = 5.0
        assert await ad._pause_probe_step(tools_override=tools) == "budget_low"
        assert llm_calls["n"] == 2

        # +60s with budget OK and provider recovered -> auto-resume!
        now_clock[0] += 60.0
        budget_val[0] = 50.0
        mode["fail"] = False
        assert await ad._pause_probe_step(tools_override=tools) == "probed"
        return tools

    tools = asyncio.run(_run())
    assert not os.path.exists(os.path.join(state, "pause", "lead-architect.json"))
    evs = _read_jsonl(state, "lead-architect")
    assert any(e["event"] == "resume" for e in evs)
    resume_notices = [m["content"] for m in tools.sent if "[INFRA] lead-architect resumed after" in m["content"]]
    assert len(resume_notices) == 1
    assert "3 min" in resume_notices[0]


# ---------------------------------------------------------------------------
# T5-07b [U] R->G: While paused, incoming msg runs preturn (updates inbox), 0 LLM, resume uses latest inbox
# ---------------------------------------------------------------------------
def test_t5_07b_paused_incoming_message_updates_inbox_no_llm(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfref import outbox

    repo, state, cfg = _make_git_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    cases = json.load(open(os.path.join(FIXTURES_B2, "provider_errors.json"), encoding="utf-8"))["cases"]
    e01 = next(c["input"] for c in cases if c["id"] == "E01")
    now_clock = [20000.0]
    seen_contents: list[str] = []
    mode = {"fail": True}

    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=lambda _d: asyncio.sleep(0),
        now_fn=lambda: now_clock[0],
    )

    async def _llm(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        seen_contents.append(messages[-1].content)
        if mode["fail"]:
            self._room_errors[room_id] = e01
            return
        key = self._active_turn_key
        outbox.set_slot("lead-architect", key, "SEND", to="@core-builder", message="STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n", commit="abcdef9")
        await recorder.send_message(
            "STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n",
            mentions=["@core-builder"],
        )

    monkeypatch.setattr(OpencodeAdapter, "on_turn", _llm)

    async def _run():
        t1 = _FakeTools()
        # Message 1 triggers 402 -> pause
        await ad.on_turn(
            [_msg("m-1", "User", "renaldy", "First spec text")],
            t1, None, None, None, is_session_bootstrap=False, room_id="room-t5"
        )
        assert len(seen_contents) == 1

        # Message 2 arrives while paused -> preturn runs (inbox updated), 0 LLM call, no_reply("paused")
        t2 = _FakeTools()
        await ad.on_turn(
            [_msg("m-2", "User", "renaldy", "Second updated spec text")],
            t2, None, None, None, is_session_bootstrap=False, room_id="room-t5"
        )
        assert len(seen_contents) == 1, "must NOT call LLM while paused"
        assert "paused" in t2.no_replies
        inb = json.load(open(os.path.join(state, "inbox", "lead-architect.json")))
        assert inb["body"] == "Second updated spec text"

        # Advance +60s -> resume probe uses latest inbox (Message 2)
        now_clock[0] += 60.0
        mode["fail"] = False
        t3 = _FakeTools()
        await ad._pause_probe_step(tools_override=t3)
        return t3

    asyncio.run(_run())
    assert len(seen_contents) == 2
    assert seen_contents[1] == "Second updated spec text"
    assert not os.path.exists(os.path.join(state, "pause", "lead-architect.json"))


# ---------------------------------------------------------------------------
# T5-08 [U] R->G: pause_max_s exceeded -> blocker with REASON: INFRA + seat override refused
# ---------------------------------------------------------------------------
def test_t5_08_pause_max_s_exceeded_blocks_with_infra_and_seat_override_refused(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter

    repo, state, cfg = _make_git_repo(tmp_path, pause_max_s=14400)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    cases = json.load(open(os.path.join(FIXTURES_B2, "provider_errors.json"), encoding="utf-8"))["cases"]
    e01 = next(c["input"] for c in cases if c["id"] == "E01")
    now_clock = [30000.0]

    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=lambda _d: asyncio.sleep(0),
        now_fn=lambda: now_clock[0],
    )

    async def _emit_402(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        self._room_errors[room_id] = e01

    monkeypatch.setattr(OpencodeAdapter, "on_turn", _emit_402)

    async def _run():
        t1 = _FakeTools()
        await ad.on_turn(
            [_msg("m-exp", "User", "renaldy", "Build health API")],
            t1, None, None, None, is_session_bootstrap=False, room_id="room-t5"
        )
        # Advance past pause_max_s (4 hours)
        now_clock[0] += 14400.0
        t2 = _FakeTools()
        res = await ad._pause_probe_step(tools_override=t2)
        return res, t2

    res, t2 = asyncio.run(_run())
    assert res == "expired"
    assert not os.path.exists(os.path.join(state, "pause", "lead-architect.json"))
    assert len(t2.sent) == 1
    msg_txt = t2.sent[0]["content"]
    assert "REASON: INFRA" in msg_txt, msg_txt
    assert "provider unavailable for 4 h" in msg_txt, msg_txt

    # Reason override from seat context (under real seat-launch) MUST be refused
    launcher = os.path.join(HOST_DIR, "seat-launch")
    assert os.path.isfile(launcher)
    env = dict(os.environ, DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT="core-builder", DF_HOOK="1")
    p = subprocess.run(
        [launcher, "--seat", "core-builder", "--", sys.executable, os.path.join(repo, "bin", "turn"), "emergency", "--reason", "INFRA", "--evidence", "spoof"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert p.returncode != 0
    assert "REFUSED" in (p.stdout + p.stderr)


# ---------------------------------------------------------------------------
# T5-09 [U] R->G: CONTEXT_OVERFLOW (E16) -> _force_fresh_session, reinjects +1, rotation note in prompt
# ---------------------------------------------------------------------------
def test_t5_09_context_overflow_rotates_session_and_adds_note(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfref import outbox

    repo, state, cfg = _make_git_repo(tmp_path, reinject_cap=3)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    cases = json.load(open(os.path.join(FIXTURES_B2, "provider_errors.json"), encoding="utf-8"))["cases"]
    e16 = next(c["input"] for c in cases if c["id"] == "E16")
    prompts_seen: list[str] = []

    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=lambda _d: asyncio.sleep(0),
        now_fn=lambda: 40000.0,
    )

    async def _llm(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        prompts_seen.append(str(self._active_preturn_output or ""))
        if len(prompts_seen) == 1:
            self._room_errors[room_id] = e16
            return
        key = self._active_turn_key
        outbox.set_slot("lead-architect", key, "SEND", to="@core-builder", message="STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n", commit="fedcba1")
        await recorder.send_message(
            "STAGE: 1\nWORK_ORDER_ID: WO-01\nACTION_REQUIRED: BUILD\n",
            mentions=["@core-builder"],
        )

    monkeypatch.setattr(OpencodeAdapter, "on_turn", _llm)

    async def _run():
        t1 = _FakeTools()
        await ad.on_turn(
            [_msg("m-ctx", "User", "renaldy", "Build health API")],
            t1, None, None, None, is_session_bootstrap=False, room_id="room-t5"
        )
        assert "room-t5" in ad._force_fresh_session
        for t in list(ad._bg_tasks):
            t.cancel()
        t2 = _FakeTools()
        await ad._run_internal_reinject(
            "room-t5",
            _msg("m-ctx", "User", "renaldy", "Build health API"),
            tools_override=t2,
        )

    asyncio.run(_run())
    turn_key = (json.load(open(os.path.join(state, "turn", "lead-architect.json")))).get("key", "")
    assert outbox.count("lead-architect", "reinjects", turn_key) == 1
    assert len(prompts_seen) == 2
    assert "Fresh Session Rotation" in prompts_seen[1]
    assert "context_overflow" in prompts_seen[1]
    evs = _read_jsonl(state, "lead-architect")
    assert any(e["event"] == "fresh_session" for e in evs)


# ---------------------------------------------------------------------------
# T5-10 [U] R->G: MODEL_ERROR clears _last_finish_length_rooms, delay 3s, except Exception logged
# ---------------------------------------------------------------------------
def test_t5_10_model_error_clears_finish_length_and_logs_adapter_exc(tmp_path, monkeypatch):
    from band.adapters.opencode.adapter import OpencodeAdapter
    from dfref import outbox

    repo, state, cfg = _make_git_repo(tmp_path, reinject_cap=3)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    ad, _ = _make_scripted_adapter(
        repo,
        script_fn=None,
        sleep_fn=lambda _d: asyncio.sleep(0),
        now_fn=lambda: 50000.0,
    )
    ad._last_finish_length_rooms.add("room-t5")

    async def _raise_exc(self, messages, recorder, history, p_msg, c_msg, *, is_session_bootstrap, room_id):
        raise RuntimeError("synthetic adapter failure boom")

    monkeypatch.setattr(OpencodeAdapter, "on_turn", _raise_exc)

    async def _run():
        t1 = _FakeTools()
        await ad.on_turn(
            [_msg("m-me", "User", "renaldy", "Build health API")],
            t1, None, None, None, is_session_bootstrap=False, room_id="room-t5"
        )
        for t in list(ad._bg_tasks):
            t.cancel()

    asyncio.run(_run())
    assert "room-t5" not in ad._last_finish_length_rooms, "MODEL_ERROR must clear _last_finish_length_rooms"
    turn_key = (json.load(open(os.path.join(state, "turn", "lead-architect.json")))).get("key", "")
    assert outbox.count("lead-architect", "reinjects", turn_key) == 1
    evs = _read_jsonl(state, "lead-architect")
    pe = [e for e in evs if e["event"] == "provider_error"]
    assert pe and pe[0]["class"] == "MODEL_ERROR" and pe[0]["subtype"] == "adapter"
    assert "synthetic adapter failure boom" in pe[0]["message_redacted"]
    reinj = [e for e in evs if e["event"] == "reinject"]
    assert reinj and reinj[0]["delay_s"] == 3.0


# ---------------------------------------------------------------------------
# T5-11 [U] R->G: send_failure suppressed (0 room posts), JSONL redacted (no URL, secretscan=0)
# ---------------------------------------------------------------------------
def test_t5_11_send_failure_suppressed_and_jsonl_redacted(tmp_path, monkeypatch):
    from dfturn import secretscan
    from dfturn.adapter import DarkFactoryAdapter, ToolCallRecorder, _FallbackInternalTools

    repo, state, cfg = _make_git_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)

    # Synthesize fake OpenRouter-shaped secret dynamically so this test file stays 0-hit on secretscan
    fake_tok = "sk" + "-or-v1-" + ("a1b2c3d4" * 8)
    raw_msg = f"402 Payment Required: Key limit exceeded. Manage key at https://openrouter.ai/settings/keys/12345 token={fake_tok}"

    inner = _FakeTools()
    rec = ToolCallRecorder(inner, seat="core-builder", turn_key="S1/WO-01/A1/BUILD")

    ad = DarkFactoryAdapter(
        seat="core-builder",
        repo=repo,
        opencode_url="http://127.0.0.1:4999",
        provider_id="openrouter",
        model_id="test/model",
        skip_preflight=True,
    )
    ad._active_turn_key = "S1/WO-01/A1/BUILD"
    fb = _FallbackInternalTools(ad, "room-t5")

    async def _run():
        r1 = await rec.send_failure(types.SimpleNamespace(message=raw_msg))
        r2 = await fb.send_failure(types.SimpleNamespace(message=raw_msg))
        return r1, r2

    r1, r2 = asyncio.run(_run())
    assert r1.get("suppressed") is True and r2.get("suppressed") is True
    assert inner.failures == [] and inner.sent == [], "send_failure must never post to room"

    jsonl_path = os.path.join(state, "logs", "events", "core-builder.jsonl")
    raw_jsonl = open(jsonl_path, encoding="utf-8").read()
    assert "https://openrouter.ai" not in raw_jsonl
    assert "<url>" in raw_jsonl
    assert fake_tok not in raw_jsonl
    assert secretscan.scan(raw_jsonl, config=True) == []


# ---------------------------------------------------------------------------
# T5-12 [U] R->G: JSONL schema, RFC3339 UTC ms, 10 MiB rotation (.1/.2/.3), factory-ctl >> + banner
# ---------------------------------------------------------------------------
def test_t5_12_jsonl_schema_rotation_and_factory_ctl_append(tmp_path, monkeypatch):
    from dfturn import errors

    state = str(tmp_path / "state")
    os.makedirs(state, exist_ok=True)
    monkeypatch.setenv("DF_STATE", state)

    ts_rx = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
    # Inject small rotation threshold to verify .1/.2/.3 rotation
    for i in range(40):
        errors.log_event(
            "gate-verifier",
            "turn_start" if i % 2 == 0 else "turn_end",
            f"S1/WO-01/A1/VERIFY-{i}",
            message="x" * 120,
            max_bytes=512,
        )

    base = os.path.join(state, "logs", "events", "gate-verifier.jsonl")
    assert os.path.isfile(base)
    assert os.path.isfile(base + ".1")
    assert os.path.isfile(base + ".2")
    assert os.path.isfile(base + ".3")

    for path in (base, base + ".1", base + ".2", base + ".3"):
        for line in open(path, encoding="utf-8"):
            obj = json.loads(line)
            for k in ("ts", "seat", "event", "turn_key"):
                assert k in obj, f"missing {k} in {obj}"
            assert ts_rx.match(obj["ts"]), f"bad ts {obj['ts']}"
            assert obj["event"] in errors.VALID_EVENTS

    ctl_src = open(os.path.join(HOST_DIR, "factory-ctl"), encoding="utf-8").read()
    assert not re.search(r'(?<!>)>"\$oc_log"', ctl_src), "factory-ctl must not truncate opencode log"
    assert not re.search(r'(?<!>)>"\$ad_log"', ctl_src), "factory-ctl must not truncate adapter log"
    assert '>>"$oc_log"' in ctl_src
    assert '>>"$ad_log"' in ctl_src
    assert "=== START opencode" in ctl_src
    assert "=== START adapter" in ctl_src


# ---------------------------------------------------------------------------
# T5-13 [U] R->G: preflight Docker daemon down -> status=INFRA, exit 75, 1 retry, cmd_commit INFRA text
# ---------------------------------------------------------------------------
def test_t5_13_preflight_docker_daemon_down_infra_exit_75(tmp_path, monkeypatch):
    from dfturn import engine

    repo, state, cfg = _make_git_repo(tmp_path)
    os.makedirs(os.path.join(repo, "plan", "stage-1"), exist_ok=True)
    os.makedirs(os.path.join(repo, "verification", "stage-1"), exist_ok=True)
    with open(os.path.join(repo, "plan", "stage-1", "ledger.md"), "w", encoding="utf-8") as f:
        f.write('INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n\nREQ-01 | NEW | Health returns 200 | GET /health 200 | "health returns 200"\n')
    with open(os.path.join(repo, "plan", "stage-1", "state.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "stage": 1,
                "status": "OPEN",
                "interface": "http",
                "health": "/health",
                "baseline_reqs": [],
                "wos": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING"}},
                "dispatch_author": "@renaldy",
            },
            f,
        )
    with open(os.path.join(repo, "verification", "stage-1", "test_health.py"), "w", encoding="utf-8") as f:
        f.write(
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_health(http):\n"
            "    r = http.get('/health')\n"
            "    assert r.status_code == 200\n"
        )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "OPERATOR: stage1")

    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent.sock")

    tp = _load_mod("tp_t5_13", os.path.join(ROOT, "bin", "test-preflight"))
    doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg, infra_retry_delay_s=0.01)
    assert rc == 75, f"expected exit 75, got {rc} doc={doc}"
    assert doc["status"] == "INFRA"
    assert doc["reasons"] == []
    assert doc.get("infra_reason")
    assert doc.get("attempts") == 2

    evs = _read_jsonl(state, "gate-verifier")
    assert any(e["event"] == "preflight_infra" for e in evs)

    # Seed WRITE_TESTS turn so cmd_commit checks the INFRA receipt
    from dfref import outbox

    monkeypatch.setenv("DF_SEAT", "gate-verifier")
    with open(os.path.join(state, "turn", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "mode": "WORK",
                "key": "S1/WO-01/A1/WRITE_TESTS",
                "stage": 1,
                "wo": "WO-01",
                "attempt": 1,
                "case": "WRITE_TESTS",
                "in_tag": "B",
            },
            f,
        )
    outbox.set_slot("gate-verifier", "S1/WO-01/A1/WRITE_TESTS", "WORK_PENDING")
    with pytest.raises(engine.RefusedError) as ei:
        engine.cmd_commit([])
    msg = str(ei.value)
    assert msg == "test-preflight INFRA (docker): not a test defect — rerun bin/run tp -- bin/test-preflight 1", msg
    assert "test-preflight REFUSED" not in msg


# ---------------------------------------------------------------------------
# T5-14 [U] R->G: factory-ctl budget-check (6 subcases a..f, 0 key leakage)
# ---------------------------------------------------------------------------
def test_t5_14_budget_check_all_6_cases_no_key_leak(tmp_path):
    from dfturn import secretscan

    # Synthetic fake keys (never real; constructed dynamically for secretscan hygiene)
    k_seats = "FAKE" + "_SEATS_KEY_9876543210"
    k_auth = "FAKE" + "_AUTH_KEY_1234567890"
    k_mgmt = "FAKE" + "_MGMT_KEY_5555555555"

    state_map = {
        "key_resp": {
            k_seats: {"data": {"label": "lbl-a", "creator_user_id": "u1", "limit_remaining": 50.0}},
            k_auth: {"data": {"label": "lbl-a", "creator_user_id": "u1", "limit_remaining": 50.0}},
        },
        "credits_resp": {"data": {"total_credits": 120.0, "total_usage": 20.0}},
    }

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            auth = self.headers.get("Authorization", "")
            tok = auth.split(" ", 1)[1].strip() if " " in auth else ""
            if self.path == "/api/v1/key":
                body = state_map["key_resp"].get(tok, {"data": {"limit_remaining": None}})
            elif self.path == "/api/v1/credits" and tok == k_mgmt:
                body = state_map["credits_resp"]
            else:
                self.send_response(401)
                self.end_headers()
                return
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()

    ctl = os.path.join(HOST_DIR, "factory-ctl")

    def _run_bc(seats_env_txt: str, auth_doc: dict | None, mgmt_txt: str = "", base_url: str | None = None):
        hdir = tmp_path / f"h-{threading.get_ident()}-{os.urandom(3).hex()}"
        xdg = tmp_path / f"x-{os.urandom(3).hex()}"
        sdir = tmp_path / f"s-{os.urandom(3).hex()}"
        hdir.mkdir()
        (hdir / "config.json").write_text(json.dumps({"min_budget_usd": 30}) + "\n")
        if seats_env_txt:
            (hdir / "seats.env").write_text(seats_env_txt, encoding="utf-8")
        if mgmt_txt:
            (hdir / "management.env").write_text(mgmt_txt, encoding="utf-8")
        if auth_doc is not None:
            ap = xdg / "opencode" / "auth.json"
            ap.parent.mkdir(parents=True)
            ap.write_text(json.dumps(auth_doc), encoding="utf-8")
        env = dict(
            os.environ,
            DF_HOST_DIR=str(hdir),
            DF_STATE=str(sdir),
            DF_PYTHON=sys.executable,
            XDG_DATA_HOME=str(xdg),
            DF_OPENROUTER_BASE_URL=base_url or f"http://127.0.0.1:{port}",
        )
        env.pop("DF_OPENROUTER_MANAGEMENT_KEY", None)
        p = subprocess.run([ctl, "budget-check"], capture_output=True, text=True, env=env, timeout=15)
        out = p.stdout + p.stderr
        for secret_val in (k_seats, k_auth, k_mgmt):
            assert secret_val not in out, f"key leaked in output: {out}"
        assert secretscan.scan(out, config=True) == []
        return p.returncode, out

    try:
        # (a) limit_remaining 50 -> PASS (0)
        rc, out = _run_bc(f"OPENROUTER_API_KEY={k_seats}\n", None)
        assert rc == 0 and "PASS" in out, out

        # (b) limit_remaining 5 -> FAIL (1)
        state_map["key_resp"][k_seats]["data"]["limit_remaining"] = 5.0
        rc, out = _run_bc(f"OPENROUTER_API_KEY={k_seats}\n", None)
        assert rc == 1 and "FAIL" in out, out

        # (c) limit_remaining null without management key -> WARN (2)
        state_map["key_resp"][k_seats]["data"]["limit_remaining"] = None
        rc, out = _run_bc(f"OPENROUTER_API_KEY={k_seats}\n", None)
        assert rc == 2 and "WARN" in out, out

        # (d) /credits 100 (120 - 20) -> PASS (0)
        rc, out = _run_bc(f"OPENROUTER_API_KEY={k_seats}\n", None, mgmt_txt=f"OPENROUTER_MANAGEMENT_KEY={k_mgmt}\n")
        assert rc == 0 and "PASS" in out and "100.00" in out, out

        # (e) seats.env + auth.json with different label -> FAIL ambiguous (1)
        state_map["key_resp"][k_auth]["data"]["label"] = "lbl-different"
        rc, out = _run_bc(f"OPENROUTER_API_KEY={k_seats}\n", {"openrouter": {"type": "api", "key": k_auth}})
        assert rc == 1 and "ambiguous" in out.lower(), out

        # (f) dead endpoint -> WARN (2)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        rc, out = _run_bc(f"OPENROUTER_API_KEY={k_seats}\n", None, base_url=f"http://127.0.0.1:{dead_port}")
        assert rc == 2 and "WARN" in out, out
    finally:
        srv.shutdown()


# ---------------------------------------------------------------------------
# T5-15 [U] R->G: install.sh --sync-config vs default CONFIG_KEEP + doctor drift/policy FAILs
# ---------------------------------------------------------------------------
def _docker_images_present():
    return all(
        subprocess.run(["docker", "image", "inspect", img], capture_output=True).returncode == 0
        for img in ("df-runner:v1", "df-faultproxy:v1")
    )


@pytest.mark.skipif(
    not (os.access(OPENCODE, os.X_OK) and shutil.which("docker") and _docker_images_present()),
    reason="needs opencode, docker and df-runner/df-faultproxy images",
)
def test_t5_15_install_sync_config_and_doctor_drift_guards(tmp_path):
    repo = str(tmp_path / "repo")
    subprocess.run(["git", "clone", "-q", ROOT, repo], check=True)
    for rel in ("host", "tools", "bin"):
        dst = os.path.join(repo, rel)
        shutil.rmtree(dst)
        shutil.copytree(os.path.join(ROOT, rel), dst)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    st = subprocess.run(["git", "-C", repo, "status", "--porcelain"], capture_output=True, text=True).stdout.strip()
    if st:
        subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: sync worktree"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    host = tmp_path / "opt"
    host.mkdir()
    (host / "seats.env").write_text("DF_ROOM_ID=00000000-0000-0000-0000-000000000000\n", encoding="utf-8")
    (host / "handles.json").write_text("{}\n", encoding="utf-8")
    (host / "base-images.txt").write_text("python:3.12-alpine\nscratch\n", encoding="utf-8")
    execd = host / "df-execd"
    execd.write_text("#!/bin/sh\nexit 0\n")
    execd.chmod(0o755)
    local_roots = ["/tmp/custom-kickoff-root"]
    (host / "config.json").write_text(
        json.dumps(
            {
                "turn_budget_s": 900,
                "craft_review_enabled": True,
                "reinject_cap": {s: 1 for s in SEATS},
                "kickoff_roots": local_roots,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    inst = os.path.join(repo, "host", "install.sh")
    env = dict(os.environ, DF_HOST_DIR=str(host), DF_STATE=str(tmp_path / "state"), DF_PYTHON=sys.executable, DF_OPENCODE=OPENCODE)

    # 1. Without --sync-config -> CONFIG_KEEP (G->G)
    p1 = subprocess.run([inst, "--target", str(host)], capture_output=True, text=True, env=env)
    assert p1.returncode == 0 and "CONFIG_KEEP reinject_cap" in p1.stdout, p1.stdout + p1.stderr
    conf1 = json.loads((host / "config.json").read_text())
    assert conf1["reinject_cap"]["lead-architect"] == 1
    assert conf1["kickoff_roots"] == local_roots

    # 2. Doctor FAILs on drift
    ctl = str(host / "factory-ctl")
    d1 = subprocess.run([ctl, "doctor", "--skip-seats", repo], capture_output=True, text=True, env=env)
    assert d1.returncode == 1 and "DOCTOR_RESULT: FAIL" in (d1.stdout + d1.stderr)

    # 3. With --sync-config -> reinject_cap synced, kickoff_roots preserved -> doctor PASS
    p2 = subprocess.run([inst, "--target", str(host), "--sync-config"], capture_output=True, text=True, env=env)
    assert p2.returncode == 0 and "CONFIG_SYNC reinject_cap" in p2.stdout, p2.stdout + p2.stderr
    conf2 = json.loads((host / "config.json").read_text())
    tmpl = json.loads(open(os.path.join(repo, "host", "config.json"), encoding="utf-8").read())
    assert conf2["reinject_cap"] == tmpl["reinject_cap"]
    assert conf2["kickoff_roots"] == local_roots

    d2 = subprocess.run([ctl, "doctor", "--skip-seats", repo], capture_output=True, text=True, env=env)
    assert d2.returncode == 0 and "DOCTOR_RESULT: PASS" in (d2.stdout + d2.stderr), d2.stdout + d2.stderr

    # 4. Doctor FAILs when allow_skip_preflight is absent or true, or preflight_budget_s == 30
    for mut in (
        lambda c: c.pop("allow_skip_preflight", None),
        lambda c: c.__setitem__("allow_skip_preflight", True),
        lambda c: c.__setitem__("preflight_budget_s", 30),
    ):
        bad = dict(conf2)
        mut(bad)
        (host / "config.json").write_text(json.dumps(bad, indent=2) + "\n")
        df = subprocess.run([ctl, "doctor", "--skip-seats", repo], capture_output=True, text=True, env=env)
        assert df.returncode == 1 and "DOCTOR_RESULT: FAIL" in (df.stdout + df.stderr), df.stdout + df.stderr

    # 5. Re-sync restores PASS
    p3 = subprocess.run([inst, "--target", str(host), "--sync-config"], capture_output=True, text=True, env=env)
    assert p3.returncode == 0
    d3 = subprocess.run([ctl, "doctor", "--skip-seats", repo], capture_output=True, text=True, env=env)
    assert d3.returncode == 0 and "DOCTOR_RESULT: PASS" in (d3.stdout + d3.stderr), d3.stdout + d3.stderr


# ---------------------------------------------------------------------------
# T5-16 [U] R->G: bin/run reads defer_cap from trusted config (defer_cap: 1 -> 2nd deferral gives up)
# ---------------------------------------------------------------------------
def test_t5_16_bin_run_defer_cap_from_trusted_config(tmp_path):
    repo, state, cfg = _make_git_repo(tmp_path)
    cfg_doc = json.load(open(cfg, encoding="utf-8"))
    cfg_doc["defer_cap"] = 1
    cfg_doc["turn_budget_s"] = 50  # <= 60 so left_turn = budget - 60 - elapsed <= 0 immediately
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(cfg_doc, f)

    # Seed turn state (began=now) so job() hits deferral branch immediately
    with open(os.path.join(state, "turn", "core-builder.json"), "w", encoding="utf-8") as f:
        json.dump({"key": "S1/WO-01/A1/BUILD", "began": 0}, f)

    # Create a slow dummy script executed as a job (preflight-style via allowlisted bin/preflight stub)
    pf_path = os.path.join(repo, "bin", "preflight")
    with open(pf_path, "w", encoding="utf-8") as f:
        f.write("#!/usr/bin/env python3\nimport time; time.sleep(30)\n")
    os.chmod(pf_path, 0o755)

    env = dict(
        os.environ,
        DF_REPO=repo,
        DF_STATE=state,
        DF_CONFIG=cfg,
        DF_SEAT="core-builder",
        DF_MANIFEST=os.path.join(state, "none"),
    )
    run_bin = os.path.join(repo, "bin", "run")

    # 1st call: defers once (count 0 < defer_cap 1 -> bumps count to 1, prints OUTCOME: DEFERRED)
    p1 = subprocess.run([run_bin, "pf", "--", "bin/preflight", "1"], cwd=repo, capture_output=True, text=True, env=env, timeout=15)
    assert p1.returncode == 0 and "DEFERRED job=" in p1.stdout, p1.stdout + p1.stderr

    # 2nd call: count == 1 >= defer_cap 1 -> gives up immediately with EXIT: 124 (on 405eefe hardcoded 3 -> still DEFERRED)
    p2 = subprocess.run([run_bin, "pf", "--", "bin/preflight", "1"], cwd=repo, capture_output=True, text=True, env=env, timeout=15)
    assert p2.returncode == 124, f"expected rc=124 on 2nd deferral with defer_cap=1, got {p2.returncode}: {p2.stdout + p2.stderr}"
    assert "outlived 1 turn budgets" in p2.stdout, p2.stdout
