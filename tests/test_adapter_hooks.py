import asyncio
import datetime
import json
import os
import shutil
import subprocess
import sys

import band
from band.core.exceptions import BandToolError
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, outbox
from dfturn.adapter import DarkFactoryAdapter, ToolCallRecorder, reverse_seat_from_sender
from dfturn.protocol import matches_slot


class FakeTools:
    def __init__(self) -> None:
        self.sent: list[tuple[str, object]] = []
        self.no_replies: list[str | None] = []

    async def send_message(self, content: str, mentions=None, *, attachment_ids=None):
        self.sent.append((content, mentions))
        return {"ok": True}

    async def no_reply(self, reason: str | None = None):
        self.no_replies.append(reason)
        return {"status": "no_reply"}

    async def create_chatroom(self, task_id=None):
        return "should-never-run"

    async def send_event(self, payload: str, event_type: str):
        return {"event": event_type, "payload": payload}

    async def get_participants_snapshot(self):
        return [{"handle": "antoniorenaldy24"}]


class FakeRestMessages:
    def __init__(self) -> None:
        self.posted: list[tuple[str, object]] = []

    async def create_agent_chat_message(self, room_id: str, *, message):
        self.posted.append((room_id, message))
        return {"ok": True}


class FakeRest:
    def __init__(self) -> None:
        self.agent_api_messages = FakeRestMessages()


class HarnessAdapter(DarkFactoryAdapter):
    def __init__(self, *, seat: str, repo: str, model_behavior):
        super().__init__(seat=seat, repo=repo, skip_preflight=True)
        self._model_behavior = model_behavior
        self._rest = FakeRest()

    def require_rest_client(self, client):
        return self._rest

    def build_rest_client(self):
        return self._rest

    async def on_turn(self, messages, tools, history, participants_msg, contacts_msg, *, is_session_bootstrap, room_id):
        orig_super = DarkFactoryAdapter.__mro__[1].on_turn

        async def _fake_super(self_inner, msgs, rec_tools, *args, **kwargs):
            await self._model_behavior(msgs, rec_tools)

        DarkFactoryAdapter.__mro__[1].on_turn = _fake_super
        try:
            await super().on_turn(
                messages, tools, history, participants_msg, contacts_msg,
                is_session_bootstrap=is_session_bootstrap, room_id=room_id,
            )
        finally:
            DarkFactoryAdapter.__mro__[1].on_turn = orig_super


