"""V1.3.6 Batch 3 Commit 3 (T11'a): Multi-part handoff, A3-13 black-box room, F5-F9, --harden.

Contract: 22-b3-acceptance-spec.md §3.3 & §4 (17 pytest items: 15 R->G, 2 G->G).
G->G items: test_t11a_01_..., test_t11a_15_...
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import random
import stat
import subprocess
import sys
from unittest import mock

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import outbox  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import adapter as df_adapter  # noqa: E402
from dfturn import handoff, protocol  # noqa: E402
from test_topology_d import _setup_repo  # noqa: E402

FIXTURES_B3 = os.path.join(REPO_ROOT, "tests", "fixtures", "b3")
UUID_ROOM = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def _load_oracle():
    p = os.path.join(FIXTURES_B3, "handoff_parts_oracle.py")
    spec = importlib.util.spec_from_file_location("handoff_parts_oracle", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeInnerTools:
    def __init__(self):
        self.sent: list[dict] = []
        self.no_replies: list[str] = []
        self.participants: list = []
        self.agent_id = "agent-1"

    async def send_message(self, content: str, mentions=None, *, attachment_ids=None):
        self.sent.append({"content": content, "mentions": mentions, "attachment_ids": attachment_ids})
        return {"ok": True}

    async def no_reply(self, reason=None):
        self.no_replies.append(str(reason or ""))
        return {"ok": True}

    async def execute_tool_call(self, name: str, arguments: dict, *a, **kw):
        self.sent.append({"tool": name, "content": arguments.get("content") or arguments.get("message") or "",
                          "mentions": arguments.get("mentions")})
        return {"ok": True}

    async def execute_tool_call_structured(self, name: str, arguments: dict, *a, **kw):
        return await self.execute_tool_call(name, arguments, *a, **kw)


class _FakeMsg:
    def __init__(self, msg_id: str, sender_name: str, content: str):
        self.id = msg_id
        self.sender_type = "agent"
        self.sender_name = sender_name
        self.sender_id = sender_name
        self.metadata = {}
        self.content = content


def _make_45k_protocol_message(commit_sha: str = "abcdef1234567890abcdef1234567890abcdef12") -> str:
    hdr = protocol.format_message(
        "@core-builder", 1, "WO-01", 1, commit_sha, "plan/stage-1/ledger.md", "BUILD", "NONE", ["Ready to build"]
    )
    body_lines = [f"REQ-LINE-{i:04d}: " + ("abcdefghij " * 8).strip() for i in range(520)]
    return hdr + "\n\n== HANDOFF BUILD S1/WO-01 ==\n" + "\n".join(body_lines)


def _make_bare_adapter(repo: str, seat: str = "core-builder", *, now_fn=None) -> df_adapter.DarkFactoryAdapter:
    ad = object.__new__(df_adapter.DarkFactoryAdapter)
    ad._seat = seat
    ad._repo = repo
    ad._turn_lock = asyncio.Lock()
    ad._next_turn_is_pause_probe = False
    ad._cached_participants = {}
    ad._cached_agent_id = None
    ad._rest = None
    ad._room_errors = {}
    ad._bg_tasks = set()
    ad._max_guard_rejections = 4
    ad._active_turn_key = None
    ad._active_preturn_output = ""
    ad._session_turn_keys = {}
    ad._context_rotation_rooms = set()
    ad._force_fresh_session = set()
    ad._last_finish_length_rooms = set()
    ad._active_reinject_nudge = None
    ad._transient_retries = {}
    ad._transient_elapsed = {}
    ad._queue_eval_active = False
    ad._now = now_fn if now_fn is not None else (lambda: 1000.0)
    ad._sleep = lambda _s: asyncio.sleep(0)
    ad._jsonl_max_bytes = 5 * 1024 * 1024
    ad._budget_reader = None
    ad._release_check_runner = None
    return ad


# ---------------------------------------------------------------------------
# T11a-01 [U] G->G: Message <= 20,000 chars -> exact 1 post equal to slot["message"]
# ---------------------------------------------------------------------------
def test_t11a_01_short_message_single_post_unchanged(tmp_path, monkeypatch):
    state = str(tmp_path / "state")
    os.makedirs(state, exist_ok=True)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", str(tmp_path / "missing.json"))

    sha = "a" * 40
    msg = protocol.format_message("@core-builder", 1, "WO-01", 1, sha, "stage-1/", "BUILD", "NONE", ["Short msg"])
    assert len(msg) <= 20000
    tkey = "S1/WO-01/A1/BUILD"
    outbox.set_slot("lead-architect", tkey, "SEND", to="@core-builder", message=msg, commit=sha)

    inner = _FakeInnerTools()
    rec = df_adapter.ToolCallRecorder(inner, seat="lead-architect", turn_key=tkey)
    asyncio.run(rec.send_message(msg, mentions=[{"handle": "core-builder"}]))
    assert len(inner.sent) == 1
    assert inner.sent[0]["content"] == msg
    assert len(rec.calls) == 1 and rec.settled is True


# ---------------------------------------------------------------------------
# T11a-02 [U] R->G: split_handoff_parts matches oracle byte-for-byte on all vectors
# ---------------------------------------------------------------------------
def test_t11a_02_split_handoff_parts_matches_oracle():
    oracle = _load_oracle()
    fn = getattr(handoff, "split_handoff_parts", None)
    assert fn is not None, "handoff.split_handoff_parts missing"

    vecs = oracle._vectors()
    assert len(vecs) == 7
    for name, full in vecs.items():
        got = fn(full, turn_key="S1/WO-01/A1/REPAIR", commit_sha="0123456789abcdef")
        want = oracle.split_handoff_parts(full, turn_key="S1/WO-01/A1/REPAIR", commit_sha="0123456789abcdef")
        assert got == want, f"vector {name} mismatch"


# ---------------------------------------------------------------------------
# T11a-03 [U] R->G: reassemble (shuffled, dup, missing, tampered, mixed) matches oracle
# ---------------------------------------------------------------------------
def test_t11a_03_reassemble_matches_oracle():
    oracle = _load_oracle()
    assert hasattr(handoff, "reassemble") and hasattr(handoff, "PartError")
    full = oracle._vectors()["45k_lines"]
    parts = handoff.split_handoff_parts(full, turn_key="S1/WO-01/A1/BUILD", commit_sha="0123456789abcdef")
    assert len(parts) >= 3

    # Shuffled + exact duplicate
    shuffled = parts[:] + [parts[0], parts[-1]]
    random.Random(19).shuffle(shuffled)
    assert handoff.reassemble(shuffled) == full

    # Missing part -> PartError
    with pytest.raises(handoff.PartError):
        handoff.reassemble(parts[:-1])
    with pytest.raises(handoff.PartError):
        handoff.reassemble(parts[1:])

    # Tampered payload -> PartError (SHA mismatch)
    tamp = parts[:]
    tamp[0] = tamp[0][:-1] + ("A" if tamp[0][-1] != "A" else "B")
    with pytest.raises(handoff.PartError):
        handoff.reassemble(tamp)

    # Length mismatch -> PartError
    short_p = parts[:]
    short_p[0] = short_p[0][:-2]
    with pytest.raises(handoff.PartError):
        handoff.reassemble(short_p)

    # Mixed identity -> PartError
    other = handoff.split_handoff_parts(full, turn_key="S1/WO-02/A1/BUILD", commit_sha="0123456789abcdef")
    with pytest.raises(handoff.PartError):
        handoff.reassemble([parts[0], other[1], parts[2]])


# ---------------------------------------------------------------------------
# T11a-04 [U] R->G: 45k handoff is no longer truncated at 24,000
# ---------------------------------------------------------------------------
def test_t11a_04_handoff_45k_not_truncated_at_24000():
    lines = [f"REQ-{i:04d} | NEW | " + ("x" * 70) for i in range(520)]
    raw_45k = "\n".join(lines)
    assert len(raw_45k) > 45000
    san = handoff.sanitize_handoff(raw_45k)
    assert len(san) > 45000, f"unexpected truncation at {len(san)}"
    assert "truncated" not in san.lower()
    parts = handoff.split_handoff_parts(san, turn_key="S1/TESTS/A1/WRITE_TESTS", commit_sha="abcdef1234567890")
    assert len(parts) == 3
    assert all(len(p) <= 20000 for p in parts)
    assert handoff.reassemble(parts) == san


# ---------------------------------------------------------------------------
# T11a-05 [U] R->G: ToolCallRecorder posts M parts sequentially, identical mentions, 1 settlement
# ---------------------------------------------------------------------------
def test_t11a_05_recorder_posts_m_parts_same_mentions_one_settlement(tmp_path, monkeypatch):
    state = str(tmp_path / "state")
    os.makedirs(state, exist_ok=True)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", str(tmp_path / "missing.json"))

    sha = "abcdef1234567890abcdef1234567890abcdef12"
    full = _make_45k_protocol_message(sha)
    assert len(full) > 45000
    tkey = "S1/WO-01/A1/BUILD"
    outbox.set_slot("lead-architect", tkey, "SEND", to="@core-builder", message=full, commit=sha)

    # (a) send_message path
    inner1 = _FakeInnerTools()
    rec1 = df_adapter.ToolCallRecorder(inner1, seat="lead-architect", turn_key=tkey)
    asyncio.run(rec1.send_message(full[:3000], mentions=[{"handle": "core-builder"}]))
    assert len(inner1.sent) == 3
    assert all(len(x["content"]) <= 20000 for x in inner1.sent)
    assert all(x["mentions"] == [{"handle": "core-builder"}] for x in inner1.sent)
    assert handoff.reassemble([x["content"] for x in inner1.sent]) == full
    assert len(rec1.calls) == 1 and rec1.settled is True

    # (b) execute_tool_call path
    inner2 = _FakeInnerTools()
    rec2 = df_adapter.ToolCallRecorder(inner2, seat="lead-architect", turn_key=tkey)
    asyncio.run(rec2.execute_tool_call("band_send_message", {"content": full[:3000], "mentions": ["core-builder"]}))
    assert len(inner2.sent) == 3
    assert all(x["mentions"] == ["core-builder"] for x in inner2.sent)
    assert handoff.reassemble([x["content"] for x in inner2.sent]) == full
    assert len(rec2.calls) == 1 and rec2.settled is True


# ---------------------------------------------------------------------------
# T11a-06 [U] R->G: startup_sweep and POST_SLOT post all M parts before --confirm
# ---------------------------------------------------------------------------
def test_t11a_06_startup_sweep_and_post_slot_all_parts_before_confirm(tmp_path, monkeypatch):
    repo, state, cfg = _setup_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", UUID_ROOM)

    sha = "1234567890abcdef1234567890abcdef12345678"
    full = _make_45k_protocol_message(sha)
    tkey = "S1/WO-01/A1/BUILD"
    outbox.set_slot("lead-architect", tkey, "SEND", to="@core-builder", message=full, commit=sha)

    # (a) startup_sweep
    events_log: list[str] = []
    posted_parts: list[tuple[str, list[str]]] = []

    class _FakeAgentMsgs:
        async def create_agent_chat_message(self, rid, *, message):
            p = handoff.parse_part(message.content)
            events_log.append(f"post:{p['i']}/{p['m']}")
            posted_parts.append((message.content, [m.handle for m in (message.mentions or [])]))

    class _FakeRest:
        agent_api_messages = _FakeAgentMsgs()

    ad = _make_bare_adapter(repo, seat="lead-architect")
    ad._rest = _FakeRest()
    ad._run_outbox_hook = lambda *args: (events_log.append(" ".join(args)), {})[1]
    ad._evaluate_lead_queue = lambda *_a, **_kw: asyncio.sleep(0)

    res = asyncio.run(ad.startup_sweep())
    assert res == [sha]
    assert events_log == ["post:1/3", "post:2/3", "post:3/3", f"--confirm {sha}"]
    assert all(m == ["core-builder"] for _, m in posted_parts)
    assert handoff.reassemble([c for c, _ in posted_parts]) == full

    # (b) POST_SLOT via _post_via_tools
    tools = _FakeInnerTools()
    order_ps: list[str] = []
    orig_sm = tools.send_message

    async def _track_sm(content, mentions=None, *, attachment_ids=None):
        p = handoff.parse_part(content)
        order_ps.append(f"ps:{p['i']}/{p['m']}")
        return await orig_sm(content, mentions=mentions, attachment_ids=attachment_ids)

    tools.send_message = _track_sm
    ad2 = _make_bare_adapter(repo, seat="core-builder")
    ad2._run_preturn_hook = lambda *_a: {"outcome": "WORK", "turn_key": tkey, "raw_output": "WORK"}

    def _fake_outbox(*args):
        if args and args[0] == "--confirm":
            order_ps.append(f"confirm:{args[1]}")
            return {}
        return {"decision": "POST_SLOT", "to": "@gate-verifier", "message": full, "commit": sha}

    ad2._run_outbox_hook = _fake_outbox
    msg_in = _FakeMsg("m-ps-1", "lead-architect", "hi")
    with mock.patch.object(df_adapter.OpencodeAdapter, "on_turn", new=mock.AsyncMock(return_value=None)):
        asyncio.run(ad2.on_turn([msg_in], tools, None, None, None, is_session_bootstrap=False, room_id=UUID_ROOM))
    assert order_ps == ["ps:1/3", "ps:2/3", "ps:3/3", f"confirm:{sha}"]
    assert handoff.reassemble([x["content"] for x in tools.sent]) == full


# ---------------------------------------------------------------------------
# T11a-07 [U] R->G: Receiver buffers <M parts (no_reply, 0 preturn, 0 LLM); part M triggers 1 turn
# ---------------------------------------------------------------------------
def test_t11a_07_receiver_buffers_until_last_part_then_single_turn(tmp_path, monkeypatch):
    repo, state, cfg = _setup_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", UUID_ROOM)

    sha = "abcdef1234567890abcdef1234567890abcdef12"
    full = _make_45k_protocol_message(sha)
    parts = handoff.split_handoff_parts(full, turn_key="S1/WO-01/A1/BUILD", commit_sha=sha)
    assert len(parts) == 3

    ad = _make_bare_adapter(repo, seat="core-builder")
    preturn_bodies: list[str] = []
    ad._run_preturn_hook = lambda s, mid, body: (preturn_bodies.append(body), {"outcome": "NO_REPLY", "why": "done"})[1]
    llm_mock = mock.AsyncMock(return_value=None)
    tools = _FakeInnerTools()

    with mock.patch.object(df_adapter.OpencodeAdapter, "on_turn", new=llm_mock):
        asyncio.run(ad.on_turn([_FakeMsg("p1", "lead-architect", parts[0])], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        assert tools.no_replies == ["handoff_part_1_of_3"]
        assert preturn_bodies == [] and llm_mock.call_count == 0

        asyncio.run(ad.on_turn([_FakeMsg("p2", "lead-architect", parts[1])], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        assert tools.no_replies == ["handoff_part_1_of_3", "handoff_part_2_of_3"]
        assert preturn_bodies == [] and llm_mock.call_count == 0

        asyncio.run(ad.on_turn([_FakeMsg("p3", "lead-architect", parts[2])], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        assert len(preturn_bodies) == 1
        assert preturn_bodies[0] == full

    pdir = os.path.join(state, "inbox", "core-builder-parts")
    assert not os.path.isdir(pdir) or os.listdir(pdir) == []


# ---------------------------------------------------------------------------
# T11a-08 [U] R->G: Restart adapter after part 2/3 -> reassembled from 0600 disk buffer, then deleted
# ---------------------------------------------------------------------------
def test_t11a_08_restart_after_part_2_of_3_reassembles_from_disk_0600(tmp_path, monkeypatch):
    repo, state, cfg = _setup_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", UUID_ROOM)

    sha = "fedcba9876543210fedcba9876543210fedcba98"
    full = _make_45k_protocol_message(sha)
    parts = handoff.split_handoff_parts(full, turn_key="S1/WO-01/A1/BUILD", commit_sha=sha)
    assert len(parts) == 3

    ad1 = _make_bare_adapter(repo, seat="core-builder")
    ad1._run_preturn_hook = lambda *_a: pytest.fail("preturn must not run before all parts arrive")
    t1 = _FakeInnerTools()
    asyncio.run(ad1.on_turn([_FakeMsg("p1", "lead-architect", parts[0])], t1, None, None, None,
                            is_session_bootstrap=False, room_id=UUID_ROOM))
    asyncio.run(ad1.on_turn([_FakeMsg("p2", "lead-architect", parts[1])], t1, None, None, None,
                            is_session_bootstrap=False, room_id=UUID_ROOM))

    pdir = os.path.join(state, "inbox", "core-builder-parts")
    files = os.listdir(pdir)
    assert len(files) == 1
    buf_file = os.path.join(pdir, files[0])
    assert stat.S_IMODE(os.stat(buf_file).st_mode) == 0o600

    # Brand-new adapter instance simulates restart
    ad2 = _make_bare_adapter(repo, seat="core-builder")
    got_bodies: list[str] = []
    ad2._run_preturn_hook = lambda s, mid, body: (got_bodies.append(body), {"outcome": "NO_REPLY", "why": "ok"})[1]
    t2 = _FakeInnerTools()
    asyncio.run(ad2.on_turn([_FakeMsg("p3", "lead-architect", parts[2])], t2, None, None, None,
                            is_session_bootstrap=False, room_id=UUID_ROOM))
    assert got_bodies == [full]
    assert not os.path.exists(buf_file)


# ---------------------------------------------------------------------------
# T11a-09 [U] R->G: Orphan timeout (>120s) -> 1 turn + HANDOFF_PARTS_MISSING line + JSONL event
# ---------------------------------------------------------------------------
def test_t11a_09_orphan_timeout_fires_once_with_missing_line_and_jsonl(tmp_path, monkeypatch):
    repo, state, cfg = _setup_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", UUID_ROOM)

    sha = "0123456789abcdef0123456789abcdef01234567"
    full = _make_45k_protocol_message(sha)
    parts = handoff.split_handoff_parts(full, turn_key="S1/WO-01/A1/BUILD", commit_sha=sha)
    assert len(parts) == 3

    clock = {"t": 1000.0}
    ad = _make_bare_adapter(repo, seat="core-builder", now_fn=lambda: clock["t"])
    got_bodies: list[str] = []
    ad._run_preturn_hook = lambda s, mid, body: (got_bodies.append(body), {"outcome": "NO_REPLY", "why": "ok"})[1]
    tools = _FakeInnerTools()

    # Receive parts 1 and 3 (part 2 missing)
    asyncio.run(ad.on_turn([_FakeMsg("p1", "lead-architect", parts[0])], tools, None, None, None,
                           is_session_bootstrap=False, room_id=UUID_ROOM))
    asyncio.run(ad.on_turn([_FakeMsg("p3", "lead-architect", parts[2])], tools, None, None, None,
                           is_session_bootstrap=False, room_id=UUID_ROOM))
    assert got_bodies == []

    # Before timeout (t=1119s) -> nothing flushed
    clock["t"] = 1119.0
    assert asyncio.run(ad._check_orphan_handoff_parts(tools_override=tools)) == []
    assert got_bodies == []

    # Past 120s timeout (t=1121s) -> flushed ONCE with missing notice + JSONL
    clock["t"] = 1121.0
    flushed = asyncio.run(ad._check_orphan_handoff_parts(tools_override=tools))
    assert flushed == ["S1/WO-01/A1/BUILD"]
    assert len(got_bodies) == 1
    assert "[HANDOFF_PARTS_MISSING 2/3 KEY=S1/WO-01/A1/BUILD — full artifacts at COMMIT 0123456]" in got_bodies[0]
    assert handoff.parse_part(parts[0])["payload"] in got_bodies[0]
    assert handoff.parse_part(parts[2])["payload"] in got_bodies[0]

    # Second call -> 0 turns
    assert asyncio.run(ad._check_orphan_handoff_parts(tools_override=tools)) == []
    assert len(got_bodies) == 1

    jsonl_p = os.path.join(state, "logs", "events", "core-builder.jsonl")
    events = [json.loads(ln) for ln in open(jsonl_p, encoding="utf-8") if ln.strip()]
    assert any(e.get("event") == "handoff_parts_missing" for e in events), events


# ---------------------------------------------------------------------------
# T11a-10 [U] R->G: Interleaved unrelated message does not corrupt part buffer
# ---------------------------------------------------------------------------
def test_t11a_10_interleaved_message_does_not_corrupt_buffer(tmp_path, monkeypatch):
    repo, state, cfg = _setup_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", UUID_ROOM)

    sha = "11223344556677889900aabbccddeeff11223344"
    full = _make_45k_protocol_message(sha)
    parts = handoff.split_handoff_parts(full, turn_key="S1/WO-01/A1/BUILD", commit_sha=sha)

    ad = _make_bare_adapter(repo, seat="core-builder")
    got: list[str] = []
    ad._run_preturn_hook = lambda s, mid, body: (got.append(body), {"outcome": "NO_REPLY", "why": "ok"})[1]
    tools = _FakeInnerTools()

    asyncio.run(ad.on_turn([_FakeMsg("p1", "lead-architect", parts[0])], tools, None, None, None,
                           is_session_bootstrap=False, room_id=UUID_ROOM))
    asyncio.run(ad.on_turn([_FakeMsg("other", "human", "status check ping")], tools, None, None, None,
                           is_session_bootstrap=False, room_id=UUID_ROOM))
    assert got == ["status check ping"]
    asyncio.run(ad.on_turn([_FakeMsg("p2", "lead-architect", parts[1])], tools, None, None, None,
                           is_session_bootstrap=False, room_id=UUID_ROOM))
    asyncio.run(ad.on_turn([_FakeMsg("p3", "lead-architect", parts[2])], tools, None, None, None,
                           is_session_bootstrap=False, room_id=UUID_ROOM))
    assert got == ["status check ping", full]


# ---------------------------------------------------------------------------
# T11a-11 [U] R->G: A3-13 product failure canary omitted (only <ExcClass> on <nodeid>), defect kept
# ---------------------------------------------------------------------------
def test_t11a_11_a3_13_product_failure_canary_omitted_defect_kept():
    defects = [{
        "nodeid": "verification/stage-1/test_a.py::test_bad_sig",
        "exc_class": "TypeError",
        "message": "TypeError: _helper() takes 1 positional argument but 2 were given",
        "test_frames": ["verification/stage-1/test_a.py:42"],
    }]
    product_failures = [{
        "nodeid": "verification/stage-1/test_a.py::test_prod",
        "exc_class": "AssertionError",
        "message": "AssertionError: PROD_CANARY_SECRET_BODY_9911 != 200",
        "test_frames": ["verification/stage-1/test_a.py:99_CANARY_FRAME"],
    }]
    out = "\n".join(handoff.format_test_defect_handoff(defects, product_failures))
    assert "verification/stage-1/test_a.py:42" in out
    assert "_helper() takes 1 positional argument" in out
    assert "AssertionError on verification/stage-1/test_a.py::test_prod" in out
    assert "PROD_CANARY_SECRET_BODY_9911" not in out
    assert "99_CANARY_FRAME" not in out


# ---------------------------------------------------------------------------
# T11a-12 [U] R->G: bin/run matches expected_b3 on all 47 cases in bin_run_b3_cases.json
# ---------------------------------------------------------------------------
def test_t11a_12_bin_run_47_cases_match_expected_b3(monkeypatch):
    data = json.loads(open(os.path.join(FIXTURES_B3, "bin_run_b3_cases.json"), encoding="utf-8").read())
    assert len(data["cases"]) == 47
    mods = {}
    for c in data["cases"]:
        seat = c["seat"]
        if seat not in mods:
            monkeypatch.setenv("DF_SEAT", seat)
            monkeypatch.setenv("DF_REPO", REPO_ROOT)
            monkeypatch.setenv("DF_STATE", "/tmp/df-b3-test-state")
            monkeypatch.setenv("DF_CONFIG", os.path.join(REPO_ROOT, "host", "config.json"))
            loader = importlib.machinery.SourceFileLoader(f"bin_run_{seat}", os.path.join(REPO_ROOT, "bin", "run"))
            spec = importlib.util.spec_from_loader(f"bin_run_{seat}", loader)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mods[seat] = mod
        m = mods[seat]
        entry = m.allow_entry(None, c["cmd"])
        verdict = "ALLOW" if entry else ("DENY" if m.check_deny(None, c["cmd"]) else "ALLOW")
        assert verdict == c["expected_b3"], f"{c['id']} ({seat}): {c['cmd']!r} -> {verdict} != {c['expected_b3']}"


# ---------------------------------------------------------------------------
# T11a-13 [U] R->G: F8 under real seat-launch: exec -a bin/turn -> False; python3 bin/turn -> True
# ---------------------------------------------------------------------------
def test_t11a_13_f8_seatctx_rejects_exec_a_and_allows_real_python_turn(tmp_path):
    seat_launch = os.path.join(REPO_ROOT, "host", "seat-launch")
    fake_repo = tmp_path / "repo"
    (fake_repo / "bin").mkdir(parents=True)
    probe = tmp_path / "probe.py"
    probe.write_text(
        f"import sys; sys.path.insert(0, {os.path.join(REPO_ROOT, 'bin', 'lib')!r})\n"
        "from dfref import seatctx\n"
        "print('RESULT:', seatctx.has_trusted_tool_ancestor(('bin/turn',)))\n",
        encoding="utf-8",
    )
    fake_turn = fake_repo / "bin" / "turn"
    fake_turn.write_text(
        "#!/usr/bin/env python3\n"
        "import subprocess, sys\n"
        f"sys.exit(subprocess.call([sys.executable, {str(probe)!r}]))\n",
        encoding="utf-8",
    )
    os.chmod(fake_turn, 0o755)

    env = dict(os.environ)
    env["DF_REPO"] = str(fake_repo)
    env["DF_STATE"] = str(tmp_path / "st")
    env["DF_CONFIG"] = str(tmp_path / "cfg.json")
    env.pop("DF_SEAT", None)

    # (a) Spoofed argv[0] via `exec -a <repo>/bin/turn sh -c ...` MUST return False
    p_spoof = subprocess.run(
        [
            seat_launch, "--seat", "core-builder", "--",
            "bash", "-c", f'exec -a "{fake_turn}" /bin/sh -c \'python3 "{probe}"\'',
        ],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert p_spoof.returncode == 0, p_spoof.stdout + p_spoof.stderr
    assert "RESULT: False" in p_spoof.stdout, p_spoof.stdout

    # (b) Genuine Python ancestor executing <repo>/bin/turn MUST return True
    p_real = subprocess.run(
        [seat_launch, "--seat", "core-builder", "--", sys.executable, str(fake_turn)],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert p_real.returncode == 0, p_real.stdout + p_real.stderr
    assert "RESULT: True" in p_real.stdout, p_real.stdout


# ---------------------------------------------------------------------------
# T11a-14 [U] R->G: install.sh --harden --dry-run == harden_plan.json; non-root -> exit 2, 0 changes
# ---------------------------------------------------------------------------
def test_t11a_14_install_harden_dry_run_matches_plan_and_non_root_exit_2(tmp_path):
    from test_v134_host import _clean_repo

    plan = json.loads(open(os.path.join(FIXTURES_B3, "harden_plan.json"), encoding="utf-8").read())
    repo_ret = _clean_repo(tmp_path)
    repo = str(repo_ret[0] if isinstance(repo_ret, tuple) else repo_ret)
    target = tmp_path / "opt"
    target.mkdir()
    (target / "seats.env").write_text("DF_ROOM_ID=x\n", encoding="utf-8")
    (target / "seats.env").chmod(0o600)

    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    r_dry = subprocess.run(
        ["bash", os.path.join(repo, "host", "install.sh"), "--target", str(target), "--harden", "--dry-run"],
        cwd=repo, env=env, capture_output=True, text=True,
    )
    assert r_dry.returncode == 0, r_dry.stdout + r_dry.stderr
    assert "HARDEN_PLAN dir=. owner=root " in r_dry.stdout and "mode=1775" in r_dry.stdout
    for f644 in plan["root_files_0644"]:
        assert f"HARDEN_PLAN file={f644} owner=root group=root mode=0644" in r_dry.stdout, f644
    for f755 in plan["root_files_0755"]:
        assert f"HARDEN_PLAN file={f755} owner=root group=root mode=0755" in r_dry.stdout, f755
    assert "HARDEN_PLAN seat_owned=seats.env mode=0600" in r_dry.stdout
    assert "HARDEN_PLAN seat_owned=run/ mode=0755" in r_dry.stdout
    assert "HARDEN_PLAN seat_owned=backup/ unchanged" in r_dry.stdout

    def _tree_hash(d):
        items = []
        for root_d, dirs, files in os.walk(d):
            dirs.sort()
            for fn in sorted(files):
                fp = os.path.join(root_d, fn)
                items.append((os.path.relpath(fp, d), hashlib.sha256(open(fp, "rb").read()).hexdigest()))
        return items

    before = _tree_hash(target)
    r_nr = subprocess.run(
        ["bash", os.path.join(repo, "host", "install.sh"), "--target", str(target), "--harden"],
        cwd=repo, env=env, capture_output=True, text=True,
    )
    assert r_nr.returncode == 2, f"expected exit 2 for non-root --harden, got {r_nr.returncode}: {r_nr.stdout + r_nr.stderr}"
    assert "sudo" in (r_nr.stdout + r_nr.stderr).lower()
    assert _tree_hash(target) == before


# ---------------------------------------------------------------------------
# T11a-15 [U] G->G: install.sh without --harden preserves file set, modes, and ownership
# ---------------------------------------------------------------------------
def test_t11a_15_install_without_harden_flag_unchanged_guard(tmp_path):
    from test_v134_host import _clean_repo

    repo_ret = _clean_repo(tmp_path)
    repo = str(repo_ret[0] if isinstance(repo_ret, tuple) else repo_ret)
    target = tmp_path / "opt"
    target.mkdir()
    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    r = subprocess.run(
        ["bash", os.path.join(repo, "host", "install.sh"), "--target", str(target)],
        cwd=repo, env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    expected_755 = {"factory-ctl", "seat-launch"}
    expected_644 = {
        "profile.json", "config.json", "manifest.sha256",
        "opencode-lead-architect.json", "opencode-core-builder.json",
        "opencode-gate-verifier.json", "opencode-craft-reviewer.json",
    }
    uid = os.getuid()
    for fn in expected_755:
        st = os.stat(target / fn)
        assert st.st_uid == uid and stat.S_IMODE(st.st_mode) == 0o755
    for fn in expected_644:
        st = os.stat(target / fn)
        assert st.st_uid == uid and stat.S_IMODE(st.st_mode) == 0o644


# ---------------------------------------------------------------------------
# T11a-16 [U] R->G: doctor warns when host directory is writable by seat UID without sticky bit
# ---------------------------------------------------------------------------
def test_t11a_16_doctor_warns_writable_host_dir_without_sticky(tmp_path):
    from test_v136_b2_t6 import _make_stub_host_env

    h = _make_stub_host_env(tmp_path)
    env = dict(os.environ)
    env.pop("DF_SEAT", None)
    env.update({
        "DF_HOST_DIR": str(h["host_dir"]),
        "DF_STATE_DIR": str(h["state_dir"]),
        "PATH": f"{h['fake_bin']}:{env.get('PATH', '')}",
    })
    r = subprocess.run(["bash", h["fctl"], "doctor", "--skip-seats", h["repo"]], env=env, capture_output=True, text=True)
    assert f"[WARN] host directory {h['host_dir']}" in r.stdout, r.stdout + r.stderr


# ---------------------------------------------------------------------------
# T11a-17 [U] R->G: bin/run denies cat ADR-010-V136-CHAMPIONSHIP.md for all 4 seats
# ---------------------------------------------------------------------------
def test_t11a_17_bin_run_denies_adr_010_for_all_four_seats(monkeypatch):
    for seat in ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer"):
        monkeypatch.setenv("DF_SEAT", seat)
        monkeypatch.setenv("DF_REPO", REPO_ROOT)
        monkeypatch.setenv("DF_STATE", "/tmp/df-b3-test-state")
        monkeypatch.setenv("DF_CONFIG", os.path.join(REPO_ROOT, "host", "config.json"))
        loader = importlib.machinery.SourceFileLoader(f"bin_run_adr_{seat}", os.path.join(REPO_ROOT, "bin", "run"))
        spec = importlib.util.spec_from_loader(f"bin_run_adr_{seat}", loader)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        why = mod.check_deny(None, "cat ADR-010-V136-CHAMPIONSHIP.md")
        assert why is not None, f"{seat} was not denied ADR-010-V136-CHAMPIONSHIP.md"


# ---------------------------------------------------------------------------
# T11a-18 [U] R->G (Addendum 22-A NB-2): mention-prefixed parts (@owner/seat, @[[uuid]])
# ---------------------------------------------------------------------------
def test_t11a_18_parse_part_and_buffer_strip_leading_mentions(tmp_path, monkeypatch):
    repo, state, cfg = _setup_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", UUID_ROOM)

    sha = "11223344556677889900aabbccddeeff11223344"
    full = _make_45k_protocol_message(sha)
    parts = handoff.split_handoff_parts(full, turn_key="S1/WO-01/A1/BUILD", commit_sha=sha)
    assert len(parts) == 3

    prefixed = [
        f"@owner/core-builder {parts[0]}",
        f"@[[550e8400-e29b-41d4-a716-446655440000]] {parts[1]}",
        f"@owner/core-builder @[[550e8400-e29b-41d4-a716-446655440000]]  {parts[2]}",
    ]

    # Direct parse_part + reassemble parity
    for idx, txt in enumerate(prefixed, 1):
        parsed = handoff.parse_part(txt)
        assert parsed is not None and parsed["i"] == idx and parsed["m"] == 3
    assert handoff.reassemble(prefixed) == full
    # Non-mention leading text must still be rejected
    assert handoff.parse_part(f"not-a-mention {parts[0]}") is None

    # Adapter receiver buffer with mention-prefixed deliveries
    ad = _make_bare_adapter(repo, seat="core-builder")
    preturn_bodies: list[str] = []
    ad._run_preturn_hook = lambda s, mid, body: (preturn_bodies.append(body), {"outcome": "NO_REPLY", "why": "done"})[1]
    tools = _FakeInnerTools()
    with mock.patch.object(df_adapter.OpencodeAdapter, "on_turn", new=mock.AsyncMock(return_value=None)):
        asyncio.run(ad.on_turn([_FakeMsg("mp1", "lead-architect", prefixed[0])], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        asyncio.run(ad.on_turn([_FakeMsg("mp2", "lead-architect", prefixed[1])], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        assert tools.no_replies == ["handoff_part_1_of_3", "handoff_part_2_of_3"]
        assert preturn_bodies == []

        # Exact duplicate with alternate mention prefix is tolerated without failing
        asyncio.run(ad.on_turn([_FakeMsg("mp2-dup", "lead-architect", f"@core-builder {parts[1]}")], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        assert preturn_bodies == []

        asyncio.run(ad.on_turn([_FakeMsg("mp3", "lead-architect", prefixed[2])], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        assert len(preturn_bodies) == 1
        assert preturn_bodies[0] == full


# ---------------------------------------------------------------------------
# T11a-19 [U] R->G (Addendum 22-A NB-1): reassembled full text reaches LLM _build_prompt_parts
# ---------------------------------------------------------------------------
def test_t11a_19_complete_reassembly_reaches_llm_prompt(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import band

    repo, state, cfg = _setup_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_ROOM_ID", UUID_ROOM)

    sha = "aabbccddeeff00112233445566778899aabbccdd"
    first_sentinel = "FIRST_HANDOFF_SENTINEL_BEGIN_001"
    last_sentinel = "LAST_HANDOFF_SENTINEL_END_999"
    full = _make_45k_protocol_message(sha)
    full = full.replace("== HANDOFF", f"== HANDOFF {first_sentinel}", 1) + f"\n{last_sentinel}"
    tkey = "S1/WO-01/A1/BUILD"
    parts = handoff.split_handoff_parts(full, turn_key=tkey, commit_sha=sha)
    assert len(parts) == 3

    def _pmsg(mid: str, content: str) -> band.PlatformMessage:
        return band.PlatformMessage(
            id=mid,
            room_id=UUID_ROOM,
            content=content,
            sender_id="sender-lead",
            sender_type="Agent",
            sender_name="lead-architect",
            message_type="Text",
            metadata={},
            created_at=datetime.now(timezone.utc),
        )

    ad = _make_bare_adapter(repo, seat="core-builder")
    ad._run_preturn_hook = lambda s, mid, body: {"outcome": "WORK", "turn_key": tkey, "raw_output": "OUTCOME: WORK"}
    ad._run_outbox_hook = lambda *_a, **_kw: {"decision": "SETTLE_NO_REPLY"}

    captured_prompts: list[str] = []

    async def _recording_super_on_turn(self_ad, messages, tools, history, participants_msg, contacts_msg, **kw):
        built = df_adapter.OpencodeAdapter._build_prompt_parts(
            self_ad, messages, participants_msg, contacts_msg
        )
        captured_prompts.append("\n".join(p.get("text", "") for p in built))

    tools = _FakeInnerTools()
    with mock.patch.object(df_adapter.OpencodeAdapter, "on_turn", new=_recording_super_on_turn):
        asyncio.run(ad.on_turn([_pmsg("llm-p1", f"@owner/core-builder {parts[0]}")], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        asyncio.run(ad.on_turn([_pmsg("llm-p2", f"@[[550e8400-e29b-41d4-a716-446655440000]] {parts[1]}")], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))
        assert captured_prompts == []

        asyncio.run(ad.on_turn([_pmsg("llm-p3", f"@owner/core-builder {parts[2]}")], tools, None, None, None,
                               is_session_bootstrap=False, room_id=UUID_ROOM))

    assert len(captured_prompts) == 1
    prompt_txt = captured_prompts[0]
    assert "STAGE: 1" in prompt_txt
    assert "WORK_ORDER_ID: WO-01" in prompt_txt
    assert "ACTION_REQUIRED: BUILD" in prompt_txt
    assert first_sentinel in prompt_txt
    assert last_sentinel in prompt_txt
    assert len(prompt_txt) >= len(full)
