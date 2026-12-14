import asyncio
import base64
import datetime
import json
import os
import subprocess
import sys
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
from band_rest.types.chat_message_request import ChatMessageRequest
from band_rest.types.chat_message_request_mentions_item import (
    ChatMessageRequestMentionsItem,
)

from dfref import outbox
from dfref.atomic import read_json, write_json
from dfref.paths import SEATS, state_dir
from dfturn import secretscan
from dfturn.protocol import load_handle_map, matches_slot, resolve_band_handle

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


class ToolCallRecorder:
    def __init__(
        self,
        inner: Any,
        *,
        seat: str | None = None,
        turn_key: str | None = None,
        max_guard_rejections: int = 4,
        on_abort: Any = None,
    ) -> None:
        self._inner = inner
        self._seat = seat
        self._turn_key = turn_key
        self._max_guard_rejections = max_guard_rejections
        self._on_abort = on_abort
        self.calls: list[dict[str, Any]] = []
        self.settled: bool = False
        self.guard_rejections: int = 0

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
        res = await self._inner.send_message(out_content, mentions, attachment_ids=attachment_ids)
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

    async def execute_tool_call(self, name: str, arguments: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if any(frag in name for frag in MCP_DENIED_TOOL_FRAGMENTS):
            raise PermissionError(f"Tool {name} is denied by Dark Factory policy")
        call_args = arguments
        if name in ("band_send_message", "send_message") or name.endswith("_band_send_message"):
            content = arguments.get("content") or arguments.get("message") or ""
            slot = self._guard_send_message(content, _normalize_mentions(arguments.get("mentions")))
            call_args = self._verbatim_arguments(arguments, slot)
        elif name in ("band_no_reply", "no_reply") or name.endswith("_band_no_reply"):
            self._guard_no_reply()
        res = await self._inner.execute_tool_call(name, call_args, *args, **kwargs)
        self._record_if_settlement(name, call_args)
        return res

    async def execute_tool_call_structured(self, name: str, arguments: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if any(frag in name for frag in MCP_DENIED_TOOL_FRAGMENTS):
            raise PermissionError(f"Tool {name} is denied by Dark Factory policy")
        call_args = arguments
        if name in ("band_send_message", "send_message") or name.endswith("_band_send_message"):
            content = arguments.get("content") or arguments.get("message") or ""
            slot = self._guard_send_message(content, _normalize_mentions(arguments.get("mentions")))
            call_args = self._verbatim_arguments(arguments, slot)
        elif name in ("band_no_reply", "no_reply") or name.endswith("_band_no_reply"):
            self._guard_no_reply()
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

    async def _handle_message_update(self, room_state: Any, info: Any) -> None:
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

    async def _post_via_tools(self, tools: Any, to_target: str, message: str) -> None:
        hmap = load_handle_map()
        handle = resolve_band_handle(to_target, hmap)
        mentions = [{"handle": handle}] if handle else None
        await self._retry_band_send(lambda: tools.send_message(message, mentions=mentions))

    async def _post_unsolicited(self, room_id: str, to_target: str, message: str) -> None:
        rest = self.require_rest_client(self._rest)
        hmap = load_handle_map()
        handle = resolve_band_handle(to_target, hmap)
        mentions = [ChatMessageRequestMentionsItem(handle=handle)] if handle else []
        req = ChatMessageRequest(content=message, mentions=mentions)
        await self._retry_band_send(lambda: rest.agent_api_messages.create_agent_chat_message(room_id, message=req))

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

    async def _run_internal_reinject(
        self,
        room_id: str,
        msg: band.PlatformMessage,
        participants_msg: str | None = None,
        contacts_msg: str | None = None,
    ) -> None:
        internal_tools = await self._build_internal_tools(room_id)
        await self.on_turn(
            [msg],
            internal_tools,
            None,
            participants_msg,
            contacts_msg,
            is_session_bootstrap=False,
            room_id=room_id,
        )

    async def _delayed_reinject(
        self,
        room_id: str,
        msg: band.PlatformMessage,
        participants_msg: str | None = None,
        contacts_msg: str | None = None,
    ) -> None:
        await asyncio.sleep(1.5)
        await self._run_internal_reinject(room_id, msg, participants_msg, contacts_msg)

    async def _defer_poller_loop(self) -> None:
        defer_path = os.path.join(state_dir(), "defer", f"{self._seat}.json")
        while True:
            await asyncio.sleep(2.0)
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
                    except Exception:
                        pass

    async def startup_sweep(self) -> list[str]:
        posted: list[str] = []
        room_id = self._load_room_id()
        if not room_id:
            return posted
        for seat, slot in outbox.sweep([self._seat]):
            if seat != self._seat:
                continue
            to_target = slot.get("to") or ""
            msg = slot.get("message") or ""
            commit = slot.get("commit")
            if msg and to_target:
                await self._post_unsolicited(room_id, to_target, msg)
                if commit:
                    self._run_outbox_hook("--confirm", commit)
                    posted.append(commit)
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
        async with self._turn_lock:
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
            pre = self._run_preturn_hook(sender, last.id, last.content)
            outcome = pre.get("outcome")
            turn_key = pre.get("turn_key") or ""

            if outcome == "NO_REPLY":
                await tools.no_reply(pre.get("why") or "preturn_no_reply")
                return

            if outcome == "SEND":
                await self._post_via_tools(tools, pre.get("to") or "", pre.get("message") or "")
                if pre.get("commit"):
                    self._run_outbox_hook("--confirm", pre["commit"])
                return

            recorder = ToolCallRecorder(
                tools,
                seat=self._seat,
                turn_key=turn_key,
                max_guard_rejections=self._max_guard_rejections,
                on_abort=lambda reason: self._spawn_bg(self._abort_room_turn(room_id, reason)),
            )
            self._active_turn_key = turn_key
            self._active_preturn_output = pre.get("raw_output") or ""
            same_key_prior = bool(turn_key and self._session_turn_keys.get(room_id) == turn_key)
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
                if same_key_prior and room_id in self._force_fresh_session:
                    self._active_preturn_output = (
                        f"{self._active_preturn_output}\n\n"
                        f"[Fresh Session Rotation — Prior edits preserved on disk. Worktree status: {self._worktree_hint()}. "
                        "Inspect modified files directly instead of starting from scratch.]"
                    ).strip()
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
            except Exception:
                pass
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

            dec = self._run_outbox_hook(
                "--turn-key",
                turn_key,
                "--tool-calls-json",
                json.dumps(recorder.calls),
            )
            decision = dec.get("decision")

            if decision == "CONFIRMED":
                return

            if decision == "DEFER_WAIT":
                if not recorder.settled:
                    await tools.no_reply("deferred_job_waiting")
                return

            if decision == "SETTLE_NO_REPLY":
                if not recorder.settled:
                    await tools.no_reply("slot_no_reply")
                return

            if decision in ("POST_SLOT", "EMERGENCY"):
                to_target = dec.get("to") or ""
                msg = dec.get("message") or ""
                commit = dec.get("commit")
                if msg and to_target:
                    if not recorder.settled:
                        await self._post_via_tools(tools, to_target, msg)
                    else:
                        await self._post_unsolicited(room_id, to_target, msg)
                    if commit:
                        self._run_outbox_hook("--confirm", commit)
                return

            if decision == "REINJECT":
                if not recorder.settled:
                    await tools.no_reply("reinject_pending")
                self._spawn_bg(self._delayed_reinject(room_id, last, participants_msg, contacts_msg))
                return
