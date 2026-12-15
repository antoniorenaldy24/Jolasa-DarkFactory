#!/usr/bin/env python3
"""Doc 27 K16.3/K16.4 oracle: what bin/release-check may tell the craft seat about a run.

classify_startup(state, startup_text) -> code | None
    `state` is report.json["state"]; `startup_text` is the official harness `startup.log`.
    Only the FIRST line of startup.log is inspected (the rest is container or build output and
    is never classified, printed or stored). Returns one code of STARTUP_CODES, or None when
    the run did not end in a startup error.

extract(logs, stage, status, redact) -> list[str]
    `logs` maps file names found in the run's --out directory (after the stage N+1 purge) to
    their text. Only `stage-<k>.log` with 1 <= k <= stage is read; `stage-<k>.<kind>s.log`,
    probe files and anything else are ignored. Inside each log only lines AFTER the pytest
    header `=+ short test summary info =+` are considered, and only lines of the form
    `FAILED <nodeid>[ - <reason>]` or `ERROR <nodeid>[ - <reason>]`.
    A leading `challenges/<x>/test/` is removed from the nodeid. Each summary is
    `stage-<k> <FAILED|ERROR> <nodeid>[ - <reason>]`, control characters become spaces,
    then `redact` is applied (the repo passes secretscan.redact(text, config=True)), then the
    line is cut to 200 characters (first 197 + "..."). Exact duplicates are dropped (first
    kept). At most 40 summaries. Statuses other than FAIL and CLAIMED_WITH_FAILURES -> [].

stdout_block(lines) -> str
    The block release-check prints LAST on stdout ("" when lines is empty): a header
    `FAILURE_SUMMARIES: <n>`, the first 10 lines each prefixed by two spaces, then
    `  (+<n-10> more not shown)` when n > 10. Always <= 2,400 characters.

usage: python3 -B -I release_summary_oracle.py --selftest
"""
from __future__ import annotations

import re
import sys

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
MAX_LINES = 40
MAX_CHARS = 200
SHOW = 10
BLOCK_LIMIT = 2400


def classify_startup(state, startup_text):
    if state != "error":
        return None
    first = (startup_text or "").split("\n", 1)[0]
    for needle, code in _STARTUP_RULES:
        if needle in first:
            return code
    return "harness_error"


def _cut(line):
    return line if len(line) <= MAX_CHARS else line[: MAX_CHARS - 3] + "..."


def extract(logs, stage, status, redact=lambda s: s):
    if status not in ("FAIL", "CLAIMED_WITH_FAILURES"):
        return []
    per_stage = {}
    for name, text in (logs or {}).items():
        m = LOG_RX.match(name)
        if not m:
            continue
        k = int(m.group(1))
        if 1 <= k <= stage:
            per_stage[k] = text or ""
    out = []
    seen = set()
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


def stdout_block(lines):
    if not lines:
        return ""
    rows = [f"FAILURE_SUMMARIES: {len(lines)}"] + ["  " + l for l in lines[:SHOW]]
    if len(lines) > SHOW:
        rows.append(f"  (+{len(lines) - SHOW} more not shown)")
    block = "\n".join(rows)
    assert len(block) <= BLOCK_LIMIT
    return block


# ---------------------------------------------------------------- vectors
def _log(*summary, pre=("$ docker run ...", "F.F", "")):
    return "\n".join(list(pre) + ["=========================== short test summary info ============================"] + list(summary) + ["2 failed, 1 passed in 0.31s"]) + "\n"


STARTUP_VECTORS = [
    ("S01", "completed", "", None),
    ("S02", "running", "docker build failed:\nboom", None),
    ("S03", "error", "no Dockerfile at /x/stage-1/Dockerfile\n", "no_dockerfile"),
    ("S04", "error", "docker build failed:\nStep 3/7 : RUN make\nmake: *** [all] Error 2\n", "docker_build_failed"),
    ("S05", "error", "container exited before becoming healthy.\n--- container logs (df-svc-1) ---\nTraceback ...\n", "container_exited_early"),
    ("S06", "error", "service did not serve 200 {'status':'ok'} at http://127.0.0.1:5/health within 60s (last: 200 but body was 'ok')\n--- container logs ---\n", "health_not_ready"),
    ("S07", "error", "service did not become healthy at http://df-svc-1:8080 within 60s (last: not ready)\nlogs\n", "health_not_ready"),
    ("S08", "error", "docker run failed: Error response from daemon\n", "docker_run_failed"),
    ("S09", "error", "conformance sources changed during the check; rerun with a stable release\n", "suite_changed"),
    ("S10", "error", "some other failure\ndocker build failed: (only on line 2)\n", "harness_error"),
    ("S11", "error", "", "harness_error"),
    ("S12", None, "docker build failed:", None),
]

_L1 = _log("FAILED challenges/trk/test/stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
           "ERROR challenges/trk/test/stage_1/test_b.py::test_two - fixture 'x' not found")
_L2 = _log("FAILED challenges/trk/test/stage_2/test_c.py::test_three",
           "FAILED challenges/trk/test/stage_1/test_a.py::test_one - AssertionError: assert 401 == 200")
