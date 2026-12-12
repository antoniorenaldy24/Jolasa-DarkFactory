#!/usr/bin/env python3
"""Export OpenCode SQLite session token usage into the official Dark Factory `usage.json` schema.

Read-only on `opencode.db` (`mode=ro`), never touches credentials or writes transcripts:
only model ids, token counts (`input`, `cache_write`, `cache_read`, `output`), session counts,
and UTC ISO timestamps leave the machine.

Usage:
    python3 tools/export_usage.py <workspace> --out <repo>/usage.json
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import sys
import urllib.parse

DEFAULT_DB = os.path.expanduser("~/.local/share/opencode/opencode.db")


def _iso_utc(ms: int | float | str | None) -> str:
    if ms is None or ms == "":
        return ""
    try:
        val = float(ms)
    except (TypeError, ValueError):
        return ""
    if val > 1e12:
        val /= 1000.0
    dt = datetime.datetime.fromtimestamp(val, tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def collect_opencode_usage(
    workspace: str,
    *,
    db_path: str = DEFAULT_DB,
    workspace_label: str | None = None,
    include_cost: bool = False,
) -> dict:
    """Collect token usage from OpenCode's SQLite DB for all sessions in `workspace`."""
    norm_ws = os.path.realpath(workspace).rstrip("/")
    abs_ws = os.path.abspath(workspace).rstrip("/")
    targets = {norm_ws, abs_ws}
    label = workspace_label if workspace_label is not None else os.path.basename(abs_ws) or abs_ws

    if not os.path.isfile(db_path):
        return {"workspace": label, "sessions": 0, "models": {}}

    quoted_db = urllib.parse.quote(os.path.abspath(db_path), safe="/:")
    try:
        con = sqlite3.connect(f"file:{quoted_db}?mode=ro", uri=True)
    except sqlite3.Error:
        return {"workspace": label, "sessions": 0, "models": {}}
    try:
        cur = con.cursor()
        try:
            cur.execute("SELECT id, directory FROM session")
        except sqlite3.OperationalError:
            return {"workspace": label, "sessions": 0, "models": {}}
        matched_sids = []
        for sid, sdir in cur.fetchall():
            if not sdir:
                continue
            cleaned = str(sdir).rstrip("/")
            if cleaned in targets or os.path.realpath(cleaned).rstrip("/") in targets:
                matched_sids.append(sid)

        if not matched_sids:
            return {"workspace": label, "sessions": 0, "models": {}}

        placeholders = ",".join("?" for _ in matched_sids)
        try:
            cur.execute(
                f"""
                SELECT m.session_id,
                       json_extract(m.data, '$.modelID'),
                       COALESCE(json_extract(m.data, '$.tokens.input'), 0),
                       COALESCE(json_extract(m.data, '$.tokens.cache.write'), 0),
                       COALESCE(json_extract(m.data, '$.tokens.cache.read'), 0),
                       COALESCE(json_extract(m.data, '$.tokens.output'), 0),
                       COALESCE(json_extract(m.data, '$.tokens.reasoning'), 0),
                       COALESCE(json_extract(m.data, '$.cost'), 0.0),
                       m.time_created
                FROM message m
                WHERE m.session_id IN ({placeholders})
                  AND json_extract(m.data, '$.modelID') IS NOT NULL
                  AND json_extract(m.data, '$.tokens') IS NOT NULL
                """,
                matched_sids,
            )
        except sqlite3.OperationalError:
            return {"workspace": label, "sessions": 0, "models": {}}

        models: dict[str, dict] = {}
        model_sessions: dict[str, set[str]] = {}
        counted_sessions: set[str] = set()

        for sid, mid, inp, cw, cr, outp, reas, cost, ts in cur.fetchall():
            if not mid or str(mid).startswith("<"):
                continue
            mid = str(mid)
            counted_sessions.add(sid)
            model_sessions.setdefault(mid, set()).add(sid)
            iso = _iso_utc(ts)
            entry = models.setdefault(
                mid,
                {
                    "input": 0,
                    "cache_write": 0,
                    "cache_read": 0,
                    "output": 0,
                    "first": iso,
                    "last": iso,
                    "sessions": 0,
                },
            )
            entry["input"] += int(inp or 0)
            entry["cache_write"] += int(cw or 0)
            entry["cache_read"] += int(cr or 0)
            # Include reasoning tokens in output (billed as completion/output tokens)
            entry["output"] += int(outp or 0) + int(reas or 0)
            if include_cost:
                entry["cost_usd"] = round(float(entry.get("cost_usd", 0.0)) + float(cost or 0.0), 6)
            if iso:
                if not entry["first"] or iso < entry["first"]:
                    entry["first"] = iso
                if not entry["last"] or iso > entry["last"]:
                    entry["last"] = iso

        for mid, sids in model_sessions.items():
            models[mid]["sessions"] = len(sids)

        return {
            "workspace": label,
            "sessions": len(counted_sessions),
            "models": dict(sorted(models.items())),
        }
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Export OpenCode session token usage to official usage.json schema")
    ap.add_argument("workspace", help="Path to the sandbox workspace directory the agents worked in")
    ap.add_argument("--out", required=True, help="Output path (e.g. <repo>/usage.json)")
    ap.add_argument("--db", default=DEFAULT_DB, help="Path to opencode.db (opened read-only)")
    ap.add_argument("--workspace-label", default=None, help="Redacted workspace label (defaults to directory basename)")
    ap.add_argument("--include-cost", action="store_true", help="Include estimated cost_usd per model")
    args = ap.parse_args(argv)

    doc = collect_opencode_usage(
        args.workspace,
        db_path=args.db,
        workspace_label=args.workspace_label,
        include_cost=args.include_cost,
    )
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    for mid, entry in doc["models"].items():
        print(f"{mid}: {entry['output']:,} output tokens in {entry['sessions']} session(s)", file=sys.stderr)
    print(f"wrote {args.out} from {doc['sessions']} session(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
