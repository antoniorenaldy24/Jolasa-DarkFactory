import asyncio
import base64
import copy
import dataclasses
import datetime
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence

import band
from band.adapters.opencode.adapter import OpencodeAdapter
from band.adapters.opencode.config import OpencodeAdapterConfig
from band.integrations.opencode.client import HttpOpencodeClient
from band.core.exceptions import BandToolError
from band.runtime.formatters import SENDER_METADATA_INSTRUCTION
from band.runtime.prompts import render_system_prompt
from band.runtime.tools import CHAT_ID_FIELD_NAME
from band_rest.client import RestClient
from band_rest.types.chat_event_request import ChatEventRequest
from band_rest.types.chat_message_request import ChatMessageRequest
from band_rest.types.chat_message_request_mentions_item import (
    ChatMessageRequestMentionsItem,
)

from dfref import outbox
try:
    from dfref import seatctx
except ImportError:
    import importlib.util as _ilu
    if "dfref.seatctx" in sys.modules:
        seatctx = sys.modules["dfref.seatctx"]
    else:
        _sc_p = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dfref", "seatctx.py"))
        _sc_s = _ilu.spec_from_file_location("dfref.seatctx", _sc_p)
        seatctx = _ilu.module_from_spec(_sc_s)
        sys.modules["dfref.seatctx"] = seatctx
        _sc_s.loader.exec_module(seatctx)
from dfref.atomic import read_json, write_json
from dfref.paths import SEATS, state_dir
from dfturn import engine as df_engine
from dfturn import handoff as df_handoff
from dfturn import releasegate as df_releasegate
from dfturn import errors
from dfturn import protocol as df_protocol
from dfturn import specfile as df_specfile, secretscan
from dfturn.protocol import load_handle_map, matches_slot, resolve_band_handle

_DEFAULT_HANDOFF_PART_TIMEOUT_S = 120.0
_MAX_EVENT_CHARS = 16000
_ADAPTER_JSONL_EVENTS = frozenset({"notice_error", "post_no_target"})


def _split_for_send(message: str, *, turn_key: str = "", commit_sha: str = "") -> list[str]:
    """Deterministically derive 1..M BAND parts from a full handoff message (K11a.2)."""
    if len(message) <= df_handoff.MAX_PART_CHARS:
        return [message]
    hdr = df_protocol.parse_header(message)
    raw_key = (turn_key or "").strip()
    if not raw_key and hdr:
        raw_key = str(hdr.get("key") or "")
    tk = re.sub(r"\s+", "_", raw_key)[:120] or "HANDOFF"
    raw_sha = (commit_sha or "").strip().lower()
    if len(re.sub(r"[^0-9a-f]", "", raw_sha)) < 7 and hdr:
        raw_sha = str(hdr.get("commit_sha") or "").strip().lower()
    hex_only = re.sub(r"[^0-9a-f]", "", raw_sha)
    sha7 = (hex_only + "0000000")[:7]
    return df_handoff.split_handoff_parts(message, turn_key=tk, commit_sha=sha7)

DENIED_TOOL_FRAGMENTS = (
    "create_chatroom",
    "store_memory",
    "get_memory",
    "list_memories",
    "archive_memory",
    "supersede_memory",
    "list_room_files",
    "read_room_file",
    "send_room_file",
    "add_participant",
    "remove_participant",
    "lookup_peers",
)

MCP_DENIED_TOOL_FRAGMENTS = DENIED_TOOL_FRAGMENTS + (
    "send_event",
    "get_participants",
)


def reverse_seat_from_sender(
    sender_type: str,
    sender_name: str | None,
    sender_id: str,
    metadata: dict[str, Any] | None,
    handle_map: dict[str, str],
) -> str:
    meta = metadata or {}
    meta_handle = str(meta.get("sender_handle") or meta.get("handle") or "").strip().lstrip("@")
    if sender_type == "User":
        val = meta_handle or (sender_name or "").strip().lstrip("@") or sender_id
        mapped = handle_map.get(val.lower())
        return f"@{mapped or val}"
    candidates = [
        meta_handle.lower(),
        (sender_name or "").strip().lstrip("@").lower(),
        sender_id.strip().lower(),
    ]
    for seat, mapped in handle_map.items():
        m_low = mapped.lower()
        slug = m_low.rsplit("/", 1)[-1]
        for c in candidates:
            if not c:
                continue
            if c == seat or c == m_low or c == slug or c.endswith("/" + seat) or c.endswith("/" + slug):
                return f"@{seat}"
    for seat in SEATS:
        for c in candidates:
            if c == seat or c.endswith("/" + seat) or c.replace(" ", "-") == seat:
                return f"@{seat}"
    val = meta_handle or (sender_name or "").strip().lstrip("@") or sender_id
    return f"@{val}"


def resolve_agent_id(rest_url: str, api_key: str) -> str:
    env_id = os.environ.get("BAND_AGENT_ID", "").strip()
    if env_id:
        return env_id
    client = RestClient(base_url=rest_url, api_key=api_key)
    resp = client.agent_api_identity.get_agent_me()
    data = getattr(resp, "data", resp)
    agent_id = getattr(data, "id", None) or getattr(data, "agent_id", None)
    if not agent_id:
        raise RuntimeError(f"Unable to resolve agent_id from {resp!r}")
    return str(agent_id)


def opencode_auth_header(password: str | None = None) -> str | None:
    """V1.3.6 B2 T8 (A2-8.6): Basic auth header for OpenCode server when password is set."""
    pw = os.environ.get("OPENCODE_SERVER_PASSWORD", "") if password is None else password
    if not pw:
        return None
    tok = base64.b64encode(f"opencode:{pw}".encode("utf-8")).decode("ascii")
    return f"Basic {tok}"


def build_opencode_client(
    config: OpencodeAdapterConfig,
    *,
    password: str | None = None,
    transport: Any = None,
) -> HttpOpencodeClient:
    """Create HttpOpencodeClient with optional Basic auth header applied to REST and SSE /event."""
    client = HttpOpencodeClient(
        base_url=config.base_url,
        directory=config.directory,
        workspace=getattr(config, "workspace", None),
        timeout_s=config.turn_timeout_s,
        transport=transport,
    )
    hdr = opencode_auth_header(password)
    if hdr:
        client._client.headers["Authorization"] = hdr
    return client


def _normalize_mentions(mentions: Any) -> list[str]:
    out: list[str] = []
    if not mentions:
        return out
    for item in mentions:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            val = item.get("handle") or item.get("name") or item.get("id")
            if val:
                out.append(str(val))
    return out


_TRANSIENT_BACKOFF_S = (5.0, 10.0, 20.0, 40.0, 80.0, 120.0)
_TRANSIENT_TOTAL_CAP_S = 900.0
_PAUSE_PROBE_INTERVAL_S = 60.0
_DEFAULT_PAUSE_MAX_S = 14400.0
_DEFAULT_MIN_BUDGET_USD = 30.0


def _error_to_dict(err: Any) -> dict[str, Any] | None:
    if err is None:
        return None
    if isinstance(err, dict):
        return dict(err)
    if hasattr(err, "model_dump"):
        try:
            dumped = err.model_dump()
            if isinstance(dumped, dict):
                return dumped
        except Exception:
            pass
    name = getattr(err, "name", None) or type(err).__name__
    raw_data = getattr(err, "data", None)
    if isinstance(raw_data, dict):
        data = dict(raw_data)
    elif raw_data is not None and hasattr(raw_data, "model_dump"):
        try:
            data = raw_data.model_dump()
        except Exception:
            data = {"message": str(raw_data)}
    elif raw_data is not None:
        data = {"message": str(raw_data)}
    else:
        data = {"message": str(err)}
    return {"name": str(name), "data": data}


def _failure_text(failure: Any) -> str:
    if failure is None:
        return ""
    for attr in ("message", "detail", "reason"):
        v = getattr(failure, attr, None)
        if v:
            return str(v)
    return str(failure)


def _with_content(msg: Any, content: str) -> Any:
    """Return a shallow copy of msg with content replaced (Addendum 22-A NB-1)."""
    if dataclasses.is_dataclass(msg):
        return dataclasses.replace(msg, content=content)
    dup = copy.copy(msg)
    setattr(dup, "content", content)
    return dup


def _ts_to_epoch(val: Any, default: float) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, str) and val.strip():
        s = val.strip()
        try:
            return float(s)
        except ValueError:
            pass
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt.timestamp()
        except ValueError:
            pass
    return default


