"""V1.3.4 T9: the DISPATCH task inlines a spec whole or gives a read plan that covers every line;
never a truncated copy. No "6-12 REQs across 2-4 WOs" hint; large ledgers parse fast."""
import os
import re
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfturn import engine  # noqa: E402
from dfturn.plan import parse_ledger, parse_wo, validate_dispatch_plan  # noqa: E402

SPECS = {
    "wd-pocketful-s1": "/home/wsl/df-audit-bridge/refs/dark-factory-wearedevs/pocketful/spec/stage-1.md",
    "sf-dossier-s1": "/mnt/c/Users/renal/.gemini/antigravity/brain/9313b9dc-a3c3-4434-9299-6661abe70aa2/"
                     "scratch/sf-buildathon-2026/challenges/dossier/spec/stage-1.md",
    "tlv-dispatch-s1": "/home/wsl/df-audit-bridge/refs/tlv-buildathon-2026/challenges/dispatch/spec/stage-1.md",
}


def _synthetic_spec():
    parts = ["# Demo — Stage 1", "", "Intro line."]
    for s in range(1, 13):
        parts += ["", f"## {s}. Section {s}", ""]
        parts += [f"- rule {s}.{i}: the service must return field_{i}" for i in range(1, 30 if s != 7 else 330)]
        if s == 3:
            parts += ["```", "# not a heading inside a fence", "```"]
    return "\n".join(parts) + "\n"


def _covered(plan, total, max_lines):
    assert plan[0][0] == 1 and plan[-1][1] == total
    for (s1, e1, _), (s2, _e2, _t) in zip(plan, plan[1:]):
        assert s2 == e1 + 1
    assert all(e - s + 1 <= max_lines for s, e, _ in plan)


def test_read_plan_covers_every_line_and_starts_at_headings():
    text = _synthetic_spec()
    total = len(text.rstrip("\n").split("\n"))
    plan = engine._spec_read_plan(text, 140)
    _covered(plan, total, 140)
    lines = text.split("\n")
    heads = {i for i, l in enumerate(lines, 1) if l.startswith("## ")}
    long_start = next(i for i, l in enumerate(lines, 1) if l == "## 7. Section 7")
    for s, e, ts in plan:
        assert s == 1 or s in heads or long_start < s <= long_start + 330, (s, e)
    titles = [t for _, _, ts in plan for t in ts]
    assert titles[0] == "Demo — Stage 1" and "7. Section 7" in titles
    assert "not a heading inside a fence" not in " ".join(titles)


def _task(body, stage=1, src=None):
    task, nxt = engine._build_task_block("/nonexistent", "DISPATCH", stage, None, "PLAN", 1,
                                         {"dispatch_body": body, "dispatch_source": src})
    return task, engine._format_work("DISPATCH", stage, "PLAN", 1, task, nxt)


def test_small_dispatch_is_inlined_whole():
    body = "Build a tiny service.\nGET /health returns 200."
    task, text = _task(body)
    assert task.endswith("Dispatch:\n" + body)
    assert "inlined in full below" in task and "Read plan" not in task
    assert "[truncated" not in text


@pytest.mark.parametrize("name", list(SPECS) + ["synthetic"])
def test_large_spec_gets_a_full_read_plan_and_no_truncation(name):
    if name == "synthetic":
        body = _synthetic_spec()
    else:
        if not os.path.isfile(SPECS[name]):
            pytest.skip("kickoff package absent")
        with open(SPECS[name], encoding="utf-8") as f:
            body = f.read()
    full = body.replace("\r\n", "\n").rstrip("\n")
    task, text = _task(full)
    assert "[truncated" not in text and len(text) <= 3780
    assert "It is NOT inlined" in task and "Dispatch:\n" not in task
    ranges = [(int(a), int(b)) for a, b in re.findall(r"\(lines (\d+)-(\d+)\)", task)]
    if not ranges:                                   # titles dropped: compact "a-b, c-d" form
        ranges = [(int(a), int(b)) for a, b in re.findall(r"(\d+)-(\d+)", task.split("Read plan:\n", 1)[1].split("\n", 1)[0])]
    total = len(full.split("\n"))
    assert ranges[0][0] == 1 and ranges[-1][1] == total
    assert all(b2 == a1 - 1 for (_, b2), (a1, _) in zip(ranges, ranges[1:]))
    assert all(b - a + 1 <= 150 for a, b in ranges)
    for m in re.finditer(r"offset=(\d+) limit=(\d+) \(lines (\d+)-(\d+)\)", task):
        off, lim, a, b = map(int, m.groups())
        assert off == a and lim == b - a + 1
    assert "6-12" not in task and "2-4 WOs" not in task and "no upper bound on REQ or WO count" in task


def test_huge_spec_falls_back_to_compact_ranges():
    body = "\n".join(f"## {i}. part\n" + "\n".join(f"line {i}.{j}" for j in range(60)) for i in range(400))
    task, text = _task(body)
    total = len(body.split("\n"))
    assert "[truncated" not in text
    assert f"reads of 140 lines: offset=1, 141, 281, ... up to line {total}" in task
    mid = "\n".join(body.split("\n")[:900])
    task, text = _task(mid)
    assert "[truncated" not in text and "Read plan:\n  " in task


def test_spec_file_source_line():
    src = {"path": "/home/wsl/kickoff/sf/stage-1.md", "bytes": 32734, "sha256": "ab" * 32}
    task, _ = _task(_synthetic_spec(), src=src)
    assert task.startswith("Dispatch source: SPEC_FILE stage-1.md (32734 B, sha256 abababababab)")


def test_ledger_with_150_reqs_parses_and_validates_fast():
    rows = ["INTERFACE: http", "HEALTH: /health", "REQUEST_LIMIT: none", "CONCURRENCY_LIMIT: none"]
    rows += [f'REQ-{i:03d} | NEW | GET /r/{i} returns field_{i} | status 200 and field_{i} | "field_{i} is returned"'
             for i in range(1, 151)]
    wos = [f"WO-{w:02d} | " + ", ".join(f"REQ-{i:03d}" for i in range(w * 3 - 2, w * 3 + 1)) + f" | part {w} | green"
           for w in range(1, 51)]
    t0 = time.perf_counter()
    ledger, errs = parse_ledger("\n".join(rows) + "\n")
    assert errs == [] and len(ledger["reqs"]) == 150
    parsed, werrs = parse_wo("\n".join(wos) + "\n")
    assert werrs == [] and len(parsed) == 50
    assert validate_dispatch_plan(ledger, parsed, set()) == []
    assert time.perf_counter() - t0 < 1.0
