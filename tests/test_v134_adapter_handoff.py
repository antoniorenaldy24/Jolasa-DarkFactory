"""Red-first adversarial tests for Batch 2 Commit 6 (A9 part 2):
ToolCallRecorder substitutes verbatim slot['message'] so 3,900-char bin/run
stdout truncation never strips the full == HANDOFF == body sent to BAND.
"""
import asyncio
import os
import sys

import pytest
from band.core.exceptions import BandToolError

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import outbox  # noqa: E402
from dfturn.adapter import ToolCallRecorder  # noqa: E402
from dfturn.protocol import format_message, parse_header  # noqa: E402


class RecordingInnerTools:
    def __init__(self):
        self.sent = []
        self.exec_calls = []
        self.exec_structured_calls = []

    async def send_message(self, content: str, mentions=None, *, attachment_ids=None):
        self.sent.append((content, mentions, attachment_ids))
        return {"ok": True}

    async def execute_tool_call(self, name, arguments, *args, **kwargs):
        self.exec_calls.append((name, dict(arguments)))
        return {"ok": True}

    async def execute_tool_call_structured(self, name, arguments, *args, **kwargs):
        self.exec_structured_calls.append((name, dict(arguments)))
        return {"ok": True}


def _make_10k_message(sha: str, action: str = "BUILD", to: str = "@core-builder") -> str:
    base = format_message(
        to=to,
        stage=1,
        wo="WO-01",
        attempt=1,
        commit_sha=sha,
        artifacts="plan/stage-1/ledger.md, plan/stage-1/wo.md",
        action=action,
        reason="NONE",
        summary_lines=["Dispatch WO-01"],
    )
    body_lines = ["== HANDOFF BUILD S1/WO-01 =="]
    for i in range(1, 140):
        body_lines.append(f"  REQ-{i:03d} | NEW | Detailed observable requirement number {i:03d} | check {i:03d}")
    full = base + "\n\n" + "\n".join(body_lines)
    assert len(full) > 10000
    assert parse_header(full) is not None
    return full


def test_tool_call_recorder_delivers_verbatim_10k_handoff_on_all_three_send_paths(tmp_path, monkeypatch):
    state = str(tmp_path / "state")
    os.makedirs(os.path.join(state, "outbox"), exist_ok=True)
    monkeypatch.setenv("DF_STATE", state)

    sha = "a" * 40
    turn_key = "S1/TESTS/A1/TESTS_READY"
    full_msg = _make_10k_message(sha)
    # Simulate bin/run:207 truncating bin/turn commit stdout at ~3,900 chars
    truncated_echo = full_msg[:3850] + "\n...[truncated; full output in /tmp/run.log]"
    assert len(truncated_echo) < 4000
    assert parse_header(truncated_echo) is not None

    outbox.set_slot("lead-architect", turn_key, "SEND", to="@core-builder", message=full_msg, commit=sha)

    # Path 1: direct send_message()
    inner1 = RecordingInnerTools()
    rec1 = ToolCallRecorder(inner1, seat="lead-architect", turn_key=turn_key)
    asyncio.run(rec1.send_message(truncated_echo, ["@core-builder"]))
    assert len(inner1.sent) == 1
    assert inner1.sent[0][0] == full_msg
    assert len(inner1.sent[0][0]) > 10000
    assert rec1.calls[0]["args"]["content"] == full_msg
    assert rec1.settled is True

    # Path 2: execute_tool_call() with 'content' key (does not mutate caller dict)
    inner2 = RecordingInnerTools()
    rec2 = ToolCallRecorder(inner2, seat="lead-architect", turn_key=turn_key)
    orig_args = {"content": truncated_echo, "mentions": ["@core-builder"]}
    asyncio.run(rec2.execute_tool_call("band_send_message", orig_args))
    assert inner2.exec_calls[0][1]["content"] == full_msg
    assert rec2.calls[0]["args"]["content"] == full_msg
    assert orig_args["content"] == truncated_echo  # caller dict untouched

    # Path 3: execute_tool_call_structured() with 'message' key
    inner3 = RecordingInnerTools()
    rec3 = ToolCallRecorder(inner3, seat="lead-architect", turn_key=turn_key)
    orig_args3 = {"message": truncated_echo, "mentions": ["@core-builder"]}
    asyncio.run(rec3.execute_tool_call_structured("mcp_band_send_message", orig_args3))
    assert inner3.exec_structured_calls[0][1]["message"] == full_msg
    assert rec3.calls[0]["args"]["content"] == full_msg
    assert orig_args3["message"] == truncated_echo


