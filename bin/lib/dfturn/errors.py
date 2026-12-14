"""Provider error taxonomy, safe redaction, and structured JSONL event logging (V1.3.6 B2 T5).

Implements A2-5.1 (100% parity with 19-b2-fixtures/errors/classify_oracle.py on 26 cases)
and A2-5.7 (rotating RFC3339 UTC millisecond JSONL event log under $DF_STATE/logs/events/<seat>.jsonl).

Python 3.10.12 compatible, stdlib only.
"""
from __future__ import annotations

import datetime
import json
import os
import re
from typing import Any

from dfref.paths import state_dir
from dfturn import secretscan

CONTEXT_RX = re.compile(
    r"context (length|window)|maximum context|too many tokens|prompt is too long|"
    r"input is too long|exceeds the context",
    re.I,
)
NETWORK_RX = re.compile(
    r"\b(EAI_AGAIN|ENOTFOUND|ECONNRESET|ECONNREFUSED|ETIMEDOUT|EPIPE|EHOSTUNREACH|"
    r"ENETUNREACH)\b|socket hang up|fetch failed|network error|connection (reset|refused)",
    re.I,
)
TRANSIENT_402_REASONS = {"in_flight_budget_exhausted"}
UPSTREAM_CODES = {408, 500, 502, 503, 504} | set(range(520, 530))
URL_RX = re.compile(r"https?://[^\s'\"<>)\]]+", re.I)

VALID_EVENTS = frozenset({
    "turn_start",
    "turn_end",
    "provider_error",
    "retry_scheduled",
    "pause",
    "resume",
    "reinject",
    "emergency",
    "fresh_session",
    "post",
    "confirm",
    "sweep_post",
    "queue_advance",
    "queue_stop",
    "final_report",
    "preflight_infra",
    "handoff_reassembly_failed",
    "handoff_parts_missing",
})

DEFAULT_JSONL_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB


def normalize_error(err: Any) -> dict[str, Any] | None:
    """Convert an OpenCode error object (dict or Pydantic OpencodeErrorInfo) into a plain dict."""
    if err is None:
        return None
    if isinstance(err, dict):
        name = err.get("name")
        data = err.get("data")
        if name is None and not data:
            return None
        return {"name": name, "data": dict(data) if isinstance(data, dict) else {}}
    if getattr(err, "is_empty", False):
        return None
    name = getattr(err, "name", None)
    data = getattr(err, "data", None)
    if name is None and not data:
        return None
    return {"name": name, "data": dict(data) if isinstance(data, dict) else {}}


def _body(data: dict[str, Any]) -> dict[str, Any]:
    rb = data.get("responseBody")
    if isinstance(rb, str):
        try:
            rb = json.loads(rb)
        except ValueError:
            return {}
    return rb if isinstance(rb, dict) else {}


def _reason(data: dict[str, Any]) -> str:
    err = _body(data).get("error") or {}
    if not isinstance(err, dict):
        return ""
    md = err.get("metadata") or {}
    if not isinstance(md, dict):
        return ""
    for key in ("reason", "limit_source"):
        val = md.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def extract_status_code(err: dict[str, Any] | None) -> int | None:
    if not isinstance(err, dict):
        return None
    data = err.get("data") or {}
    if not isinstance(data, dict):
        return None
    code = data.get("statusCode")
    if isinstance(code, bool):
        return None
    if isinstance(code, (int, float, str)) and str(code).isdigit():
        return int(code)
    return None


def extract_retry_after_s(err: dict[str, Any] | None, *, cap: float = 300.0) -> float | None:
    """Extract numeric Retry-After seconds from responseHeaders (case-insensitive), capped at cap."""
    if not isinstance(err, dict):
        return None
    data = err.get("data") or {}
    if not isinstance(data, dict):
        return None
    headers = data.get("responseHeaders") or data.get("headers") or {}
    if not isinstance(headers, dict):
        return None
    for k, v in headers.items():
        if str(k).strip().lower() == "retry-after":
            try:
                sec = float(str(v).strip())
            except (TypeError, ValueError):
                return None
            if sec < 0:
                return 0.0
            return min(sec, float(cap))
    return None


