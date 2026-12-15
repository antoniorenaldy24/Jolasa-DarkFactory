#!/usr/bin/env python3
"""29-b5 oracle K20a.1-K20a.4: stage spec + materials in handoffs (doc 29, commit T20a).

Each WORK turn runs in a fresh OpenCode session (adapter._ensure_session: one session per
distinct turn_key, no history replay), so every turn that needs the spec gets it again.

mode(action, wo, in_wo_map, craft_state, spec_chars, used_chars) -> "whole" | "pointer" | "none"
  * eligible: WRITE_TESTS (every wo, TESTS.r* included), REPAIR, BUILD when wo is a row of
    plan/stage-N/wo.md (never WO-POLISH / WO-SCORE-*), CRAFT_REVIEW unless craft_state == "RECHECK";
  * "none" when not eligible or the spec is absent/blank;
  * "whole" when spec_chars <= SPEC_EMBED_MAX and the whole block still fits MAX_HANDOFF_CHARS
    after the rest of the handoff (used_chars); never a truncated copy (engine.py V1.3.4 T9 rule);
  * otherwise "pointer".
Texts are [EXACT] (before handoff.sanitize_handoff, which then turns every at-sign into U+FF20).
The materials line lists names only (sorted as git ls-tree prints them), at most 30, for
WRITE_TESTS, BUILD (every wo), REPAIR and CRAFT_REVIEW.

Usage: handoff_spec_oracle.py --selftest
"""
from __future__ import annotations

import sys

SPEC_EMBED_MAX = 60000
MAX_HANDOFF_CHARS = 12 * (20000 - 200)      # = handoff.MAX_HANDOFF_CHARS at d5ba33e (237600)
MATERIALS_LIST_CAP = 30
ELIGIBLE = ("WRITE_TESTS", "BUILD", "REPAIR", "CRAFT_REVIEW")


def head_line(stage: int, n_lines: int) -> str:
    return (f"Stage spec - display copy of plan/stage-{stage}/dispatch.md ({n_lines} lines): a full-width "
            "＠ stands for the at-sign and [REDACTED-*] hides credential-shaped literals; the repo file is byte-exact.")


TAIL_LINE = "End of stage spec."


def pointer_line(stage: int, n_lines: int, n_chars: int) -> str:
    return (f"Stage spec: plan/stage-{stage}/dispatch.md ({n_lines} lines, {n_chars} chars) is too large to inline; "
            "read it whole with the read tool before acting.")


def materials_line(stage: int, names: list[str]) -> str | None:
    if not names:
        return None
    shown = names[:MATERIALS_LIST_CAP]
    more = f", ... (+{len(names) - len(shown)} more)" if len(names) > len(shown) else ""
    return f"Stage materials (read-only, plan/stage-{stage}/materials/): " + ", ".join(shown) + more


def craft_negative_space(stage: int) -> str:
    return (f"Negative-space check: compare stage-{stage}/ with the stage spec in the handoff and turn any "
            "normative rule it misses into a POLISH change.")


def eligible(action: str, wo: str, in_wo_map: bool, craft_state: str | None) -> bool:
    if action in ("WRITE_TESTS", "REPAIR"):
        return True
    if action == "BUILD":
        return in_wo_map and wo != "WO-POLISH" and not wo.startswith("WO-SCORE-")
    if action == "CRAFT_REVIEW":
        return craft_state != "RECHECK"
    return False


def mode(action: str, wo: str, in_wo_map: bool, craft_state: str | None, spec_chars: int, used_chars: int,
         n_lines: int = 1) -> str:
    if spec_chars <= 0 or not eligible(action, wo, in_wo_map, craft_state):
        return "none"
    block = len(head_line(1, n_lines)) + spec_chars + len(TAIL_LINE) + 3
    if spec_chars <= SPEC_EMBED_MAX and used_chars + block <= MAX_HANDOFF_CHARS:
        return "whole"
    return "pointer"


def materials_shown(action: str) -> bool:
    return action in ELIGIBLE