def test_tool_call_recorder_still_rejects_forged_sha_action_mentions_and_double_send(tmp_path, monkeypatch):
    state = str(tmp_path / "state")
    os.makedirs(os.path.join(state, "outbox"), exist_ok=True)
    monkeypatch.setenv("DF_STATE", state)

    sha = "b" * 40
    wrong_sha = "c" * 40
    turn_key = "S1/WO-01/A1/VERIFY"
    full_msg = _make_10k_message(sha, action="BUILD")
    outbox.set_slot("lead-architect", turn_key, "SEND", to="@core-builder", message=full_msg, commit=sha)

    inner = RecordingInnerTools()
    rec = ToolCallRecorder(inner, seat="lead-architect", turn_key=turn_key, max_guard_rejections=10)

    # Wrong commit_sha
    bad_sha_msg = full_msg[:300].replace(sha, wrong_sha)
    with pytest.raises(BandToolError):
        asyncio.run(rec.send_message(bad_sha_msg, ["@core-builder"]))

    # Wrong action
    bad_act_msg = full_msg[:300].replace("ACTION_REQUIRED: BUILD", "ACTION_REQUIRED: STAGE_DONE")
    with pytest.raises(BandToolError):
        asyncio.run(rec.execute_tool_call("band_send_message", {"content": bad_act_msg, "mentions": ["@core-builder"]}))

    # Extra mention
    with pytest.raises(BandToolError):
        asyncio.run(rec.execute_tool_call_structured(
            "band_send_message",
            {"content": full_msg[:300], "mentions": ["@core-builder", "@gate-verifier"]},
        ))

    assert len(inner.sent) == 0
    assert len(inner.exec_calls) == 0
    assert len(inner.exec_structured_calls) == 0

    # Valid send settles the turn
    asyncio.run(rec.send_message(full_msg[:400], ["@core-builder"]))
    assert len(inner.sent) == 1
    assert inner.sent[0][0] == full_msg

    # Double send still raises BandToolError
    with pytest.raises(BandToolError):
        asyncio.run(rec.send_message(full_msg[:400], ["@core-builder"]))
    assert len(inner.sent) == 1


def test_tool_call_recorder_survives_real_bin_run_900_2900_midline_header_cut(tmp_path, monkeypatch):
    """MODERATE-2: bin/run truncates as head[:900] + '\\n…[N chars cut]…\\n' + tail[-2900:].
    Even when tail[-2900:] slices right after '| ' in '| STAGE: 99', ToolCallRecorder must
    accept the intact head header and deliver the full verbatim slot['message'].
    """
    state = str(tmp_path / "state")
    os.makedirs(os.path.join(state, "outbox"), exist_ok=True)
    monkeypatch.setenv("DF_STATE", state)

    sha = "d" * 40
    turn_key = "S1/WO-01/A1/BUILD"
    base = format_message(
        to="@core-builder",
        stage=1,
        wo="WO-01",
        attempt=1,
        commit_sha=sha,
        artifacts="plan/stage-1/ledger.md",
        action="BUILD",
        reason="NONE",
        summary_lines=["Dispatch WO-01"],
    )
    # Place escaped `| STAGE: 99` so tail[-2900:] starts right at `\nSTAGE: 99\n`
    tail_pad = "B" * 2888
    mid_pad = "A" * 6000
    # Construct proper escaped line where `| ` precedes `STAGE: 99` on the same line
    full_msg = f"{base}\n\n== HANDOFF BUILD S1/WO-01 ==\n{mid_pad}\n| STAGE: 99\n{tail_pad}"
    assert parse_header(full_msg) is not None
    # Exact bin/run:482 truncation formula
    truncated = full_msg[:900] + f"\n…[{len(full_msg) - 3800} chars cut]…\n" + full_msg[-2900:]
    # Adjust padding so full_msg[-2900:] starts right on "STAGE: 99"
    idx_stage = full_msg.index("STAGE: 99")
    delta = (len(full_msg) - 2900) - idx_stage
    if delta < 0:
        full_msg = full_msg + ("C" * (-delta))
    elif delta > 0:
        full_msg = full_msg[:-delta]
    assert full_msg[-2900:].startswith("STAGE: 99")
    truncated = full_msg[:900] + f"\n…[{len(full_msg) - 3800} chars cut]…\n" + full_msg[-2900:]
    # Raw parse_header fails on this mid-line cut, proving we exercise the MODERATE-2 path!
    assert parse_header(truncated) is None

    outbox.set_slot("lead-architect", turn_key, "SEND", to="@core-builder", message=full_msg, commit=sha)
    inner = RecordingInnerTools()
    rec = ToolCallRecorder(inner, seat="lead-architect", turn_key=turn_key)
    asyncio.run(rec.send_message(truncated, ["@core-builder"]))
    assert inner.sent[0][0] == full_msg

    # Forged SHA in truncated head is STILL rejected
    forged = truncated.replace(sha, "e" * 40)
    inner2 = RecordingInnerTools()
    rec2 = ToolCallRecorder(inner2, seat="lead-architect", turn_key=turn_key)
    with pytest.raises(BandToolError):
        asyncio.run(rec2.send_message(forged, ["@core-builder"]))