def classify(err: dict[str, Any] | None) -> tuple[str, str]:
    """Pure provider error classifier (A2-5.1). Ordered rules; first match wins."""
    err = err or {}
    name = err.get("name") or ""
    data = err.get("data") or {}
    if not isinstance(data, dict):
        data = {}
    msg = str(data.get("message") or "")
    code = extract_status_code(err)
    if name == "MessageAbortedError":
        return "ABORTED", "aborted"
    if code == 402:
        reason = _reason(data)
        if reason in TRANSIENT_402_REASONS:
            return "INFRA_TRANSIENT", "in_flight_budget"
        return "INFRA_FATAL", "credits"
    if code in (401, 403) or name == "ProviderAuthError":
        return "INFRA_FATAL", "auth"
    if code == 429:
        return "INFRA_TRANSIENT", "rate_limit"
    if code in UPSTREAM_CODES:
        return "INFRA_TRANSIENT", "upstream"
    if code in (400, 413) and CONTEXT_RX.search(msg):
        return "CONTEXT_OVERFLOW", "context"
    if code is None and CONTEXT_RX.search(msg):
        return "CONTEXT_OVERFLOW", "context"
    if code is None and NETWORK_RX.search(msg):
        return "INFRA_TRANSIENT", "network"
    if data.get("isRetryable") is True:
        return "INFRA_TRANSIENT", "retryable"
    return "MODEL_ERROR", "model"


def redact_provider_text(text: Any, *, max_len: int = 300) -> str:
    """Redact credentials & replace URLs with <url>, truncated to max_len characters (A2-5.7)."""
    s = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    s = URL_RX.sub("<url>", s)
    s = secretscan.redact(s, config=True)
    if len(s) > max_len:
        s = s[:max_len]
    return s


def utc_rfc3339_ms(dt: datetime.datetime | None = None) -> str:
    """RFC3339 UTC timestamp with milliseconds (Python 3.10.12 compatible)."""
    now = dt if dt is not None else datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    else:
        now = now.astimezone(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def event_log_path(seat: str, *, base_state_dir: str | None = None) -> str:
    sd = base_state_dir if base_state_dir is not None else state_dir()
    return os.path.join(sd, "logs", "events", f"{seat}.jsonl")


def _rotate_if_needed(path: str, max_bytes: int) -> None:
    if max_bytes <= 0:
        return
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    if size < max_bytes:
        return
    for idx in (3, 2, 1):
        src = path if idx == 1 else f"{path}.{idx - 1}"
        dst = f"{path}.{idx}"
        if os.path.exists(src):
            try:
                os.replace(src, dst)
            except OSError:
                pass


def log_event(
    seat: str,
    event: str,
    turn_key: str = "",
    *,
    cls: str | None = None,
    subtype: str | None = None,
    status_code: int | None = None,
    attempt: int | None = None,
    delay_s: float | None = None,
    session: str | None = None,
    message: str | None = None,
    extra: dict[str, Any] | None = None,
    max_bytes: int = DEFAULT_JSONL_MAX_BYTES,
    base_state_dir: str | None = None,
) -> dict[str, Any]:
    """Append one structured JSONL event record with rotation at max_bytes (default 10 MiB)."""
    if event not in VALID_EVENTS:
        raise ValueError(f"invalid event name: {event!r}")
    rec: dict[str, Any] = {
        "ts": utc_rfc3339_ms(),
        "seat": seat,
        "event": event,
        "turn_key": str(turn_key or ""),
    }
    if cls is not None:
        rec["class"] = cls
    if subtype is not None:
        rec["subtype"] = subtype
    if status_code is not None:
        rec["status_code"] = int(status_code)
    if attempt is not None:
        rec["attempt"] = int(attempt)
    if delay_s is not None:
        rec["delay_s"] = round(float(delay_s), 3)
    if session is not None:
        rec["session"] = str(session)
    if message is not None:
        rec["message_redacted"] = redact_provider_text(message)
    if extra:
        for k, v in extra.items():
            if k not in rec and v is not None:
                rec[k] = redact_provider_text(v) if isinstance(v, str) else v

    path = event_log_path(seat, base_state_dir=base_state_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _rotate_if_needed(path, max_bytes)
    line = json.dumps(rec, sort_keys=False, ensure_ascii=True) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
    return rec

extract_retry_after = extract_retry_after_s
