#!/usr/bin/env python3
"""Structural + genericity + invariant-coverage lint for mandates/*.md."""
import re
import sys

sys.path.insert(0, "/home/claude/work/tools")
import tokcount as t  # noqa: E402

FILES = ["lead-architect", "core-builder", "gate-verifier"]
BASE = "/home/claude/work/out/mandates/"

# Domain-ish words that would fail the organizer's "Mandate Test" (task-specific nouns,
# endpoints, entities, error codes, data schemas). Factory vocabulary is allowed.
DOMAIN = r"\b(user|users|account|login|password|email|payment|invoice|order(?!_)|orders|cart|product|customer|booking|inventory|balance|budget|expense|transaction|ledger-line|todo|item|items|profile|session|token(?!s\b)|api/|/health|/api|404|500|200|401|403|crud|sqlite|postgres|redis)\b"

INVARIANTS = {
    "header STAGE": r"^STAGE: <n>",
    "header WORK_ORDER_ID": r"^WORK_ORDER_ID: ",
    "header ATTEMPT k/3": r"^ATTEMPT: <k>/3",
    "header COMMIT_SHA": r"^COMMIT_SHA: ",
    "header ARTIFACTS": r"^ARTIFACTS: ",
    "header ACTION_REQUIRED": r"^ACTION_REQUIRED: ",
    "single band_send_message": r"exactly ONE band_send_message",
    "single mention": r"exactly ONE mention",
    "no ACK-only": r"ACK-only",
    "no plain-text ending": r"plain text",
    "idempotent KEY + REPLAY tag": r"REPLAY: <HEAD short sha>",
    "band_no_reply exception": r"band_no_reply",
    "stale guard (current)": r"current in plan/state\.json",
    "git = shared state (event commit)": r"One event commit",
    "recall-breaker verbatim": r"If you write 'I think', 'I recall', or 'wait' twice about code state, stop thinking immediately and read or execute with a tool\.",
    "timeout 120s": r"timeout 120s",
    "background detach": r">/tmp/bg\.log 2>&1 </dev/null &",
    "output ≤4,000 chars": r"≤4,000 chars",
    "no-progress breaker (20 calls)": r"20 (tool )?calls",
    "identical call twice": r"identical call twice",
    "no room creation": r"create rooms",
    "no BAND memory/files": r"BAND memory/file storage",
    "no history rewrite": r"amend, rebase, squash",
    "no --no-verify": r"--no-verify",
    "credentials": r"credentials",
    "bookend heading": r"^## BOOKEND",
}
ROLE = {
    "lead-architect": {
        "interventions ≤5": r"interventions already 5",
        "REPAIR_CAP/INFRA → STAGE_BLOCKED": r"REPAIR_CAP/INFRA",
        "freeze via plan/frozen": r"append stage-<n>/ to plan/frozen",
        "verified ACCEPT before freeze": r"valid only if review/VERDICT\.md",
        "human only for STAGE_DONE/BLOCKED": r"human except for STAGE_DONE/STAGE_BLOCKED",
        "no questions to human": r"Ask the human anything",
        "re-slice ≤3 WOs": r"re-slice into ≤3 smaller WOs",
    },
    "core-builder": {
        "never read verification/": r"Never read verification/",
        "anti-gaming": r"skip/xfail",
        "3 reflections": r"≤3 fix-and-rerun reflections",
        "ATTEMPT k/3 kept": r"keep their ATTEMPT",
        "offline boot constraints": r"--network none --cpus 2 --memory 2g",
        "PORT binding": r"0\.0\.0\.0:\$PORT",
        "CDN ban list": r"cdn\.tailwindcss\.com.*fonts\.googleapis\.com.*fonts\.gstatic\.com.*unpkg\.com.*jsdelivr\.net.*cdnjs\.cloudflare\.com.*esm\.sh.*code\.jquery\.com.*next/font/google",
        "CSP self": r"default-src 'self'",
        "carry-forward copy": r"copy stage-<n-1>/ to stage-<n>/",
        "evidence-first": r"EVIDENCE: <cmd> → exit <code>",
    },
    "gate-verifier": {
        "tests before source": r"stage-\*/ only after this stage's tests are committed",
        "ledger-only tests": r"From plan/ledger-stage-<n>\.md only",
        "clean git archive": r"clean git archive",
        "--no-cache": r"--no-cache",
        "Phase A --network none": r"Phase A: --network none --cpus 2 --memory 2g -e PORT=8080",
        "in-namespace probe / no host -p": r"in-namespace probe",
        "Phase B --internal": r"Phase B: --internal network",
        "zero external requests": r"zero external requests",
        "static CDN scan": r"static_cdn_scan",
        "diff audit anti-gaming": r"diff_audit \(runner/config edits, skip/xfail, exit-0, hardcoded literals",
        "mutation 2–3": r"2–3 seeded faults",
        "3 attempts/WO → escalate": r"REJECT escalates at k = 3",
        "signature/tree breaker": r"repeated SIGNATURE or TREE",
        "6 REPAIRs/stage budget": r"after 6 REPAIRs this stage",
        "VERDICT YAML exit_codes": r"^exit_codes: \{diff_audit: 0, static_cdn_scan: 0, docker_build: 0, airgap_boot_none: 0, isolated_suite: 0, mutation_smoke: 0\}",
        "VERDICT YAML metrics": r"^metrics: \{tests_passed",
        "REJECT body ≤1,200 tokens": r"≤1,200 tokens",
        "≤5 defects": r"≤5 numbered defects",
    },
}