def _make_repo(tmp_path):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "logs", "preflight"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"turn_budget_s": 1200, "reinject_cap": {"lead-architect": 1, "core-builder": 1, "gate-verifier": 1}}, f)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copytree(os.path.join(ROOT, "mandates"), os.path.join(repo, "mandates"))
    shutil.copy2(os.path.join(ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    shutil.copy2(os.path.join(ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))
    subprocess.run(["git", "-C", repo, "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init"], check=True, env=env)
    return repo, state, cfg


def _msg(mid: str, sender_type: str, sender_name: str, content: str) -> band.PlatformMessage:
    return band.PlatformMessage(
        id=mid,
        room_id="room-1",
        content=content,
        sender_id="uid-1",
        sender_type=sender_type,
        sender_name=sender_name,
        message_type="text",
        metadata={},
        created_at=datetime.datetime.now(datetime.timezone.utc),
    )


def test_adapter_preturn_bypass_and_abandoned_turn_emergency(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    woke = {"count": 0}

    async def model_does_nothing(msgs, tools):
        woke["count"] += 1

    adapter = HarnessAdapter(seat="lead-architect", repo=repo, model_behavior=model_does_nothing)
    vis = adapter._mcp_tool_visibility()
    assert vis["band_create_chatroom"] is False
    assert vis["band_store_memory"] is False
    assert vis["band_read_room_file"] is False

    rec = ToolCallRecorder(FakeTools())
    with pytest.raises(PermissionError):
        asyncio.run(rec.create_chatroom())

    t1 = FakeTools()
    asyncio.run(adapter.on_turn(
        [_msg("m1", "User", "renaldy", "Build health API")],
        t1, None, None, None, is_session_bootstrap=False, room_id="room-1",
    ))
    assert woke["count"] == 1
    assert t1.no_replies == ["reinject_pending"]

    t2 = FakeTools()
    asyncio.run(adapter.on_turn(
        [_msg("m2", "User", "renaldy", "Build health API")],
        t2, None, None, None, is_session_bootstrap=False, room_id="room-1",
    ))
    assert woke["count"] == 2
    assert len(t2.sent) == 1
    assert "ACTION_REQUIRED: STAGE_BLOCKED" in t2.sent[0][0]
    assert t2.sent[0][1] == [{"handle": "renaldy"}]

    t3 = FakeTools()
    asyncio.run(adapter.on_turn(
        [_msg("m3", "User", "renaldy", "Build health API")],
        t3, None, None, None, is_session_bootstrap=False, room_id="room-1",
    ))
    assert woke["count"] == 3


def test_adapter_startup_sweep_posts_unconfirmed_slot(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", "room-99")
    monkeypatch.setenv("DF_HANDLE_CORE_BUILDER", "owner/core-builder")

    async def noop(msgs, tools):
        return

    adapter = HarnessAdapter(seat="lead-architect", repo=repo, model_behavior=noop)
    outbox.set_slot("lead-architect", "S1/WO-01/A1/TESTS_READY", "SEND", to="@core-builder", message="hello", commit="a" * 40)

    posted = asyncio.run(adapter.startup_sweep())
    assert posted == ["a" * 40]
    assert len(adapter._rest.agent_api_messages.posted) == 1
    assert outbox.is_confirmed("lead-architect", "a" * 40)

    posted2 = asyncio.run(adapter.startup_sweep())
    assert posted2 == []


def test_sender_normalization():
    hmap = {"lead-architect": "antoniorenaldy24/lead-architect"}
    assert reverse_seat_from_sender("Agent", "Lead Architect", "id-1", {"handle": "antoniorenaldy24/lead-architect"}, hmap) == "@lead-architect"
    assert reverse_seat_from_sender("User", "renaldy", "id-2", {"handle": "antoniorenaldy24"}, hmap) == "@antoniorenaldy24"


def test_adapter_mcp_visibility_blocks_hashed_band_prefix(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)

    async def noop(msgs, tools):
        return

    adapter = HarnessAdapter(seat="lead-architect", repo=repo, model_behavior=noop)
    adapter._mcp_server_name = "band_521585cf"
    vis = adapter._mcp_tool_visibility()
    assert vis["band_521585cf_band_create_chatroom"] is False
    assert vis["band_521585cf_band_store_memory"] is False
    assert vis["band_521585cf_band_send_room_file"] is False


def test_adapter_internal_reinject_avoids_self_mention(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    woke = {"count": 0}

    async def model_does_nothing(msgs, tools):
        woke["count"] += 1

    adapter = HarnessAdapter(seat="lead-architect", repo=repo, model_behavior=model_does_nothing)
    msg = _msg("m-self", "User", "renaldy", "Build health API")

    async def _run():
        t1 = FakeTools()
        await adapter.on_turn([msg], t1, None, None, None, is_session_bootstrap=False, room_id="room-1")
        for task in list(adapter._bg_tasks):
            task.cancel()
        await adapter._run_internal_reinject("room-1", msg)

    asyncio.run(_run())
    assert woke["count"] == 2
    posted = adapter._rest.agent_api_messages.posted
    assert len(posted) == 1
    assert "ACTION_REQUIRED: STAGE_BLOCKED" in posted[0][1].content
    handles = [m.handle for m in posted[0][1].mentions]
    assert handles == ["renaldy"]
    assert "owner/lead-architect" not in handles


def test_user_sender_normalization_and_matches_slot_resolve_handle_map():
    hmap = {
        "lead-architect": "antoniorenaldy24/lead-architect",
        "core-builder": "antoniorenaldy24/core-builder",
        "renaldy antonio": "antoniorenaldy24",
    }
    assert reverse_seat_from_sender("User", "renaldy antonio", "id-2", {}, hmap) == "@antoniorenaldy24"
    sha = "b" * 40
    msg = (
        "@renaldy antonio\n"
        "STAGE: 1\n"
        "WORK_ORDER_ID: DONE\n"
        "ATTEMPT: 1/3\n"
        f"COMMIT_SHA: {sha}\n"
        "ARTIFACTS: plan/stage-1/report.md\n"
        "ACTION_REQUIRED: STAGE_DONE\n"
        "REASON: NONE\n"
        "Stage 1 complete."
    )
    slot = {"key": "S1/WO-01/A1/ACCEPTED", "mode": "SEND", "to": "@renaldy antonio", "message": msg, "commit": sha}
    assert matches_slot(slot, msg, ["@antoniorenaldy24"], hmap) is True
    assert matches_slot(slot, msg, ["@other-user"], hmap) is False


def test_adapter_mcp_visibility_blocks_nonessential_band_tools_and_builds_clean_prompt(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)

    async def noop(msgs, tools):
        return

    adapter = HarnessAdapter(seat="lead-architect", repo=repo, model_behavior=noop)

    async def _start_and_stop():
        await adapter.on_started("lead-architect", "Plans stages")
        if adapter._poller_task is not None:
            adapter._poller_task.cancel()
            try:
                await adapter._poller_task
            except asyncio.CancelledError:
                pass

    asyncio.run(_start_and_stop())
    adapter._mcp_server_name = "band_521585cf"

    vis = adapter._mcp_tool_visibility()
    for frag in (
        "create_chatroom",
        "store_memory",
        "send_room_file",
        "send_event",
        "add_participant",
        "remove_participant",
        "lookup_peers",
        "get_participants",
    ):
        assert vis[f"band_521585cf_band_{frag}"] is False
    assert vis["band_521585cf_*"] is True

    turn_sys = adapter._build_turn_system("room-42")
    assert "When you need approval or clarification" not in turn_sys
    assert "band_521585cf_band_send_message" in turn_sys
    assert "band_521585cf_band_no_reply" in turn_sys
    assert "Current chat_id: room-42" in turn_sys

    adapter._active_preturn_output = "OUTCOME: WORK\nCASE: DISPATCH\nNEXT: bin/run commit -- bin/turn commit"
    parts = adapter._build_prompt_parts([_msg("m1", "User", "renaldy", "Build app")], None, None)
    assert "[DarkFactory Pre-Turn]" in parts[0]["text"]
    assert "CASE: DISPATCH" in parts[0]["text"]


def test_recorder_guards_work_pending_mismatch_double_send_and_no_reply(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    handles_path = tmp_path / "handles.json"
    handles_path.write_text(json.dumps({
        "lead-architect": "antoniorenaldy24/lead-architect",
        "core-builder": "antoniorenaldy24/core-builder",
        "gate-verifier": "antoniorenaldy24/gate-verifier",
        "renaldy antonio": "antoniorenaldy24",
    }), encoding="utf-8")
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_HANDLES_FILE", str(handles_path))

    key = "S1/PLAN/A1/DISPATCH"
    outbox.set_slot("lead-architect", key, "WORK_PENDING")
    fake = FakeTools()
    rec = ToolCallRecorder(fake, seat="lead-architect", turn_key=key)

    with pytest.raises(BandToolError, match="WORK_PENDING"):
        asyncio.run(rec.send_message("Stage 1 plan ready!", mentions=["@antoniorenaldy24"]))
    assert fake.sent == []
    assert rec.settled is False
    assert rec.calls == []

    with pytest.raises(BandToolError, match="WORK_PENDING"):
        asyncio.run(rec.no_reply("hallucinated"))
    assert fake.no_replies == []
    assert rec.settled is False

    # Defer marker allows no_reply during WORK_PENDING
    defer_file = os.path.join(state, "defer", "lead-architect.json")
    open(defer_file, "w", encoding="utf-8").write(json.dumps({"jid": "j1"}))
    rec_defer = ToolCallRecorder(FakeTools(), seat="lead-architect", turn_key=key)
    asyncio.run(rec_defer.no_reply("deferred"))
    assert rec_defer.settled is True
    os.unlink(defer_file)

    sha = "c" * 40
    valid_msg = (
        "@gate-verifier\n"
        "STAGE: 1\n"
        "WORK_ORDER_ID: TESTS\n"
        "ATTEMPT: 1/3\n"
        f"COMMIT_SHA: {sha}\n"
        "ARTIFACTS: plan/stage-1/ledger.md, plan/stage-1/wo.md\n"
        "ACTION_REQUIRED: WRITE_TESTS\n"
        "REASON: NONE\n"
        "Stage 1 plan committed."
    )
    outbox.set_slot("lead-architect", key, "SEND", to="@gate-verifier", message=valid_msg, commit=sha)

    with pytest.raises(BandToolError, match="does not match"):
        asyncio.run(rec.send_message("Hallucinated prose", mentions=["@antoniorenaldy24/gate-verifier"]))
    assert fake.sent == []
    assert rec.settled is False

    with pytest.raises(BandToolError, match="exactly one mention"):
        asyncio.run(rec.send_message(valid_msg, mentions=["@antoniorenaldy24/gate-verifier", "@antoniorenaldy24"]))
    assert fake.sent == []

    with pytest.raises(BandToolError, match="committed SEND slot"):
        asyncio.run(rec.no_reply("skip"))
    assert fake.no_replies == []

    asyncio.run(rec.send_message(valid_msg, mentions=["@antoniorenaldy24/gate-verifier"]))
    assert len(fake.sent) == 1
    assert rec.settled is True
    assert len(rec.calls) == 1

    with pytest.raises(BandToolError, match="already settled"):
        asyncio.run(rec.send_message(valid_msg, mentions=["@antoniorenaldy24/gate-verifier"]))
    assert len(fake.sent) == 1


def test_guard_rejection_in_abandoned_turn_preserves_outbox_reinject_and_emergency(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_HANDLE_LEAD_ARCHITECT", "owner/lead-architect")

    guard_errors = []

    async def model_tries_rogue_send(msgs, tools):
        try:
            await tools.send_message("Hallucinated status update", mentions=["@renaldy"])
        except BandToolError as exc:
            guard_errors.append(str(exc))

    adapter = HarnessAdapter(seat="lead-architect", repo=repo, model_behavior=model_tries_rogue_send)
    msg = _msg("m-rogue", "User", "renaldy", "Build health API")

    async def _run():
        t1 = FakeTools()
        await adapter.on_turn([msg], t1, None, None, None, is_session_bootstrap=False, room_id="room-1")
        assert t1.sent == []
        assert t1.no_replies == ["reinject_pending"]
        for task in list(adapter._bg_tasks):
            task.cancel()
        await adapter._run_internal_reinject("room-1", msg)

    asyncio.run(_run())
    assert len(guard_errors) == 2
    posted = adapter._rest.agent_api_messages.posted
    assert len(posted) == 1
    assert "ACTION_REQUIRED: STAGE_BLOCKED" in posted[0][1].content


def test_recorder_allows_internal_sdk_events_and_participants_snapshot_but_blocks_mcp():
    rec = ToolCallRecorder(FakeTools())
    ev = asyncio.run(rec.send_event("{}", "tool_call"))
    assert ev["event"] == "tool_call"
    snap = asyncio.run(rec.get_participants_snapshot())
    assert snap == [{"handle": "antoniorenaldy24"}]
    with pytest.raises(PermissionError):
        asyncio.run(rec.execute_tool_call("band_521585cf_band_send_event", {}))


def test_fresh_session_per_work_turn_and_step_guard_circuit_breakers(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MAX_STEPS_PER_TURN", "2")

    class FakeOpencodeClient:
        def __init__(self):
            self.created = 0
            self.aborted: list[str] = []

        async def create_session(self, *, title: str):
            self.created += 1
            return {"id": f"ses_{self.created}"}

        async def abort_session(self, session_id: str):
            self.aborted.append(session_id)

    async def noop(msgs, tools):
        return

    adapter = HarnessAdapter(seat="gate-verifier", repo=repo, model_behavior=noop)
    fake_client = FakeOpencodeClient()
    adapter._client = fake_client

    async def _run():
        rs = await adapter._get_or_create_room_state("room-cb")
        s1 = await adapter._ensure_session(rs, None)
        s2 = await adapter._ensure_session(rs, None)
        assert s1 == "ses_1" and s2 == "ses_2"
        assert await adapter._seed_replay(rs, FakeTools(), None, messages=[], is_session_bootstrap=True) is None

        turn = adapter._begin_turn(rs, session_id=s2, client=fake_client, tools=FakeTools(), sender_ids=["u1"])
        from types import SimpleNamespace
        for idx in range(1, 4):
            info = SimpleNamespace(
                id=f"m{idx}", role="assistant", parent_id=turn.prompt_id,
                summary=False, agent="build", tokens=None, error=None,
            )
            await adapter._handle_message_update(rs, info)
        assert fake_client.aborted == ["ses_2"]
        assert turn.turn_future.done()
        assert "max_steps_exceeded" in (turn.last_error_message or "")

    asyncio.run(_run())

    outbox.set_slot("gate-verifier", "S1/WO-02/A1/VERIFY", "WORK_PENDING")
    aborted_reasons: list[str] = []
    rec = ToolCallRecorder(
        FakeTools(),
        seat="gate-verifier",
        turn_key="S1/WO-02/A1/VERIFY",
        max_guard_rejections=3,
        on_abort=aborted_reasons.append,
    )
    for _ in range(3):
        with pytest.raises(BandToolError):
            asyncio.run(rec.no_reply("loop"))
    assert len(aborted_reasons) == 1
    assert "max_guard_rejections" in aborted_reasons[0]


def test_reinject_reuses_session_for_same_key_but_rotates_on_new_key_or_guard_abort(tmp_path, monkeypatch):
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)

    class FakeOpencodeClient:
        def __init__(self):
            self.created = 0
            self.aborted: list[str] = []

        async def create_session(self, *, title: str):
            self.created += 1
            return {"id": f"ses_{self.created}"}

        async def abort_session(self, session_id: str):
            self.aborted.append(session_id)

    async def noop(msgs, tools):
        return

    adapter = HarnessAdapter(seat="core-builder", repo=repo, model_behavior=noop)
    fake_client = FakeOpencodeClient()
    adapter._client = fake_client

    async def _run():
        rs = await adapter._get_or_create_room_state("room-reinject")
        # 1. First turn on WO-01 creates ses_1
        adapter._active_turn_key = "S1/WO-01/A1/BUILD"
        s1 = await adapter._ensure_session(rs, None)
        assert s1 == "ses_1"

        # 2. Step-cap abort on same key does NOT poison session -> reinject reuses ses_1
        turn1 = adapter._begin_turn(rs, session_id=s1, client=fake_client, tools=FakeTools(), sender_ids=["u1"])
        await adapter._abort_room_turn("room-reinject", "max_steps_exceeded (22)")
        assert turn1.turn_future.done()
        s1_reinject = await adapter._ensure_session(rs, None)
        assert s1_reinject == "ses_1"

        # 3. Guard-rejection abort forces a fresh session even for the same key -> ses_2
        adapter._begin_turn(rs, session_id=s1_reinject, client=fake_client, tools=FakeTools(), sender_ids=["u1"])
        await adapter._abort_room_turn("room-reinject", "max_guard_rejections (4)")
        s2 = await adapter._ensure_session(rs, None)
        assert s2 == "ses_2"

        # 4. New turn_key rotates to a fresh session -> ses_3
        adapter._active_turn_key = "S1/WO-02/A1/BUILD"
        s3 = await adapter._ensure_session(rs, None)
        assert s3 == "ses_3"

    asyncio.run(_run())

    # Continuation nudge replaces verbose preturn banner on same-key reinject
    adapter._active_preturn_output = "OUTCOME: WORK\nCASE: BUILD"
    adapter._active_reinject_nudge = "[DarkFactory Continuation on S1/WO-01/A1/BUILD]: finish now"
    parts = adapter._build_prompt_parts([_msg("m1", "Agent", "lead-architect", "WO-01")], None, None)
    assert parts[0]["text"].startswith("[DarkFactory Continuation on S1/WO-01/A1/BUILD]")
    assert "[DarkFactory Pre-Turn]" not in parts[0]["text"]


def test_adapter_ignores_messages_from_non_active_df_room_id(tmp_path, monkeypatch):
    """Live rehearsal fix: when DF_ROOM_ID is set, messages from other BAND rooms
    must be answered with no_reply without invoking preturn-hook or mutating repo/state.
    """
    repo, state, cfg = _make_repo(tmp_path)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", "00000000-0000-4000-8000-000000000001")

    called = {"model": 0}

    async def model_should_not_run(msgs, tools):
        called["model"] += 1

    adapter = HarnessAdapter(seat="lead-architect", repo=repo, model_behavior=model_should_not_run)
    tools = FakeTools()
    stray_msg = _msg("m-old-room", "User", "antoniorenaldy24", "@lead-architect old room message")
    asyncio.run(adapter.on_turn(
        [stray_msg], tools, None, None, None,
        is_session_bootstrap=False,
        room_id="99999999-9999-4999-8999-999999999999",
    ))

    assert called["model"] == 0
    assert len(tools.sent) == 0
    assert len(tools.no_replies) == 1
    assert "non-active room" in (tools.no_replies[0] or "")
    assert not os.path.exists(os.path.join(repo, "plan", "stage-1"))
    assert not os.path.exists(os.path.join(state, "turn", "lead-architect.json"))
