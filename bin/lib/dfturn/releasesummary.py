"""Failure summary extraction, startup classification, and hook node-id extraction for bin/release-check."""
from __future__ import annotations

import re
from typing import Callable

STARTUP_CODES = (
    "no_dockerfile",
    "docker_build_failed",
    "container_exited_early",
    "health_not_ready",
    "docker_run_failed",
    "suite_changed",
    "harness_error",
)
_STARTUP_RULES = (
    ("no Dockerfile at", "no_dockerfile"),
    ("docker build failed", "docker_build_failed"),
    ("container exited before becoming healthy", "container_exited_early"),
    ("did not serve 200", "health_not_ready"),
    ("did not become healthy", "health_not_ready"),
    ("docker run failed", "docker_run_failed"),
    ("conformance sources changed", "suite_changed"),
)
SUMMARY_HEADER_RX = re.compile(r"^=+ short test summary info =+$")
LINE_RX = re.compile(r"^(FAILED|ERROR) (\S+)(?: - (.*))?$")
PREFIX_RX = re.compile(r"^challenges/[^/]+/test/")
LOG_RX = re.compile(r"^stage-([1-9][0-9]*)\.log$")
CTRL_RX = re.compile(r"[\x00-\x1f\x7f]")
SIDECAR_LINE_RX = re.compile(r"^stage-[1-9][0-9]* (?:FAILED|ERROR) (\S+)(?: - .*)?$")

MAX_LINES = 40
MAX_CHARS = 200
SHOW = 10
BLOCK_LIMIT = 2400


def classify_startup(state: object, startup_text: str | None) -> str | None:
    if state != "error":
        return None
    first = (startup_text or "").split("\n", 1)[0]
    for needle, code in _STARTUP_RULES:
        if needle in first:
            return code
    return "harness_error"


def _cut(line: str) -> str:
    return line if len(line) <= MAX_CHARS else line[: MAX_CHARS - 3] + "..."


def extract(
    logs: dict[str, str] | None,
    stage: int,
    status: str,
    redact: Callable[[str], str] = lambda s: s,
) -> list[str]:
    if status not in ("FAIL", "CLAIMED_WITH_FAILURES"):
        return []
    per_stage: dict[int, str] = {}
    for name, text in (logs or {}).items():
        m = LOG_RX.match(name)
        if not m:
            continue
        k = int(m.group(1))
        if 1 <= k <= stage:
            per_stage[k] = text or ""
    out: list[str] = []
    seen: set[str] = set()
    for k in sorted(per_stage):
        in_summary = False
        for raw in per_stage[k].replace("\r\n", "\n").split("\n"):
            line = raw.rstrip()
            if SUMMARY_HEADER_RX.match(line):
                in_summary = True
                continue
            if not in_summary:
                continue
            m = LINE_RX.match(line)
            if not m:
                continue
            kind, nodeid, reason = m.group(1), PREFIX_RX.sub("", m.group(2)), m.group(3)
            text = f"stage-{k} {kind} {nodeid}" + (f" - {reason}" if reason else "")
            text = _cut(redact(CTRL_RX.sub(" ", text)))
            if text in seen:
                continue
            seen.add(text)
            out.append(text)
            if len(out) >= MAX_LINES:
                return out
    return out


def stdout_block(lines: list[str]) -> str:
    if not lines:
        return ""
    rows = [f"FAILURE_SUMMARIES: {len(lines)}"] + ["  " + ln for ln in lines[:SHOW]]
    if len(lines) > SHOW:
        rows.append(f"  (+{len(lines) - SHOW} more not shown)")
    block = "\n".join(rows)
    if len(block) > BLOCK_LIMIT:
        block = block[:BLOCK_LIMIT]
    return block


def forbidden_substrings(lines: list[str] | None) -> list[str]:
    """Derive forbidden test references from sidecar summary lines (K16.8)."""
    tokens: set[str] = set()
    for line in lines or []:
        if not isinstance(line, str):
            continue
        m = SIDECAR_LINE_RX.match(line.strip())
        if not m:
            continue
        nodeid = m.group(1)
        if not nodeid:
            continue
        tokens.add(nodeid)
        parts = nodeid.split("::")
        if parts[0]:
            tokens.add(parts[0])
        for comp in parts[1:]:
            if len(comp) >= 6:
                tokens.add(comp)
    return sorted(tokens)