def first_line(lines, pattern):
    rx = re.compile(pattern, re.M)
    for i, ln in enumerate(lines, 1):
        if rx.search(ln):
            return i
    return None


ok = True
for name in FILES:
    text = open(BASE + name + ".md", encoding="utf-8").read()
    lines = text.splitlines()
    e = t.estimate(text)
    mid = t.estimate_mid(text)
    print(f"\n=== {name}.md  lines={len(lines)} words={e['words']} chars={e['chars']}  tokens: c40={e['c40']} mid={mid} c35={e['c35']} hi={e['heur']}")
    # first-30-lines rule
    own = first_line(lines, r"^## 1\. Ownership")
    nev = first_line(lines, r"^## 2\. NEVER")
    hand = first_line(lines, r"^## 3\. Handoff")
    sec4 = first_line(lines, r"^## 4\.")
    last_handoff_line = sec4 - 1
    print(f"  Ownership@{own}  NEVER@{nev}  Handoff@{hand}..{last_handoff_line}  -> first-30 rule: {'PASS' if last_handoff_line <= 30 else 'FAIL'}")
    ok &= last_handoff_line <= 30
    # bookend rule: heading followed by exactly 6 numbered lines, file ends
    b = first_line(lines, r"^## BOOKEND")
    tail = lines[b:]
    six = len(tail) == 6 and all(re.match(rf"^{i}\. ", tail[i - 1]) for i in range(1, 7))
    print(f"  BOOKEND@{b}: {len(tail)} item lines, numbered 1-6 & EOF -> {'PASS' if six else 'FAIL'}")
    ok &= six
    # budget
    inrange = 800 <= mid <= 1500 and e["heur"] <= 2000
    print(f"  budget 800–1,500 (central) & hard cap 2,000 (pessimistic): {'PASS' if inrange else 'FAIL'}")
    ok &= inrange
    # genericity
    ALLOW = re.compile(r"work[ -]orders?|in order|\d,\d{3}", re.I)
    hits = [(i, m.group(0)) for i, ln in enumerate(lines, 1) for m in re.finditer(DOMAIN, ALLOW.sub(" ", ln), re.I)]
    print(f"  domain-term hits: {hits if hits else 'none'}")
    ok &= not hits
    # invariants
    missing = []
    for label, pat in {**INVARIANTS, **ROLE[name]}.items():
        ln = first_line(lines, pat)
        if ln is None:
            missing.append(label)
    print(f"  invariants checked: {len(INVARIANTS) + len(ROLE[name])}, missing: {missing if missing else 'none'}")
    ok &= not missing

print("\nOVERALL:", "PASS" if ok else "FAIL")