class _FallbackInternalTools:
    def __init__(self, adapter: "DarkFactoryAdapter", room_id: str) -> None:
        self._adapter = adapter
        self._room_id = room_id

    async def send_message(
        self,
        content: str,
        mentions: Any = None,
        *,
        attachment_ids: list[str] | None = None,
    ) -> Any:
        norm = _normalize_mentions(mentions)
        target = norm[0] if norm else ""
        await self._adapter._post_unsolicited(self._room_id, target, content)
        return {"ok": True}

    async def no_reply(self, reason: str | None = None) -> dict[str, str]:
        return {"status": "no_reply"}

    async def send_failure(self, failure: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        # A2-5.4: never post raw provider error text or URLs into the room.
        self._adapter._log_jsonl(
            "provider_error",
            self._adapter._active_turn_key or "",
            cls="MODEL_ERROR",
            subtype="send_failure_suppressed",
            message=_failure_text(failure),
        )
        return {"suppressed": True}


class ToolCallRecorder:
    def __init__(
        self,
        inner: Any,
        *,
        seat: str | None = None,
        turn_key: str | None = None,
        max_guard_rejections: int = 4,
        on_abort: Any = None,
        on_failure: Any = None,
    ) -> None:
        self._inner = inner
        self._seat = seat
        self._turn_key = turn_key
        self._max_guard_rejections = max_guard_rejections
        self._on_abort = on_abort
        self._on_failure = on_failure
        self.calls: list[dict[str, Any]] = []
        self.settled: bool = False
        self.guard_rejections: int = 0
        self.suppressed_failures: list[str] = []

    async def send_failure(self, failure: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        # A2-5.4: never forward provider failure text/URLs to BAND room.
        text = _failure_text(failure)
        self.suppressed_failures.append(text)
        if self._on_failure is not None:
            self._on_failure(text)
        elif self._seat:
            errors.log_event(
                self._seat,
                "provider_error",
                self._turn_key or "",
                cls="MODEL_ERROR",
                subtype="send_failure_suppressed",
                message=text,
            )
        return {"suppressed": True}

    def _reject_guard(self, message: str) -> None:
        self.guard_rejections += 1
        if self._max_guard_rejections > 0 and self.guard_rejections >= self._max_guard_rejections and self._on_abort:
            self._on_abort(f"max_guard_rejections ({self._max_guard_rejections})")
        raise BandToolError(message)

    def __getattr__(self, name: str) -> Any:
        if any(frag in name for frag in DENIED_TOOL_FRAGMENTS):
            async def _denied(*_args: Any, **_kwargs: Any) -> Any:
                raise PermissionError(f"Tool {name} is denied by Dark Factory policy")
            return _denied
        return getattr(self._inner, name)

    def _guard_send_message(self, content: str, norm_mentions: list[str]) -> dict[str, Any] | None:
        if not self._seat or not self._turn_key:
            return None
        if self.settled:
            self._reject_guard(
                "Turn is already settled for this cycle. Do not send another message; "
                "stop calling tools and end this turn with a brief plain-text confirmation (e.g. 'Done.')."
            )
        slot = outbox.get_slot(self._seat)
        if not slot or slot.get("key") != self._turn_key or slot.get("mode") != "SEND":
            self._reject_guard(
                "Cannot send a message yet: no committed SEND slot exists for this turn (slot is WORK_PENDING). "
                "Finish your task and run `bin/run commit -- bin/turn commit ...` first, then send its exact MESSAGE verbatim."
            )
        if len(norm_mentions) > 1:
            want = resolve_band_handle(slot.get("to") or "", load_handle_map())
            self._reject_guard(
                f"Protocol requires exactly one mention (@{want}). Remove extra mentions and resend the exact MESSAGE verbatim."
            )
        hmap = load_handle_map()
        if not matches_slot(slot, content, norm_mentions, hmap):
            want = resolve_band_handle(slot.get("to") or "", hmap)
            self._reject_guard(
                f"Message does not match the committed outbox slot for {self._turn_key}. "
                f"Mention ONLY @{want} and pass the exact MESSAGE printed by `bin/turn commit` verbatim."
            )
        return slot

    @staticmethod
    def _verbatim_arguments(arguments: dict[str, Any], slot: dict[str, Any] | None) -> dict[str, Any]:
        """Substitute verbatim slot['message'] so 3,900-char bin/run stdout truncation never drops handoffs."""
        if not slot or not slot.get("message"):
            return arguments
        out = dict(arguments)
        if "content" in out or "message" not in out:
            out["content"] = slot["message"]
        else:
            out["message"] = slot["message"]
        return out

    def _guard_no_reply(self) -> None:
        if not self._seat or not self._turn_key:
            return
        if self.settled:
            self._reject_guard(
                "Turn is already settled. Stop calling tools and finish this turn with a brief plain-text confirmation."
            )
        defer_path = os.path.join(state_dir(), "defer", f"{self._seat}.json")
        if os.path.exists(defer_path):
            return
        slot = outbox.get_slot(self._seat)
        if not slot or slot.get("key") != self._turn_key:
            return
        mode = slot.get("mode")
        if mode == "WORK_PENDING":
            self._reject_guard(
                "Cannot call no_reply while turn is WORK_PENDING (and no job is deferred). "
                "Complete your task and run `bin/run commit -- bin/turn commit ...` first."
            )
        if mode == "SEND":
            want = resolve_band_handle(slot.get("to") or "", load_handle_map())
            self._reject_guard(
                f"Cannot call no_reply: a committed SEND slot is ready. "
                f"Call band_send_message mentioning ONLY @{want} with the exact MESSAGE from `bin/turn commit`."
            )

    def _record_if_settlement(self, name: str, arguments: dict[str, Any]) -> None:
        if name in ("band_send_message", "send_message") or name.endswith("_band_send_message"):
            self.calls.append({
                "name": "band_send_message",
                "args": {
                    "content": arguments.get("content") or arguments.get("message") or "",
                    "mentions": _normalize_mentions(arguments.get("mentions")),
                },
            })
            self.settled = True
        elif name in ("band_no_reply", "no_reply") or name.endswith("_band_no_reply"):
            self.calls.append({"name": "band_no_reply", "args": {"reason": arguments.get("reason")}})
            self.settled = True

    async def send_message(
        self,
        content: str,
        mentions: Any = None,
        *,
        attachment_ids: list[str] | None = None,
    ) -> Any:
        norm = _normalize_mentions(mentions)
        slot = self._guard_send_message(content, norm)
        out_content = slot["message"] if (slot and slot.get("message")) else content
        parts = _split_for_send(
            out_content,
            turn_key=str((slot.get("key") if slot else self._turn_key) or ""),
            commit_sha=str((slot.get("commit") if slot else "") or ""),
        )
        res = None
        for idx, part in enumerate(parts):
            aids = attachment_ids if idx == 0 else None
            res = await self._inner.send_message(part, mentions, attachment_ids=aids)
        self.calls.append({
            "name": "band_send_message",
            "args": {"content": out_content, "mentions": norm},
        })
        self.settled = True
        return res

    async def no_reply(self, reason: str | None = None) -> dict[str, str]:
        self._guard_no_reply()
        res = await self._inner.no_reply(reason)
        self.calls.append({"name": "band_no_reply", "args": {"reason": reason}})
        self.settled = True
        return res

    @staticmethod
    def _part_arguments(call_args: dict[str, Any], part: str) -> dict[str, Any]:
        out = dict(call_args)
        if "content" in out or "message" not in out:
            out["content"] = part
        else:
            out["message"] = part
        return out

    async def execute_tool_call(self, name: str, arguments: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if name == "send_failure" or name.endswith("_send_failure"):
            return await self.send_failure(arguments.get("message") or arguments.get("failure") or arguments)
        if any(frag in name for frag in MCP_DENIED_TOOL_FRAGMENTS):
            raise PermissionError(f"Tool {name} is denied by Dark Factory policy")
        call_args = arguments
        slot = None
        is_send = name in ("band_send_message", "send_message") or name.endswith("_band_send_message")
        if is_send:
            content = arguments.get("content") or arguments.get("message") or ""
            slot = self._guard_send_message(content, _normalize_mentions(arguments.get("mentions")))
            call_args = self._verbatim_arguments(arguments, slot)
        elif name in ("band_no_reply", "no_reply") or name.endswith("_band_no_reply"):
            self._guard_no_reply()
        if is_send:
            full_msg = call_args.get("content") or call_args.get("message") or ""
            parts = _split_for_send(
                full_msg,
                turn_key=str((slot.get("key") if slot else self._turn_key) or ""),
                commit_sha=str((slot.get("commit") if slot else "") or ""),
            )
            res = None
            for part in parts:
                res = await self._inner.execute_tool_call(name, self._part_arguments(call_args, part), *args, **kwargs)
        else:
            res = await self._inner.execute_tool_call(name, call_args, *args, **kwargs)
        self._record_if_settlement(name, call_args)
        return res

    async def execute_tool_call_structured(self, name: str, arguments: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if name == "send_failure" or name.endswith("_send_failure"):
            return await self.send_failure(arguments.get("message") or arguments.get("failure") or arguments)
        if any(frag in name for frag in MCP_DENIED_TOOL_FRAGMENTS):
            raise PermissionError(f"Tool {name} is denied by Dark Factory policy")
        call_args = arguments
        slot = None
        is_send = name in ("band_send_message", "send_message") or name.endswith("_band_send_message")
        if is_send:
            content = arguments.get("content") or arguments.get("message") or ""
            slot = self._guard_send_message(content, _normalize_mentions(arguments.get("mentions")))
            call_args = self._verbatim_arguments(arguments, slot)
        elif name in ("band_no_reply", "no_reply") or name.endswith("_band_no_reply"):
            self._guard_no_reply()
        if is_send:
            full_msg = call_args.get("content") or call_args.get("message") or ""
            parts = _split_for_send(
                full_msg,
                turn_key=str((slot.get("key") if slot else self._turn_key) or ""),
                commit_sha=str((slot.get("commit") if slot else "") or ""),
            )
            res = None
            for part in parts:
                res = await self._inner.execute_tool_call_structured(name, self._part_arguments(call_args, part), *args, **kwargs)
        else:
            res = await self._inner.execute_tool_call_structured(name, call_args, *args, **kwargs)
        self._record_if_settlement(name, call_args)
        return res


class DarkFactoryAdapter(OpencodeAdapter):
    def __init__(
        self,
        *,
        seat: str,
        repo: str,
        opencode_url: str = "http://127.0.0.1:4096",
        provider_id: str | None = None,
        model_id: str | None = None,
        turn_timeout_s: float = 1200.0,
        skip_preflight: bool = False,
        opencode_password: str | None = None,
        opencode_transport: Any = None,
        sleep_fn: Any = None,
        now_fn: Any = None,
        rand_fn: Any = None,
        jsonl_max_bytes: int = errors.DEFAULT_JSONL_MAX_BYTES,
        budget_reader: Any = None,
    ) -> None:
        mandate_path = Path(repo) / "mandates" / f"{seat}.md"
        mandate_text = mandate_path.read_text(encoding="utf-8") if mandate_path.is_file() else ""
        cfg = OpencodeAdapterConfig(
            base_url=opencode_url,
            directory=repo,
            provider_id=provider_id,
            model_id=model_id,
            custom_section=mandate_text,
            include_base_instructions=False,
            fallback_send_agent_text=False,
            turn_timeout_s=turn_timeout_s,
            approval_mode="auto_accept",
            question_mode="auto_reject",
        )
        super().__init__(config=cfg)
        self._seat = seat
        self._repo = repo
        self._skip_preflight = skip_preflight
        self._opencode_password = opencode_password
        self._opencode_transport = opencode_transport
        self._rest = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._poller_task: asyncio.Task[None] | None = None
        self._cached_participants: dict[str, list[dict[str, Any]]] = {}
        self._cached_agent_id: str | None = os.environ.get("BAND_AGENT_ID", "").strip() or None
        self._turn_lock = asyncio.Lock()
        self._active_preturn_output: str | None = None
        self._active_turn_key: str | None = None
        self._active_reinject_nudge: str | None = None
        self._session_turn_keys: dict[str, str] = {}
        self._seen_session_msg_ids: dict[str, set[str]] = {}
        self._force_fresh_session: set[str] = set()
        self._last_finish_length_rooms: set[str] = set()
        self._max_steps_per_turn: int = int(os.environ.get("DF_MAX_STEPS_PER_TURN", "60"))
        self._max_session_steps: int = int(os.environ.get("DF_MAX_SESSION_STEPS", "90"))
        self._max_guard_rejections: int = int(os.environ.get("DF_MAX_GUARD_REJECTIONS", "4"))
        self._sleep = sleep_fn if sleep_fn is not None else asyncio.sleep
        self._now = now_fn if now_fn is not None else time.time
        self._rand = rand_fn if rand_fn is not None else random.random
        self._jsonl_max_bytes = int(jsonl_max_bytes)
        self._budget_reader = budget_reader
        self._room_errors: dict[str, dict[str, Any]] = {}
        self._transient_retries: dict[str, int] = {}
        self._transient_elapsed: dict[str, float] = {}
        self._context_rotation_rooms: set[str] = set()
        self._next_turn_is_pause_probe: bool = False
        self._queue_eval_active: bool = False
        self._release_check_runner: Any = None

    def _default_client_factory(self, config: OpencodeAdapterConfig) -> HttpOpencodeClient:
        return build_opencode_client(
            config,
            password=self._opencode_password,
            transport=self._opencode_transport,
        )

    async def _preflight_server(self) -> None:
        if self._skip_preflight:
            return
        await super()._preflight_server()

    async def _ensure_session(self, room_state: Any, history: Any) -> str:
        """Start a fresh OpenCode session per distinct WORK turn_key, while reusing the
        session across step-cap reinjects of the same turn_key to avoid reinject amnesia."""
        client = self._client
        if client is None:
            raise RuntimeError("OpenCode client is not initialized")
        room_id = room_state.room_id
        active_key = (self._active_turn_key or "").strip()
        if (
            room_state.session_id
            and active_key
            and self._session_turn_keys.get(room_id) == active_key
            and room_id not in self._force_fresh_session
        ):
            return room_state.session_id
        session = await client.create_session(
            title=self._build_session_title(room_id),
        )
        session_id = str(session["id"])
        async with self._state_lock:
            old_sid = str(getattr(room_state, "session_id", "") or "")
            if old_sid:
                self._seen_session_msg_ids.pop(old_sid, None)
            self._forget_session(room_state)
            room_state.session_id = session_id
            room_state.seed.confirm()
            self._room_by_session[session_id] = room_id
            self._session_turn_keys[room_id] = active_key
            self._seen_session_msg_ids[session_id] = set()
            self._force_fresh_session.discard(room_id)
        return session_id

    async def _seed_replay(
        self,
        room_state: Any,
        tools: Any,
        history: Any,
        *,
        messages: Sequence[band.PlatformMessage],
        is_session_bootstrap: bool,
    ) -> list[str] | None:
        return None

    async def _abort_room_turn(self, room_id: str, reason: str) -> None:
        room_state = self._rooms.get(room_id)
        if room_state is None or room_state.turn is None:
            return
        turn = room_state.turn
        if getattr(turn, "_df_aborted", False):
            return
        turn._df_aborted = True
        turn.last_error_message = reason
        if "max_guard_rejections" in reason or "max_session_steps_exceeded" in reason:
            self._force_fresh_session.add(room_id)
        await self._abort_turn(turn, reason)
        self._finish_turn(room_state)

    def _record_room_error(self, room_id: str | None, err_obj: Any) -> None:
        if not room_id or err_obj is None:
            return
        d = _error_to_dict(err_obj)
        if d:
            self._room_errors[str(room_id)] = d

    async def _handle_event(self, event: Any) -> None:
        ev_type = event.get("type") if isinstance(event, dict) else getattr(event, "type", None)
        cls_name = type(event).__name__
        if ev_type == "session.error" or cls_name == "SessionErrorEvent":
            sid = event.get("session_id") if isinstance(event, dict) else getattr(event, "session_id", None)
            props = event.get("properties") if isinstance(event, dict) else getattr(event, "properties", None)
            err_obj = props.get("error") if isinstance(props, dict) else getattr(props, "error", None)
            if sid is None and props is not None:
                sid = props.get("sessionID") if isinstance(props, dict) else getattr(props, "session_id", None)
            room_id = event.get("room_id") if isinstance(event, dict) else getattr(event, "room_id", None)
            if not room_id and sid:
                room_id = self._room_by_session.get(str(sid))
                if not room_id:
                    rs = await self._room_state_for_session(str(sid))
                    if rs is not None:
                        room_id = rs.room_id
            self._record_room_error(room_id, err_obj)
        if isinstance(event, dict) or not hasattr(event, "session_id"):
            return
        await super()._handle_event(event)

    async def _handle_message_update(self, room_state: Any, info: Any) -> None:
        if info is not None:
            err_obj = info.get("error") if isinstance(info, dict) else getattr(info, "error", None)
            if err_obj is not None:
                self._record_room_error(getattr(room_state, "room_id", None), err_obj)
        if not isinstance(info, dict):
            await super()._handle_message_update(room_state, info)
        if info is not None:
            role = info.get("role") if isinstance(info, dict) else getattr(info, "role", None)
            if role == "assistant":
                if isinstance(info, dict):
                    fin = str(info.get("finish") or "").strip().lower()
                    toks = info.get("tokens") or {}
                    out_t = int(toks.get("output") or 0) if isinstance(toks, dict) else 0
                    reas_t = int(toks.get("reasoning") or 0) if isinstance(toks, dict) else 0
                else:
                    extra = getattr(info, "model_extra", None) or {}
                    fin = str(getattr(info, "finish", None) or extra.get("finish") or "").strip().lower()
                    toks = getattr(info, "tokens", None)
                    out_t = int(getattr(toks, "output", 0) or 0) if toks is not None else 0
                    reas_t = int(getattr(toks, "reasoning", 0) or 0) if toks is not None else 0
                if fin == "length" or (out_t == 0 and reas_t >= 12000):
                    self._last_finish_length_rooms.add(room_state.room_id)
                elif fin or out_t > 0:
                    self._last_finish_length_rooms.discard(room_state.room_id)
        turn = room_state.turn
        if turn is None or getattr(turn, "_df_aborted", False):
            return
        sid = str(getattr(room_state, "session_id", "") or "")
        if sid:
            seen = self._seen_session_msg_ids.setdefault(sid, set())
            seen.update(str(mid) for mid in turn.assistant_message_ids)
            if self._max_session_steps > 0 and len(seen) > self._max_session_steps:
                self._force_fresh_session.add(room_state.room_id)
                await self._abort_room_turn(
                    room_state.room_id,
                    f"max_session_steps_exceeded ({self._max_session_steps})",
                )
                return
        if self._max_steps_per_turn > 0 and len(turn.assistant_message_ids) > self._max_steps_per_turn:
            await self._abort_room_turn(
                room_state.room_id,
                f"max_steps_exceeded ({self._max_steps_per_turn})",
            )

    def _mcp_tool_visibility(self) -> dict[str, bool]:
        vis = dict(super()._mcp_tool_visibility())
        for key in list(vis.keys()):
            if any(frag in key for frag in MCP_DENIED_TOOL_FRAGMENTS):
                vis[key] = False
        prefix = getattr(self, "_mcp_server_name", "band")
        for frag in MCP_DENIED_TOOL_FRAGMENTS:
            vis[f"{prefix}_{frag}"] = False
            vis[f"{prefix}_band_{frag}"] = False
            vis[f"band_{frag}"] = False
        return vis

    def _build_turn_system(self, room_id: str) -> str:
        prefix = getattr(self, "_mcp_server_name", "band")
        send_tool = f"{prefix}_band_send_message"
        no_reply_tool = f"{prefix}_band_no_reply"
        room_context = (
            "## Room & MCP Tool Context\n"
            f"Current {CHAT_ID_FIELD_NAME}: {room_id}\n"
            f"Allowed BAND MCP tools in this session: `{send_tool}` and `{no_reply_tool}` "
            f"(pass `{CHAT_ID_FIELD_NAME}=\"{room_id}\"`).\n"
            "Protocol rules override generic chat roster style guidance:\n"
            "- Never send free-form prose or status updates; send ONLY the verbatim MESSAGE printed by `bin/turn commit` "
            "(with protocol headers) to its single `TO` recipient.\n"
            "- Never ask the human for clarification or approval; decide and record `ASSUMPTION-<xx>` or commit `BLOCKED` per mandate.\n"
            f"- After ONE successful `{send_tool}` or `{no_reply_tool}` call, immediately stop calling tools and end your turn with `Done.`.\n"
            f"{SENDER_METADATA_INSTRUCTION}\n"
        )
        return f"{self._system_prompt}\n\n{room_context}".strip()

    def _build_prompt_parts(
        self,
        messages: Sequence[band.PlatformMessage],
        participants_msg: str | None,
        contacts_msg: str | None,
        *,
        replay_messages: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        parts = super()._build_prompt_parts(
            messages,
            participants_msg,
            contacts_msg,
            replay_messages=replay_messages,
        )
        nudge = (self._active_reinject_nudge or "").strip()
        pre_out = (self._active_preturn_output or "").strip()
        if nudge and parts and parts[0].get("type") == "text":
            parts[0]["text"] = nudge
        elif pre_out and parts and parts[0].get("type") == "text":
            banner = (
                "[DarkFactory Pre-Turn]: `bin/turn begin` has already been executed for this turn "
                "(re-running `bin/run begin -- bin/turn begin` is idempotent and returns the same output):\n"
                f"{pre_out}\n\n"
            )
            parts[0]["text"] = banner + str(parts[0].get("text") or "")
        return parts

    def _hook_env(self) -> dict[str, str]:
        # V1.3.4 T5 / V1.3.6 B2 T8: hooks never need BAND_API_KEY or OPENCODE_SERVER_PASSWORD.
        env = secretscan.without_secret_names(dict(os.environ))
        env.pop("OPENCODE_SERVER_PASSWORD", None)
        env["DF_SEAT"] = self._seat
        env["DF_REPO"] = self._repo
        env["DF_STATE"] = state_dir()
        return env

    def _run_preturn_hook(self, sender: str, message_id: str, body: str) -> dict[str, Any]:
        p = subprocess.run(
            [os.path.join(self._repo, "bin", "preturn-hook"), "--sender", sender, "--message-id", message_id],
            input=body,
            text=True,
            capture_output=True,
            cwd=self._repo,
            env=self._hook_env(),
            check=False,
        )
        if p.returncode != 0:
            raise RuntimeError(f"preturn-hook rc={p.returncode}: {p.stdout} {p.stderr}")
        return json.loads(p.stdout)

    def _run_outbox_hook(self, *args: str) -> dict[str, Any]:
        p = subprocess.run(
            [os.path.join(self._repo, "bin", "outbox-hook"), *args],
            text=True,
            capture_output=True,
            cwd=self._repo,
            env=self._hook_env(),
            check=False,
        )
        if p.returncode != 0:
            raise RuntimeError(f"outbox-hook rc={p.returncode}: {p.stdout} {p.stderr}")
        return json.loads(p.stdout)

    def _room_file(self) -> str:
        return os.path.join(state_dir(), "turn", f"{self._seat}-room.json")

    def _save_room_id(self, room_id: str) -> None:
        write_json(self._room_file(), {"room_id": room_id})

    def _load_room_id(self) -> str | None:
        env_room = os.environ.get("DF_ROOM_ID", "").strip()
        if env_room:
            return env_room
        rec = read_json(self._room_file(), {}) or {}
        return rec.get("room_id")

    def _worktree_hint(self) -> str:
        try:
            p = subprocess.run(
                ["git", "-C", self._repo, "status", "--short", "-uall"],
                text=True,
                capture_output=True,
                timeout=5,
                check=False,
                env=secretscan.without_secret_names(dict(os.environ)),
            )
            if p.returncode != 0:
                return "(worktree status unavailable)"
            lines = [
                ln.strip()
                for ln in (p.stdout or "").splitlines()
                if ln.strip() and "/vendor/" not in f"/{ln}"
            ]
            if not lines:
                return "(clean worktree)"
            preview = "; ".join(lines[:12])
            extra = f" (+{len(lines) - 12} more)" if len(lines) > 12 else ""
            return f"{preview}{extra}"
        except Exception:
            return "(worktree status unavailable)"

    async def _retry_band_send(self, op: Any) -> Any:
        delays = (1.0, 2.0, 4.0)
        for idx in range(len(delays) + 1):
            try:
                return await op()
            except asyncio.CancelledError:
                raise
            except (BandToolError, PermissionError, ValueError, TypeError):
                raise
            except Exception as exc:
                code = getattr(exc, "status_code", getattr(exc, "status", None))
                if isinstance(code, int) and 400 <= code < 500 and code != 429:
                    raise
                if idx >= len(delays):
                    raise
                await asyncio.sleep(delays[idx])

    async def _post_room_event(self, room_id: str, text: str) -> None:
        """Post an informational room event via BAND /events (0 mentions, never-raise; K-P5-1a)."""
        try:
            rest = self._rest
            if rest is None:
                rest = self.build_rest_client()
                self._rest = rest
            payload = ChatEventRequest(
                content=str(text or "")[:_MAX_EVENT_CHARS],
                message_type="task",
            )
            await rest.agent_api_events.create_agent_chat_event(room_id, event=payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raw_code = getattr(exc, "status_code", getattr(exc, "status", None))
            if raw_code is None and getattr(exc, "response", None) is not None:
                raw_code = getattr(exc.response, "status_code", None)
            status = int(raw_code) if isinstance(raw_code, int) and not isinstance(raw_code, bool) else None
            self._log_jsonl(
                "notice_error",
                self._active_turn_key or "",
                cls=type(exc).__name__,
                status=status,
            )

    async def _post_via_tools(
        self,
        tools: Any,
        to_target: str,
        message: str,
        *,
        turn_key: str = "",
        commit: str = "",
        room_id: str = "",
    ) -> None:
        hmap = load_handle_map()
        handle = resolve_band_handle(to_target, hmap)
        if not handle:
            rid = (
                room_id
                or getattr(tools, "room_id", None)
                or getattr(tools, "_room_id", None)
                or self._load_room_id()
                or ""
            ).strip()
            await self._post_unsolicited(rid, "", message, turn_key=turn_key, commit=commit)
            return
        mentions = [{"handle": handle}]
        parts = _split_for_send(message, turn_key=turn_key, commit_sha=commit)
        for part in parts:
            await self._retry_band_send(lambda p=part: tools.send_message(p, mentions=mentions))

    async def _post_unsolicited(
        self,
        room_id: str,
        to_target: str,
        message: str,
        *,
        turn_key: str = "",
        commit: str = "",
    ) -> None:
        hmap = load_handle_map()
        handle = resolve_band_handle(to_target, hmap)
        if not handle:
            self._log_jsonl("post_no_target", turn_key)
            text = str(message or "")
            if not text:
                await self._post_room_event(room_id, "")
                return
            for idx in range(0, len(text), _MAX_EVENT_CHARS):
                await self._post_room_event(room_id, text[idx : idx + _MAX_EVENT_CHARS])
            return
        rest = self.require_rest_client(self._rest)
        mentions = [ChatMessageRequestMentionsItem(handle=handle)]
        parts = _split_for_send(message, turn_key=turn_key, commit_sha=commit)
        for part in parts:
            req = ChatMessageRequest(content=part, mentions=mentions)
            await self._retry_band_send(
                lambda r=req: rest.agent_api_messages.create_agent_chat_message(room_id, message=r)
            )

    def _handoff_part_timeout_s(self) -> float:
        raw = self._cfg().get("handoff_part_timeout_s", _DEFAULT_HANDOFF_PART_TIMEOUT_S)
        try:
            val = float(raw)
            return val if val > 0 else _DEFAULT_HANDOFF_PART_TIMEOUT_S
        except (TypeError, ValueError):
            return _DEFAULT_HANDOFF_PART_TIMEOUT_S

    def _parts_dir(self) -> str:
        return os.path.join(state_dir(), "inbox", f"{self._seat}-parts")

    @staticmethod
    def _safe_part_filename(key: str, commit7: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", key)[:80]
        h8 = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
        return f"{cleaned}-{h8}-{commit7}.json"

    def _write_part_buffer(self, path: str, doc: dict[str, Any]) -> None:
        d = os.path.dirname(path)
        os.makedirs(d, mode=0o700, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2, sort_keys=True)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def _ingest_handoff_part(
        self,
        *,
        raw_content: str,
        sender: str,
        room_id: str,
        message_id: str,
        participants_msg: str | None,
        contacts_msg: str | None,
    ) -> tuple[str, str]:
        """K11a.3 receiver buffer.
        Returns (status, payload_or_reason):
          - ("NOT_PART", raw_content)
          - ("BUFFERED", "handoff_part_<i>_of_<M>")
          - ("COMPLETE", full_reassembled_text)
          - ("FAILED", reason)
        """
        parsed = df_handoff.parse_part(raw_content)
        if parsed is None:
            return "NOT_PART", raw_content
        key = parsed["key"]
        commit7 = parsed["commit"]
        sha16 = parsed["sha"]
        m = parsed["m"]
        idx = parsed["i"]
        if len(parsed["payload"]) != parsed["len"]:
            self._log_jsonl("handoff_reassembly_failed", key, subtype="length_mismatch", message=f"part {idx}/{m}", extra={"part": idx, "total": m})
            return "FAILED", "length_mismatch"

        buf_path = os.path.join(self._parts_dir(), self._safe_part_filename(key, commit7))
        existing = read_json(buf_path, None)
        if isinstance(existing, dict):
            same_id = (
                existing.get("key") == key
                and existing.get("commit") == commit7
                and existing.get("sha") == sha16
                and int(existing.get("m") or 0) == m
            )
            if not same_id:
                self._log_jsonl("handoff_reassembly_failed", key, subtype="mixed_identities", message=f"part {idx}/{m}", extra={"part": idx, "total": m})
                return "FAILED", "mixed_identities"
            parts_map = dict(existing.get("parts") or {})
            prev_raw = parts_map.get(str(idx))
            if prev_raw is not None:
                prev_parsed = df_handoff.parse_part(prev_raw)
                if prev_parsed is None or prev_parsed["payload"] != parsed["payload"]:
                    self._log_jsonl("handoff_reassembly_failed", key, subtype="conflicting_duplicate", message=f"part {idx}/{m}", extra={"part": idx, "total": m})
                    return "FAILED", "conflicting_duplicate"
            buf = dict(existing)
            buf["parts"] = parts_map
        else:
            buf = {
                "key": key,
                "commit": commit7,
                "sha": sha16,
                "m": m,
                "first_seen": round(float(self._now()), 3),
                "sender": sender,
                "room_id": room_id,
                "message_id": message_id,
                "participants_msg": participants_msg,
                "contacts_msg": contacts_msg,
                "parts": {},
            }

        buf["parts"][str(idx)] = raw_content
        buf["last_message_id"] = message_id

        if len(buf["parts"]) < m:
            self._write_part_buffer(buf_path, buf)
            return "BUFFERED", f"handoff_part_{idx}_of_{m}"

        try:
            full_text = df_handoff.reassemble(list(buf["parts"].values()))
        except df_handoff.PartError as exc:
            try:
                os.unlink(buf_path)
            except FileNotFoundError:
                pass
            self._log_jsonl("handoff_reassembly_failed", key, subtype="integrity", message=str(exc), extra={"part": idx, "total": m})
            return "FAILED", str(exc)

        try:
            os.unlink(buf_path)
        except FileNotFoundError:
            pass
        return "COMPLETE", full_text

    async def _check_orphan_handoff_parts(self, *, tools_override: Any = None) -> list[str]:
        """K11a.4: flush incomplete part buffers older than handoff_part_timeout_s exactly once."""
        pdir = self._parts_dir()
        if not os.path.isdir(pdir):
            return []
        now = float(self._now())
        timeout_s = self._handoff_part_timeout_s()
        flushed: list[str] = []
        for fn in sorted(os.listdir(pdir)):
            if not fn.endswith(".json"):
                continue
            full_p = os.path.join(pdir, fn)
            buf = read_json(full_p, None)
            if not isinstance(buf, dict):
                continue
            first_seen = float(buf.get("first_seen") or 0.0)
            if (now - first_seen) < timeout_s:
                continue
            key = str(buf.get("key") or "")
            commit7 = str(buf.get("commit") or "0000000")
            m = int(buf.get("m") or 0)
            parts_map = buf.get("parts") if isinstance(buf.get("parts"), dict) else {}
            missing = [i for i in range(1, m + 1) if str(i) not in parts_map]
            payload_chunks: list[str] = []
            for i in range(1, m + 1):
                raw_i = parts_map.get(str(i))
                if raw_i is not None:
                    p_i = df_handoff.parse_part(raw_i)
                    if p_i is not None:
                        payload_chunks.append(p_i["payload"])
            miss_csv = ",".join(str(i) for i in missing)
            notice = f"[HANDOFF_PARTS_MISSING {miss_csv}/{m} KEY={key} — full artifacts at COMMIT {commit7}]"
            assembled = "".join(payload_chunks)
            effective_body = f"{assembled}\n{notice}" if assembled else notice
            try:
                os.unlink(full_p)
            except FileNotFoundError:
                continue
            self._log_jsonl("handoff_parts_missing", key, message=notice, extra={"missing": missing, "total": m, "commit": commit7})
            room_id = str(buf.get("room_id") or self._load_room_id() or "")
            if room_id:
                synth = self._synthetic_message(
                    room_id,
                    {
                        "sender": str(buf.get("sender") or ""),
                        "message_id": str(buf.get("last_message_id") or buf.get("message_id") or f"orphan-{key}"),
                        "body": effective_body,
                    },
                )
                await self._run_internal_reinject(
                    room_id,
                    synth,
                    participants_msg=buf.get("participants_msg"),
                    contacts_msg=buf.get("contacts_msg"),
                    tools_override=tools_override,
                )
            flushed.append(key)
        return flushed

    def _spawn_bg(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _build_internal_tools(self, room_id: str) -> Any:
        rest = self.require_rest_client(self._rest)
        if hasattr(rest, "agent_api_participants"):
            participants = list(self._cached_participants.get(room_id, []))
            tools = band.AgentTools(
                room_id=room_id,
                rest=rest,
                participants=participants,
                agent_id=self._cached_agent_id,
            )
            if not participants:
                try:
                    await tools.get_participants()
                    if tools.participants:
                        self._cached_participants[room_id] = list(tools.participants)
                except Exception:
                    pass
            return tools
        return _FallbackInternalTools(self, room_id)

    def _synthetic_message(self, room_id: str, inb: dict[str, Any]) -> band.PlatformMessage:
        sender = str(inb.get("sender") or "").strip()
        clean = sender.lstrip("@")
        low = clean.lower()
        is_seat = low in SEATS or any(low.endswith("/" + s) for s in SEATS)
        return band.PlatformMessage(
            id=str(inb.get("message_id") or f"reinject-{self._seat}"),
            room_id=room_id,
            content=str(inb.get("body") or ""),
            sender_id=clean or self._seat,
            sender_type="Agent" if is_seat else "User",
            sender_name=clean or self._seat,
            message_type="text",
            metadata={},
            created_at=datetime.datetime.now(datetime.timezone.utc),
        )

    def _log_jsonl(self, event: str, turn_key: str = "", **kwargs: Any) -> dict[str, Any] | None:
        try:
            if event in _ADAPTER_JSONL_EVENTS:
                rec: dict[str, Any] = {
                    "ts": errors.utc_rfc3339_ms(),
                    "seat": self._seat,
                    "event": event,
                    "turn_key": str(turn_key or ""),
                }
                if event == "notice_error":
                    cls_val = kwargs.get("cls")
                    if cls_val is not None:
                        rec["cls"] = str(cls_val)
                    st_val = kwargs.get("status")
                    rec["status"] = (
                        int(st_val) if isinstance(st_val, int) and not isinstance(st_val, bool) else None
                    )
                else:
                    for k, v in kwargs.items():
                        if k not in rec and v is not None:
                            rec[k] = errors.redact_provider_text(v) if isinstance(v, str) else v
                path = errors.event_log_path(self._seat)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                errors._rotate_if_needed(path, self._jsonl_max_bytes)
                line = json.dumps(rec, sort_keys=False, ensure_ascii=True) + "\n"
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line)
                    f.flush()
                return rec
            return errors.log_event(
                self._seat,
                event,
                turn_key,
                max_bytes=self._jsonl_max_bytes,
                **kwargs,
            )
        except OSError:
            return None

    def _cfg(self) -> dict[str, Any]:
        cfg_path = os.environ.get("DF_CONFIG", "/opt/darkfactory/config.json")
        return read_json(cfg_path, {}) or {}

    def _pause_max_s(self) -> float:
        raw = self._cfg().get("pause_max_s", _DEFAULT_PAUSE_MAX_S)
        try:
            val = float(raw)
            return val if val > 0 else _DEFAULT_PAUSE_MAX_S
        except (TypeError, ValueError):
            return _DEFAULT_PAUSE_MAX_S

    def _min_budget_usd(self) -> float:
        raw = self._cfg().get("min_budget_usd", _DEFAULT_MIN_BUDGET_USD)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return _DEFAULT_MIN_BUDGET_USD

    def _pause_path(self) -> str:
        return os.path.join(state_dir(), "pause", f"{self._seat}.json")

    def _read_pause(self) -> dict[str, Any] | None:
        rec = read_json(self._pause_path(), None)
        return rec if isinstance(rec, dict) else None

    def _write_pause(self, doc: dict[str, Any]) -> None:
        write_json(self._pause_path(), doc)

    def _clear_pause(self) -> None:
        try:
            os.unlink(self._pause_path())
        except FileNotFoundError:
            pass

    async def _post_notice(self, room_id: str, tools: Any, notice: str, *, settled: bool = False) -> None:
        """Post a fixed-template [INFRA] notice via /events with 0 mentions and never-raise (K-P5-1b)."""
        await self._post_room_event(room_id, notice)

    async def _enter_or_update_pause(
        self,
        room_id: str,
        turn_key: str,
        cls: str,
        subtype: str,
        tools: Any,
        settled: bool,
    ) -> None:
        now = float(self._now())
        existing = self._read_pause()
        if existing is None:
            doc = {
                "class": cls,
                "subtype": subtype,
                "since": round(now, 3),
                "turn_key": turn_key,
                "room_id": room_id,
                "attempts": 1,
                "next_probe_at": round(now + _PAUSE_PROBE_INTERVAL_S, 3),
            }
            self._write_pause(doc)
            self._log_jsonl("pause", turn_key, cls=cls, subtype=subtype, attempt=1)
            notice = f"[INFRA] {self._seat} paused: provider {subtype} (auto-retry every 60 s)"
            await self._post_notice(room_id, tools, notice, settled=settled)
            if not settled and tools is not None and hasattr(tools, "no_reply"):
                await tools.no_reply("paused")
        else:
            existing["attempts"] = int(existing.get("attempts") or 0) + 1
            existing["next_probe_at"] = round(now + _PAUSE_PROBE_INTERVAL_S, 3)
            existing["turn_key"] = turn_key
            existing["room_id"] = room_id
            self._write_pause(existing)
            if not settled and tools is not None:
                await tools.no_reply("paused")

    def _is_turn_settled(self, turn_key: str, calls: list[dict[str, Any]]) -> bool:
        slot = outbox.get_slot(self._seat)
        if not slot or slot.get("key") != turn_key:
            return False
        for c in calls:
            if c.get("name") == "band_send_message":
                c_args = c.get("args") or {}
                body = c_args.get("content") or c_args.get("message") or ""
                mentions = c_args.get("mentions") or []
                if matches_slot(slot, body, mentions):
                    return True
        if slot.get("mode") in ("SEND", "NO_REPLY"):
            return True
        return False

    async def _run_internal_reinject(
        self,
        room_id: str,
        msg: band.PlatformMessage,
        participants_msg: str | None = None,
        contacts_msg: str | None = None,
        *,
        is_pause_probe: bool = False,
        tools_override: Any = None,
    ) -> None:
        internal_tools = tools_override if tools_override is not None else await self._build_internal_tools(room_id)
        prev = self._next_turn_is_pause_probe
        self._next_turn_is_pause_probe = is_pause_probe
        try:
            await self.on_turn(
                [msg],
                internal_tools,
                None,
                participants_msg,
                contacts_msg,
                is_session_bootstrap=False,
                room_id=room_id,
            )
        finally:
            self._next_turn_is_pause_probe = prev

    async def _delayed_reinject(
        self,
        room_id: str,
        msg: band.PlatformMessage,
        participants_msg: str | None = None,
        contacts_msg: str | None = None,
        delay_s: float = 1.5,
    ) -> None:
        await self._sleep(delay_s)
        await self._run_internal_reinject(room_id, msg, participants_msg, contacts_msg)

    async def _delayed_infra_retry(
        self,
        delay_s: float,
        room_id: str,
        msg: band.PlatformMessage,
        participants_msg: str | None = None,
        contacts_msg: str | None = None,
        tools_override: Any = None,
    ) -> None:
        await self._sleep(delay_s)
        await self._run_internal_reinject(
            room_id,
            msg,
            participants_msg,
            contacts_msg,
            tools_override=tools_override,
        )

    async def _pause_probe_step(self, *, tools_override: Any = None) -> str:
        """One 60s auto-resume / pause_max_s check step (A2-5.6)."""
        pause = self._read_pause()
        if not pause:
            return "not_paused"
        now = float(self._now())
        since = _ts_to_epoch(pause.get("since"), now)
        pause_max_s = self._pause_max_s()
        turn_key = str(pause.get("turn_key") or "")
        room_id = str(pause.get("room_id") or self._load_room_id() or "")

        if (now - since) >= pause_max_s:
            hours_f = (now - since) / 3600.0
            hours_s = str(int(hours_f)) if abs(hours_f - round(hours_f)) < 0.05 else f"{hours_f:.1f}"
            evidence = f"provider unavailable for {hours_s} h"
            dec = self._run_outbox_hook(
                "--turn-key",
                turn_key,
                "--force-emergency",
                "--reason",
                "INFRA",
                "--evidence",
                evidence,
            )
            self._clear_pause()
            self._log_jsonl(
                "emergency",
                turn_key,
                cls="INFRA_FATAL",
                subtype=str(pause.get("subtype") or "pause_expired"),
                message=evidence,
            )
            if dec.get("decision") == "EMERGENCY":
                to_target = dec.get("to") or ""
                msg = dec.get("message") or ""
                commit = dec.get("commit")
                if msg and to_target:
                    if tools_override is not None:
                        await self._post_via_tools(
                            tools_override,
                            to_target,
                            msg,
                            turn_key=turn_key,
                            commit=str(commit or ""),
                            room_id=room_id,
                        )
                    elif self._rest is not None and room_id:
                        await self._post_unsolicited(room_id, to_target, msg, turn_key=turn_key, commit=str(commit or ""))
                    if commit:
                        self._run_outbox_hook("--confirm", commit)
            return "expired"

        next_probe_at = _ts_to_epoch(pause.get("next_probe_at"), 0.0)
        if now < next_probe_at:
            return "waiting"

        if self._budget_reader is not None:
            bal = None
            try:
                bal = self._budget_reader()
            except Exception:
                bal = None
            if bal is not None and float(bal) < self._min_budget_usd():
                pause["next_probe_at"] = round(now + _PAUSE_PROBE_INTERVAL_S, 3)
                self._write_pause(pause)
                return "budget_low"

        inb = read_json(os.path.join(state_dir(), "inbox", f"{self._seat}.json"), {}) or {}
        if not room_id or not inb.get("body"):
            pause["next_probe_at"] = round(now + _PAUSE_PROBE_INTERVAL_S, 3)
            self._write_pause(pause)
            return "no_inbox"

        await self._run_internal_reinject(
            room_id,
            self._synthetic_message(room_id, inb),
            is_pause_probe=True,
            tools_override=tools_override,
        )
        return "probed"

    async def _defer_poller_loop(self) -> None:
        defer_path = os.path.join(state_dir(), "defer", f"{self._seat}.json")
        while True:
            await self._sleep(2.0)
            try:
                await self._pause_probe_step()
            except Exception as exc:
                self._log_jsonl(
                    "provider_error",
                    "",
                    cls="MODEL_ERROR",
                    subtype="pause_probe",
                    message=f"{type(exc).__name__}: {exc}",
                )
            try:
                await self._check_orphan_handoff_parts()
            except Exception as exc:
                self._log_jsonl(
                    "provider_error",
                    "",
                    cls="MODEL_ERROR",
                    subtype="handoff_orphan_check",
                    message=f"{type(exc).__name__}: {exc}",
                )
            rec = read_json(defer_path)
            if not rec:
                continue
            jid = rec.get("jid")
            meta = read_json(os.path.join(state_dir(), "jobs", str(jid), "meta.json")) if jid else None
            if meta is None or meta.get("done"):
                try:
                    os.unlink(defer_path)
                except FileNotFoundError:
                    pass
                room_id = self._load_room_id()
                inb = read_json(os.path.join(state_dir(), "inbox", f"{self._seat}.json"), {}) or {}
                if room_id and inb.get("body"):
                    try:
                        await self._run_internal_reinject(room_id, self._synthetic_message(room_id, inb))
                    except Exception as exc:
                        self._log_jsonl(
                            "provider_error",
                            "",
                            cls="MODEL_ERROR",
                            subtype="defer_reinject",
                            message=f"{type(exc).__name__}: {exc}",
                        )

    def _run_host_release_check(self, stage: int) -> tuple[int, dict | None, str]:
        """V1.3.6 B2 T6 (A2-6.6): run host bin/release-check <stage> without seat context."""
        if self._release_check_runner is not None:
            return self._release_check_runner(stage)
        script = os.path.join(self._repo, "bin", "release-check")
        tmo = int(seatctx.trusted_env("DF_RELEASE_CHECK_TIMEOUT", "2400") or "2400")
        env = secretscan.without_secret_names(dict(os.environ))
        env.pop("OPENCODE_SERVER_PASSWORD", None)
        env["DF_REPO"] = self._repo
        env["DF_STATE"] = state_dir()
        env["DF_SEAT"] = "operator"
        try:
            proc = subprocess.run(
                [script, str(stage)],
                cwd=self._repo,
                env=env,
                capture_output=True,
                text=True,
                timeout=max(1, tmo),
            )
            rc = proc.returncode
            out = (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            return 124, {"status": "TIMEOUT", "claimed_stage": None, "stages": {}}, "timeout"
        except OSError as exc:
            return 1, {"status": "ERROR", "claimed_stage": None, "stages": {}}, str(exc)
        rec = read_json(os.path.join(state_dir(), "receipts", f"{stage}-release-check.json"), None)
        if not isinstance(rec, dict):
            rec = {"status": "ERROR", "claimed_stage": None, "stages": {}}
            for line in out.splitlines():
                if line.startswith("RELEASE_CHECK:"):
                    rec["status"] = line.split(":", 1)[1].strip()
                elif line.startswith("CLAIMED_STAGE:"):
                    val = line.split(":", 1)[1].strip()
                    if val.isdigit():
                        rec["claimed_stage"] = int(val)
        return rc, rec, out

    async def _post_queue_notice(self, room_id: str, text: str, tools: Any = None) -> None:
        await self._post_room_event(room_id, text)

    async def _emit_and_post_final_report(
        self,
        room_id: str,
        stop_reason: str,
        tools: Any = None,
    ) -> str | None:
        sha, to_target, msg = df_engine.cmd_final_report(self._repo, stop_reason, seat=self._seat)
        if not sha or not msg:
            return None
        if self._rest is not None:
            await self._post_unsolicited(room_id, to_target or "", msg)
        elif tools is not None:
            await self._post_via_tools(tools, to_target or "", msg, room_id=room_id)
        self._run_outbox_hook("--confirm", sha)
        self._log_jsonl("final_report", f"FINAL:{sha[:7]}", message=stop_reason)
        return sha

    async def _evaluate_lead_queue(
        self,
        room_id: str,
        *,
        tools_override: Any = None,
        posted_text: str = "",
    ) -> str:
        """V1.3.6 B2 T6 (A2-6.4..6.7): advance queue or emit FINAL_REPORT outside _turn_lock."""
        if self._seat != "lead-architect" or not room_id or self._queue_eval_active:
            return "skip"
        self._queue_eval_active = True
        try:
            info = df_engine.inspect_queue_state(self._repo)
            act = info.get("action", "NONE")
            if act in ("NONE", "STAGE_OPEN", "ALREADY_REPORTED", "ALREADY_OPENED"):
                return act.lower()

            if act == "SPEC_CHANGED":
                reason = str(info.get("stop_reason") or "spec changed since queue")
                self._log_jsonl("queue_stop", f"S{info.get('stage')}", message=reason)
                await self._emit_and_post_final_report(room_id, reason, tools=tools_override)
                return "spec_changed"

            if act == "FINAL_REPORT":
                reason = str(info.get("stop_reason") or "queue completed")
                self._log_jsonl("queue_stop", f"S{info.get('stage')}", message=reason)
                await self._emit_and_post_final_report(room_id, reason, tools=tools_override)
                return "final_report"

            if act == "NEED_RELEASE_CHECK":
                n = int(info["stage"])
                next_n = int(info["next_stage"])
                head_q = info["head"]
                existing_rec = df_releasegate.load_master_receipt(state_dir(), n)
                cur_tree = df_releasegate.stage_tree_sha(self._repo, n)
                if df_releasegate.is_receipt_fresh(existing_rec, cur_tree):
                    rc = 0
                    rec = existing_rec if isinstance(existing_rec, dict) else {}
                else:
                    notice_pre = f"[QUEUE] stage {n} blocked; running release-check to decide whether stage {n} is claimed"
                    await self._post_queue_notice(room_id, notice_pre, tools=tools_override)
                    rc, rec, _out = await asyncio.to_thread(self._run_host_release_check, n)
                    rec = rec if isinstance(rec, dict) else {}
                cs = rec.get("claimed_stage")
                st_label = str(rec.get("status") or f"rc={rc}")
                if isinstance(cs, int) and not isinstance(cs, bool) and cs >= n and rc == 0:
                    try:
                        roots = df_engine._kickoff_roots()
                        st_now = df_specfile.stat_spec(head_q["path"], roots)
                        if st_now["bytes"] != head_q.get("bytes") or st_now["mtime_ns"] != head_q.get("mtime_ns"):
                            raise df_specfile.SpecFileError("spec changed since queue")
                        prev_st = df_engine._head_stages(self._repo).get(n) or {}
                        df_engine._check_queued_evaluator(n, prev_st, head_q, roots)
                    except df_specfile.SpecFileError as exc:
                        stop_msg = str(exc) if "evaluator" in str(exc) else "spec changed since queue"
                        self._log_jsonl("queue_stop", f"S{n}", message=stop_msg)
                        await self._emit_and_post_final_report(room_id, stop_msg, tools=tools_override)
                        return "spec_changed"
                    stages_map = rec.get("stages") if isinstance(rec.get("stages"), dict) else {}
                    passed = sum(1 for v in stages_map.values() if str(v).lower() == "pass")
                    total = len(stages_map)
                    base = os.path.basename(str(head_q.get("path") or ""))
                    nbytes = int(head_q.get("bytes") or 0)
                    wake_line = f"Queue: next stage-{next_n} from SPEC_FILE {base} ({nbytes} B) — opening now"
                    claim_notice = (
                        f"[QUEUE] stage {n} claimed_stage={cs} ({passed}/{total} suites passed);\n"
                        f"{wake_line}"
                    )
                    await self._post_queue_notice(room_id, claim_notice, tools=tools_override)
                    self._log_jsonl("queue_advance", f"S{next_n}/PLAN/A1/DISPATCH", message=f"claimed_stage={cs}")
                    synth = self._synthetic_message(
                        room_id,
                        {
                            "sender": "lead-architect",
                            "message_id": f"queue-stage-{next_n}",
                            "body": wake_line,
                        },
                    )
                    await self._run_internal_reinject(room_id, synth, tools_override=tools_override)
                    return "advanced_after_claim"
                reason = f"stage {n} blocked and not claimed ({st_label})"
                self._log_jsonl("queue_stop", f"S{n}", message=reason)
                await self._emit_and_post_final_report(room_id, reason, tools=tools_override)
                return "stopped_unclaimed"

            if act == "ADVANCE":
                next_n = int(info["next_stage"])
                head_q = info["head"]
                base = os.path.basename(str(head_q.get("path") or ""))
                nbytes = int(head_q.get("bytes") or 0)
                wake_line = f"Queue: next stage-{next_n} from SPEC_FILE {base} ({nbytes} B) — opening now"
                self._log_jsonl("queue_advance", f"S{next_n}/PLAN/A1/DISPATCH")
                synth = self._synthetic_message(
                    room_id,
                    {
                        "sender": "lead-architect",
                        "message_id": f"queue-stage-{next_n}",
                        "body": wake_line,
                    },
                )
                await self._run_internal_reinject(room_id, synth, tools_override=tools_override)
                return "advanced"
            return "noop"
        finally:
            self._queue_eval_active = False

    async def startup_sweep(self) -> list[str]:
        posted: list[str] = []
        room_id = self._load_room_id()
        if not room_id:
            return posted
        last_posted_text = ""
        for seat, slot in outbox.sweep([self._seat]):
            if seat != self._seat:
                continue
            to_target = slot.get("to") or ""
            msg = slot.get("message") or ""
            commit = slot.get("commit")
            if msg and to_target:
                await self._post_unsolicited(
                    room_id,
                    to_target,
                    msg,
                    turn_key=str(slot.get("key") or ""),
                    commit=str(commit or ""),
                )
                if commit:
                    self._run_outbox_hook("--confirm", commit)
                    self._log_jsonl("sweep_post", str(slot.get("key") or ""))
                    posted.append(commit)
                    last_posted_text = msg
        if self._seat == "lead-architect":
            await self._evaluate_lead_queue(room_id, posted_text=last_posted_text)
        return posted

    async def on_started(self, agent_name: str, agent_description: str) -> None:
        await super().on_started(agent_name, agent_description)
        self._system_prompt = render_system_prompt(
            agent_name=agent_name,
            agent_description=agent_description,
            custom_section=self.config.custom_section,
            include_base_instructions=self.config.include_base_instructions,
            features=self.features,
        ).strip()
        self._rest = self.build_rest_client()
        await self.startup_sweep()
        if self._poller_task is None:
            self._poller_task = asyncio.create_task(self._defer_poller_loop())

    async def on_turn(
        self,
        messages: Sequence[band.PlatformMessage],
        tools: Any,
        history: Any,
        participants_msg: str | None,
        contacts_msg: str | None,
        *,
        is_session_bootstrap: bool,
        room_id: str,
    ) -> None:
        queue_check_after: list[str] = []
        await self._on_turn_locked(
            messages,
            tools,
            history,
            participants_msg,
            contacts_msg,
            is_session_bootstrap=is_session_bootstrap,
            room_id=room_id,
            queue_check_after=queue_check_after,
        )
        if self._seat == "lead-architect" and queue_check_after:
            await self._evaluate_lead_queue(
                room_id,
                tools_override=(tools if self._rest is None else None),
                posted_text=queue_check_after[-1],
            )

    async def _on_turn_locked(
        self,
        messages: Sequence[band.PlatformMessage],
        tools: Any,
        history: Any,
        participants_msg: str | None,
        contacts_msg: str | None,
        *,
        is_session_bootstrap: bool,
        room_id: str,
        queue_check_after: list[str],
    ) -> None:
        async with self._turn_lock:
            is_pause_probe = self._next_turn_is_pause_probe
            self._next_turn_is_pause_probe = False
            expected_room = os.environ.get("DF_ROOM_ID", "").strip()
            if expected_room and room_id != expected_room:
                await tools.no_reply(f"ignoring message from non-active room {room_id}")
                return
            self._save_room_id(room_id)
            p_list = getattr(tools, "participants", None)
            if isinstance(p_list, list) and p_list:
                self._cached_participants[room_id] = list(p_list)
            aid = getattr(tools, "agent_id", None)
            if aid:
                self._cached_agent_id = str(aid)

            last = messages[-1]
            hmap = load_handle_map()
            sender = reverse_seat_from_sender(
                last.sender_type,
                last.sender_name,
                last.sender_id,
                last.metadata,
                hmap,
            )
            part_status, effective_content = self._ingest_handoff_part(
                raw_content=last.content,
                sender=sender,
                room_id=room_id,
                message_id=last.id,
                participants_msg=participants_msg,
                contacts_msg=contacts_msg,
            )
            if part_status == "BUFFERED":
                await tools.no_reply(effective_content)
                return
            if part_status == "FAILED":
                await tools.no_reply("handoff_reassembly_failed")
                return
            if part_status == "COMPLETE":
                last = _with_content(last, effective_content)
                messages = list(messages[:-1]) + [last]
            pre = self._run_preturn_hook(sender, last.id, effective_content)
            outcome = pre.get("outcome")
            turn_key = pre.get("turn_key") or ""

            if outcome == "NO_REPLY":
                await tools.no_reply(pre.get("why") or "preturn_no_reply")
                if self._seat == "lead-architect" and not str(getattr(last, "id", "") or "").startswith("queue-stage-"):
                    queue_check_after.append("")
                return

            if outcome == "SEND":
                sent_msg = pre.get("message") or ""
                await self._post_via_tools(
                    tools,
                    pre.get("to") or "",
                    sent_msg,
                    turn_key=turn_key,
                    commit=str(pre.get("commit") or ""),
                    room_id=room_id,
                )
                self._log_jsonl("post", turn_key)
                if pre.get("commit"):
                    self._run_outbox_hook("--confirm", pre["commit"])
                    self._log_jsonl("confirm", turn_key)
                if self._seat == "lead-architect":
                    queue_check_after.append(sent_msg)
                return

            # A2-5.5: while paused, preturn has already recorded inbox/state; skip LLM call.
            if not is_pause_probe:
                paused = self._read_pause()
                if paused is not None:
                    paused["turn_key"] = turn_key
                    paused["room_id"] = room_id
                    self._write_pause(paused)
                    await tools.no_reply("paused")
                    return

            self._room_errors.pop(room_id, None)
            self._log_jsonl("turn_start", turn_key)

            recorder = ToolCallRecorder(
                tools,
                seat=self._seat,
                turn_key=turn_key,
                max_guard_rejections=self._max_guard_rejections,
                on_abort=lambda reason: self._spawn_bg(self._abort_room_turn(room_id, reason)),
                on_failure=lambda text: self._log_jsonl(
                    "provider_error",
                    turn_key,
                    cls="MODEL_ERROR",
                    subtype="send_failure_suppressed",
                    message=text,
                ),
            )
            self._active_turn_key = turn_key
            self._active_preturn_output = pre.get("raw_output") or ""
            same_key_prior = bool(turn_key and self._session_turn_keys.get(room_id) == turn_key)
            ctx_rotated = room_id in self._context_rotation_rooms
            if ctx_rotated:
                self._context_rotation_rooms.discard(room_id)
                self._force_fresh_session.add(room_id)
            is_same_key_continuation = same_key_prior and room_id not in self._force_fresh_session
            if is_same_key_continuation:
                if room_id in self._last_finish_length_rooms:
                    self._last_finish_length_rooms.discard(room_id)
                    self._active_reinject_nudge = (
                        f"[TRUNCATED AT OUTPUT LIMIT (finish=length) on {turn_key}]: Your previous response spent the entire output budget "
                        "in reasoning without emitting a tool call! STOP planning the whole stage in reasoning. "
                        "Keep your reasoning under 150 words and IMMEDIATELY call the `write` tool for ONE single file right now, "
                        f"then proceed one file per step. Worktree status: {self._worktree_hint()}."
                    )
                else:
                    self._active_reinject_nudge = (
                        f"[DarkFactory Continuation on {turn_key}]: Your prior edits and tool results are already in this session. "
                        f"Worktree status: {self._worktree_hint()}. "
                        "Do NOT re-read unchanged files or repeat passing checks — finish the remaining action, run `bin/run commit -- bin/turn commit ...`, "
                        "and send the printed MESSAGE verbatim via BAND now."
                    )
            else:
                self._active_reinject_nudge = None
                if ctx_rotated or (same_key_prior and room_id in self._force_fresh_session):
                    rot_reason = " (context_overflow)" if ctx_rotated else ""
                    self._active_preturn_output = (
                        f"{self._active_preturn_output}\n\n"
                        f"[Fresh Session Rotation{rot_reason} — Prior edits preserved on disk. Worktree status: {self._worktree_hint()}. "
                        "Inspect modified files directly instead of starting from scratch.]"
                    ).strip()

            adapter_exc: Exception | None = None
            cur_sid = ""
            try:
                await super().on_turn(
                    messages,
                    recorder,
                    history,
                    participants_msg,
                    contacts_msg,
                    is_session_bootstrap=is_session_bootstrap,
                    room_id=room_id,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                adapter_exc = exc
                self._log_jsonl(
                    "provider_error",
                    turn_key,
                    cls="MODEL_ERROR",
                    subtype="adapter",
                    message=f"{type(exc).__name__}: {exc}",
                )
            finally:
                rs = getattr(self, "_rooms", {}).get(room_id)
                cur_sid = str(getattr(rs, "session_id", "") or "")
                if (
                    cur_sid
                    and self._max_session_steps > 0
                    and len(self._seen_session_msg_ids.get(cur_sid, ())) >= self._max_session_steps
                ):
                    self._force_fresh_session.add(room_id)
                self._active_preturn_output = None
                self._active_turn_key = None
                self._active_reinject_nudge = None

            # A2-5.2: check settlement BEFORE classifying provider error.
            settled_turn = self._is_turn_settled(turn_key, recorder.calls)
            reinject_delay_s = 1.5
            room_err = self._room_errors.get(room_id)
            if not settled_turn and (room_err is not None or adapter_exc is not None):
                if room_err is not None:
                    cls, subtype = errors.classify(room_err)
                    err_code = errors.extract_status_code(room_err)
                    err_data = room_err.get("data") if isinstance(room_err.get("data"), dict) else {}
                    err_msg = str(err_data.get("message") or room_err.get("name") or "")
                else:
                    cls, subtype = "MODEL_ERROR", "adapter"
                    err_code = None
                    err_msg = f"{type(adapter_exc).__name__}: {adapter_exc}"

                if cls == "INFRA_TRANSIENT":
                    attempt = self._transient_retries.get(turn_key, 0) + 1
                    self._transient_retries[turn_key] = attempt
                    base = _TRANSIENT_BACKOFF_S[min(attempt - 1, len(_TRANSIENT_BACKOFF_S) - 1)]
                    jitter = 0.8 + 0.4 * float(self._rand())
                    delay = round(base * jitter, 3)
                    ra = errors.extract_retry_after_s(room_err, cap=300.0)
                    if ra is not None and ra > delay:
                        delay = float(ra)
                    elapsed = self._transient_elapsed.get(turn_key, 0.0) + delay
                    self._log_jsonl(
                        "provider_error",
                        turn_key,
                        cls=cls,
                        subtype=subtype,
                        status_code=err_code,
                        attempt=attempt,
                        session=cur_sid or None,
                        message=err_msg,
                    )
                    if elapsed > _TRANSIENT_TOTAL_CAP_S:
                        await self._enter_or_update_pause(
                            room_id, turn_key, "INFRA_FATAL", "transient_exhausted", tools, recorder.settled
                        )
                        return
                    self._transient_elapsed[turn_key] = elapsed
                    self._log_jsonl(
                        "retry_scheduled",
                        turn_key,
                        cls=cls,
                        subtype=subtype,
                        status_code=err_code,
                        attempt=attempt,
                        delay_s=delay,
                        session=cur_sid or None,
                    )
                    if not recorder.settled:
                        await tools.no_reply("infra_retry")
                    self._spawn_bg(
                        self._delayed_infra_retry(
                            delay,
                            room_id,
                            last,
                            participants_msg,
                            contacts_msg,
                            tools_override=(tools if self._rest is None else None),
                        )
                    )
                    return

                if cls == "INFRA_FATAL":
                    self._log_jsonl(
                        "provider_error",
                        turn_key,
                        cls=cls,
                        subtype=subtype,
                        status_code=err_code,
                        session=cur_sid or None,
                        message=err_msg,
                    )
                    await self._enter_or_update_pause(
                        room_id, turn_key, cls, subtype, tools, recorder.settled
                    )
                    return

                if cls == "CONTEXT_OVERFLOW":
                    self._log_jsonl(
                        "provider_error",
                        turn_key,
                        cls=cls,
                        subtype=subtype,
                        status_code=err_code,
                        session=cur_sid or None,
                        message=err_msg,
                    )
                    self._force_fresh_session.add(room_id)
                    self._context_rotation_rooms.add(room_id)
                    self._log_jsonl("fresh_session", turn_key, cls=cls, subtype=subtype, session=cur_sid or None)
                elif cls == "MODEL_ERROR":
                    if room_err is not None:
                        self._log_jsonl(
                            "provider_error",
                            turn_key,
                            cls=cls,
                            subtype=subtype,
                            status_code=err_code,
                            session=cur_sid or None,
                            message=err_msg,
                        )
                    self._last_finish_length_rooms.discard(room_id)
                    reinject_delay_s = 3.0
                elif cls == "ABORTED":
                    self._log_jsonl(
                        "provider_error",
                        turn_key,
                        cls=cls,
                        subtype=subtype,
                        session=cur_sid or None,
                        message=err_msg,
                    )

            dec = self._run_outbox_hook(
                "--turn-key",
                turn_key,
                "--tool-calls-json",
                json.dumps(recorder.calls),
            )
            decision = dec.get("decision")

            async def _maybe_finish_resume(settled_flag: bool) -> None:
                self._transient_retries.pop(turn_key, None)
                self._transient_elapsed.pop(turn_key, None)
                if is_pause_probe:
                    pause_doc = self._read_pause()
                    self._clear_pause()
                    since = _ts_to_epoch((pause_doc or {}).get("since"), float(self._now()))
                    mins = max(0, int(round((float(self._now()) - since) / 60.0)))
                    self._log_jsonl("resume", turn_key, session=cur_sid or None)
                    notice = f"[INFRA] {self._seat} resumed after {mins} min"
                    await self._post_notice(room_id, tools, notice, settled=settled_flag)

            if decision == "CONFIRMED":
                self._log_jsonl("confirm", turn_key, session=cur_sid or None)
                await _maybe_finish_resume(True)
                self._log_jsonl("turn_end", turn_key, session=cur_sid or None)
                if self._seat == "lead-architect":
                    slot_now = outbox.get_slot(self._seat) or {}
                    queue_check_after.append(str(slot_now.get("message") or ""))
                return

            if decision == "DEFER_WAIT":
                if not recorder.settled:
                    await tools.no_reply("deferred_job_waiting")
                await _maybe_finish_resume(True)
                self._log_jsonl("turn_end", turn_key, session=cur_sid or None)
                return

            if decision == "SETTLE_NO_REPLY":
                if not recorder.settled:
                    await tools.no_reply("slot_no_reply")
                await _maybe_finish_resume(True)
                self._log_jsonl("turn_end", turn_key, session=cur_sid or None)
                return

            if decision in ("POST_SLOT", "EMERGENCY"):
                to_target = dec.get("to") or ""
                msg = dec.get("message") or ""
                commit = dec.get("commit")
                if msg and to_target:
                    if not recorder.settled:
                        await self._post_via_tools(
                            tools,
                            to_target,
                            msg,
                            turn_key=turn_key,
                            commit=str(commit or ""),
                            room_id=room_id,
                        )
                    else:
                        await self._post_unsolicited(room_id, to_target, msg, turn_key=turn_key, commit=str(commit or ""))
                    self._log_jsonl("emergency" if decision == "EMERGENCY" else "post", turn_key, session=cur_sid or None)
                    if commit:
                        self._run_outbox_hook("--confirm", commit)
                        self._log_jsonl("confirm", turn_key, session=cur_sid or None)
                if decision == "POST_SLOT":
                    await _maybe_finish_resume(True)
                self._log_jsonl("turn_end", turn_key, session=cur_sid or None)
                if self._seat == "lead-architect":
                    queue_check_after.append(msg or "")
                return

            if decision == "REINJECT":
                self._log_jsonl("reinject", turn_key, delay_s=reinject_delay_s, session=cur_sid or None)
                if not recorder.settled:
                    await tools.no_reply("reinject_pending")
                self._spawn_bg(
                    self._delayed_reinject(
                        room_id,
                        last,
                        participants_msg,
                        contacts_msg,
                        delay_s=reinject_delay_s,
                    )
                )
                return
