#!/usr/bin/env python3
"""Export a concise Markdown evidence scorecard from committed Dark Factory stage artifacts
(and optional BAND room.json export) for judge inspection and submission slides."""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
from datetime import datetime
from typing import Any


STAGE_DIR_RX = re.compile(r"stage-(\d+)$")


def _load_json(path: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _collect_room_summary(room_path: str) -> dict[str, Any] | None:
    data = _load_json(room_path)
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        return None
    msgs = data["messages"]
    agent_times = []
    by_sender: dict[str, int] = {}
    for m in msgs:
        if not isinstance(m, dict):
            continue
        sender = str(m.get("senderName") or m.get("senderId") or "unknown")
        by_sender[sender] = by_sender.get(sender, 0) + 1
        if m.get("senderType") == "Agent":
            dt = _parse_iso(str(m.get("insertedAt") or ""))
            if dt is not None:
                agent_times.append(dt)
    duration_s = None
    if len(agent_times) >= 2:
        duration_s = max(0.0, (max(agent_times) - min(agent_times)).total_seconds())
    return {
        "room_title": (data.get("room") or {}).get("title") or os.path.basename(room_path),
        "total_messages": len(msgs),
        "agent_messages": len(agent_times),
        "duration_s": duration_s,
        "by_sender": by_sender,
    }


def build_scorecard(repo: str, room_paths: list[str] | None = None) -> str:
    plan_dir = os.path.join(repo, "plan")
    stages: list[int] = []
    if os.path.isdir(plan_dir):
        for entry in os.listdir(plan_dir):
            m = STAGE_DIR_RX.match(entry)
            if m and os.path.isfile(os.path.join(plan_dir, entry, "state.json")):
                stages.append(int(m.group(1)))
    stages.sort()

    lines = [
        "# JOLASA Dark Factory — Evidence Scorecard",
        "",
        f"- **Repository:** `{os.path.abspath(repo)}`",
        f"- **Stages Found:** {len(stages)} ({', '.join(f'Stage {s}' for s in stages) if stages else 'none'})",
        "",
    ]

    if room_paths:
        lines.extend(["## Room Telemetry", ""])
        for rp in room_paths:
            rs = _collect_room_summary(rp)
            if not rs:
                lines.append(f"- `{rp}`: unreadable or invalid BAND export")
                continue
            dur_txt = f"{rs['duration_s'] / 60.0:.2f} min ({rs['duration_s']:.1f}s)" if rs["duration_s"] is not None else "n/a"
            lines.append(
                f"- **{rs['room_title']}**: {rs['total_messages']} total messages "
                f"({rs['agent_messages']} agent turns) | Agent wall-clock span: {dur_txt}"
            )
        lines.append("")

    if not stages:
        lines.append("_No committed stage state found (`plan/stage-*/state.json`)._")
        return "\n".join(lines) + "\n"

    lines.extend([
        "## Per-Stage Gate & Craft Metrics",
        "",
        "| Stage | Status | Craft Review | WOs Accepted | Repairs | Interventions | Last Gate Tests | Mutants (M1/M2/M3) | UI Audit (375px) |",
        "| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ])

    for s in stages:
        st = _load_json(os.path.join(repo, f"plan/stage-{s}/state.json")) or {}
        rev = _load_json(os.path.join(repo, f"review/stage-{s}/state.json")) or {}
        ui = _load_json(os.path.join(repo, f"review/stage-{s}/ui-audit.json"))
        rec_paths = sorted(glob.glob(os.path.join(repo, f"review/stage-{s}/receipts/*.json")))
        last_rc = _load_json(rec_paths[-1]) if rec_paths else None

        wo_map = st.get("wo") or {}
        wo_order = st.get("wo_order") or []
        accepted_wos = sum(1 for w in wo_map.values() if isinstance(w, dict) and w.get("status") == "ACCEPTED")

        tests_str = "n/a"
        mut_str = "n/a"
        if isinstance(last_rc, dict):
            m = last_rc.get("metrics") or {}
            tot = int(m.get("tests_total") or 0)
            fail = int(m.get("tests_failed") or 0)
            tests_str = f"{max(0, tot - fail)}/{tot} ({last_rc.get('verdict', '?')})"
            muts = m.get("mutants") or {}
            if muts:
                mut_str = "/".join(str(muts.get(k, "-")) for k in ("M1", "M2", "M3"))
            if not ui and isinstance(m.get("ui_audit"), dict):
                ui = m["ui_audit"]

        ui_str = "cli/non-html"
        if isinstance(ui, dict) and ui.get("is_html"):
            ce = len(ui["console_errors"]) if isinstance(ui.get("console_errors"), list) else int(ui.get("console_errors") or 0)
            er = len(ui["external_requests"]) if isinstance(ui.get("external_requests"), list) else int(ui.get("external_requests") or 0)
            ui_str = (
                f"ctrl={ui.get('interactive_controls', 0)} "
                f"ov={ui.get('mobile_overflow_px', 0)}px "
                f"err={ce} ext={er}"
            )

        lines.append(
            f"| {s} | {st.get('status', '?')} | {st.get('craft_review', 'n/a')} | "
            f"{accepted_wos}/{len(wo_order)} | {rev.get('repairs_sent', 0)}/{rev.get('cap', 6)} | "
            f"{st.get('interventions', 0)}/{st.get('icap', 5)} | {tests_str} | {mut_str} | {ui_str} |"
        )

    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Export JOLASA Dark Factory evidence scorecard")
    ap.add_argument("--repo", default=".", help="Path to Dark Factory repository root")
    ap.add_argument("--room", action="append", default=[], help="Optional BAND room.json export(s)")
    ap.add_argument("--output", default="", help="Optional output markdown file path (prints to stdout if omitted)")
    args = ap.parse_args()

    md = build_scorecard(args.repo, args.room)
    if args.output:
        out_dir = os.path.dirname(os.path.abspath(args.output))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.output, "w", encoding="utf-8", newline="\n") as f:
            f.write(md)
        print(f"Wrote {args.output}")
    else:
        print(md, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