_L3 = _log("FAILED challenges/trk/test/stage_3/test_probe.py::test_next - NEXT_STAGE_CANARY")
_LONG = _log("FAILED stage_1/test_long.py::test_long - " + "y" * 400)
_NOHDR = "FAILED stage_1/test_x.py::test_x - no summary header above\n"
_CTRL = _log("FAILED stage_1/test_c.py::test_ctrl - a\x1bb\x07c")
_MANY = _log(*[f"FAILED stage_1/test_m.py::test_{i:02d} - e{i}" for i in range(55)])
_NOISE = _log("ERROR stage_1/test_e.py - ImportError while importing test module",
              "  FAILED indented lines are ignored",
              "XFAIL stage_1/test_x.py::test_x - reason",
              "FAILED")

EXTRACT_VECTORS = [
    # (id, logs, stage, status, expected)
    ("E01", {"stage-1.log": _L1, "stage-2.log": _L2, "stage-3.log": _L3}, 2, "FAIL", [
        "stage-1 FAILED stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
        "stage-1 ERROR stage_1/test_b.py::test_two - fixture 'x' not found",
        "stage-2 FAILED stage_2/test_c.py::test_three",
        "stage-2 FAILED stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
    ]),
    ("E02", {"stage-1.log": _L1, "stage-2.log": _L2}, 2, "CLAIMED_WITH_FAILURES", [
        "stage-1 FAILED stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
        "stage-1 ERROR stage_1/test_b.py::test_two - fixture 'x' not found",
        "stage-2 FAILED stage_2/test_c.py::test_three",
        "stage-2 FAILED stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
    ]),
    ("E03", {"stage-1.log": _L1}, 1, "PASS", []),
    ("E04", {"stage-1.log": _L1}, 1, "OVERSHOOT", []),
    ("E05", {"stage-1.log": _L1}, 1, "ERROR", []),
    ("E06", {"stage-1.log": _L1}, 1, "UNAVAILABLE", []),
    ("E07", {"stage-1.log": _L1, "stage-1.checks.log": _L3, "probe.log": _L3, "startup.log": _L3}, 1, "FAIL", [
        "stage-1 FAILED stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
        "stage-1 ERROR stage_1/test_b.py::test_two - fixture 'x' not found",
    ]),
    ("E08", {"stage-1.log": _LONG}, 1, "FAIL", ["stage-1 FAILED stage_1/test_long.py::test_long - " + "y" * 148 + "..."]),
    ("E09", {"stage-1.log": _NOHDR}, 1, "FAIL", []),
    ("E10", {"stage-1.log": _CTRL}, 1, "FAIL", ["stage-1 FAILED stage_1/test_c.py::test_ctrl - a b c"]),
    ("E11", {"stage-1.log": _MANY}, 1, "FAIL", [f"stage-1 FAILED stage_1/test_m.py::test_{i:02d} - e{i}" for i in range(40)]),
    ("E12", {"stage-1.log": _NOISE}, 1, "FAIL", ["stage-1 ERROR stage_1/test_e.py - ImportError while importing test module"]),
    ("E13", {"stage-2.log": _L2, "stage-1.log": _L1}, 1, "FAIL", [
        "stage-1 FAILED stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
        "stage-1 ERROR stage_1/test_b.py::test_two - fixture 'x' not found",
    ]),
    ("E14", {"stage-1.log": _L1 + _L1}, 1, "FAIL", [
        "stage-1 FAILED stage_1/test_a.py::test_one - AssertionError: assert 401 == 200",
        "stage-1 ERROR stage_1/test_b.py::test_two - fixture 'x' not found",
    ]),
    ("E15", {"stage-01.log": _L1, "stage-1.log.bak": _L1}, 1, "FAIL", []),
]


def _selftest():
    bad = []
    for vid, state, text, exp in STARTUP_VECTORS:
        if classify_startup(state, text) != exp:
            bad.append(vid)
    for vid, logs, stage, status, exp in EXTRACT_VECTORS:
        got = extract(logs, stage, status)
        if got != exp:
            bad.append(vid)
        if any(len(x) > MAX_CHARS for x in got) or len(got) > MAX_LINES:
            bad.append(vid + "-limits")
        if "NEXT_STAGE_CANARY" in "\n".join(got):
            bad.append(vid + "-leak")
    many = extract(EXTRACT_VECTORS[10][1], 1, "FAIL")
    blk = stdout_block(many)
    if not blk.startswith("FAILURE_SUMMARIES: 40\n") or not blk.endswith("  (+30 more not shown)") or blk.count("\n") != 11:
        bad.append("B01")
    if stdout_block([]) != "":
        bad.append("B02")
    worst = stdout_block(["z" * 200] * 40)
    if len(worst) > BLOCK_LIMIT:
        bad.append("B03")
    # the redact hook runs before the 200-char cut
    red = extract({"stage-1.log": _log("FAILED stage_1/t.py::t - " + "q" * 190 + "SECRETX")}, 1, "FAIL",
                  redact=lambda s: s.replace("SECRETX", "[R]"))
    if "SECRETX" in red[0] or len(red[0]) > MAX_CHARS:
        bad.append("R01")
    n = len(STARTUP_VECTORS) + len(EXTRACT_VECTORS) + 4
    print(f"release_summary_oracle: {n} checks, {len(bad)} mismatches {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    print(__doc__)
    sys.exit(2)