MODE_VECTORS = [
    ("H01", "WRITE_TESTS", "TESTS", False, None, 14000, 3000, "whole"),
    ("H02", "WRITE_TESTS", "TESTS.r1", False, None, 14000, 3000, "whole"),
    ("H03", "BUILD", "WO-01", True, None, 14000, 3000, "whole"),
    ("H04", "BUILD", "WO-02", True, None, 14000, 3000, "whole"),
    ("H05", "BUILD", "WO-POLISH", False, "POLISH_IN_PROGRESS", 14000, 3000, "none"),
    ("H06", "BUILD", "WO-SCORE-1", False, None, 14000, 3000, "none"),
    ("H07", "BUILD", "WO-SCORE-2", True, None, 14000, 3000, "none"),
    ("H08", "REPAIR", "WO-01", True, None, 14000, 3000, "whole"),
    ("H09", "CRAFT_REVIEW", "CRAFT", False, "IN_REVIEW", 14000, 3000, "whole"),
    ("H10", "CRAFT_REVIEW", "CRAFT", False, "RECHECK", 14000, 3000, "none"),
    ("H11", "VERIFY", "WO-01", True, None, 14000, 3000, "none"),
    ("H12", "ESCALATE", "WO-01", True, None, 14000, 3000, "none"),
    ("H13", "STAGE_DONE", "WO-01", True, None, 14000, 3000, "none"),
    ("H14", "WRITE_TESTS", "TESTS", False, None, 60000, 3000, "whole"),
    ("H15", "WRITE_TESTS", "TESTS", False, None, 60001, 3000, "pointer"),
    ("H16", "WRITE_TESTS", "TESTS", False, None, 0, 3000, "none"),
    ("H17", "WRITE_TESTS", "TESTS", False, None, 50000, 200000, "pointer"),
    ("H18", "BUILD", "WO-03", False, None, 14000, 3000, "none"),
    ("H19", "CRAFT_POLISH", "CRAFT", False, None, 14000, 3000, "none"),
    ("H20", "CRAFT_REVIEW", "CRAFT", False, None, 14000, 3000, "whole"),
]


def selftest() -> int:
    bad = 0
    for vid, act, wo, inmap, cst, chars, used, exp in MODE_VECTORS:
        got = mode(act, wo, inmap, cst, chars, used)
        if got != exp:
            print(f"FAIL {vid}: {got} != {exp}")
            bad += 1
    names = [f"m{i:02d}.csv" for i in range(35)]
    ml = materials_line(2, names)
    if not (ml.endswith(", ... (+5 more)") and ml.count(".csv") == 30 and ml.startswith("Stage materials (read-only, plan/stage-2/materials/): m00.csv")):
        print("FAIL materials cap")
        bad += 1
    if materials_line(1, []) is not None or materials_line(1, ["a.txt"]) != "Stage materials (read-only, plan/stage-1/materials/): a.txt":
        print("FAIL materials basic")
        bad += 1
    for act, exp in (("WRITE_TESTS", True), ("BUILD", True), ("REPAIR", True), ("CRAFT_REVIEW", True),
                     ("VERIFY", False), ("ESCALATE", False), ("STAGE_DONE", False), ("CRAFT_POLISH", False)):
        if materials_shown(act) != exp:
            print(f"FAIL materials_shown {act}")
            bad += 1
    if "@" in head_line(1, 3) or "＠" not in head_line(1, 3) or "@" in pointer_line(1, 3, 9) or "@" in craft_negative_space(1):
        print("FAIL at-sign in fixed text")
        bad += 1
    for s in (head_line(1, 3), TAIL_LINE, pointer_line(1, 3, 9), craft_negative_space(1)):
        k = s.split(":", 1)[0].strip().upper() if ":" in s else ""
        if k in ("STAGE", "WORK_ORDER_ID", "ATTEMPT", "COMMIT_SHA", "ARTIFACTS", "ACTION_REQUIRED", "REASON", "VIA"):
            print(f"FAIL header-like fixed line {s[:30]}")
            bad += 1
    if len(craft_negative_space(99)) > 160:
        print("FAIL craft sentence too long")
        bad += 1
    n = len(MODE_VECTORS) + 2 + 8 + 2 + 1
    print(f"handoff_spec_oracle: {n} checks, {bad} failures")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    print(__doc__)
    sys.exit(2)
