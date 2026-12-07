import asyncio
import datetime
import json
import os
import shutil
import subprocess
import sys

import band
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, outbox
from dfturn.adapter import DarkFactoryAdapter, ToolCallRecorder, reverse_seat_from_sender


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
