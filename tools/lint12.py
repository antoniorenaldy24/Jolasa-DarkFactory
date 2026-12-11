#!/usr/bin/env python3
"""Mandate lint (V1.2.1, extended in V1.3.4): structure, genericity, invariant coverage."""
import os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import profile_lib as pl
import tokcount as t
_src = open(os.path.join(HERE, "lint.py")).read()
DOMAIN = re.search(r'^DOMAIN = r"(.*)"$', _src, re.M).group(1).replace(r"\b(user", r"(?<![,\d])\b(user")
BASE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "mandates") + "/"
COMMON = {
 "turn begin first (no paste)": r"First call: `bin/run begin -- bin/turn begin` \(it reads the inbound message itself; never paste it\)",
 "obey tool OUTCOME": r"Obey any OUTCOME a bin/\* tool prints",
 "single send / no_reply": r"band_send_message with TO as the only mention and MESSAGE verbatim",
 "band_no_reply": r"band_no_reply",
 "header STAGE": r"^STAGE: <n>$", "header WO": r"^WORK_ORDER_ID: ", "header ATTEMPT k/3": r"^ATTEMPT: <k>/3$",
 "header COMMIT_SHA": r"^COMMIT_SHA: <sha>$", "header ARTIFACTS": r"^ARTIFACTS: ", "header ACTION_REQUIRED": r"^ACTION_REQUIRED: ",
 "header REASON": r"^REASON: ", "never hand-write header": r"never hand-write one",
 "no ACK-only": r"ACK-only", "no plain text end": r"plain text", "no git writes": r"Run git write commands", "commit through bin/run": r"run `bin/run commit -- bin/turn commit",
 "recall-breaker verbatim": r"If you write 'I think', 'I recall', or 'wait' twice about code state, stop thinking immediately and read or execute with a tool\.",
 "timeout 120s": r"timeout 120s", "bg detach": r'>"\$TMPDIR/bg\.log" 2>&1 &', "≤4,000 chars": r"≤4,000 chars",
 "20-call breaker": r"20 tool calls", "no rooms": r"create rooms", "no BAND memory": r"BAND memory/file storage",
 "credentials": r"credentials", "bookend": r"^## BOOKEND",
}
ROLE = {
 "lead-architect": {"human only terminal": r"human only on STAGE_DONE and STAGE_BLOCKED", "no questions": r"Ask the human anything",
   "ASSUMPTION": r"ASSUMPTION-<xx>", "origin NEW/CHANGED/REMOVED/BASELINE": r"NEW, CHANGED, REMOVED or BASELINE", "reslice ≤3": r"≤3 smaller rows", "retest path": r"bin/turn commit --retest <REQ IDs>", "-c mode": r"bin/run <id> -c",
   "never verification/": r"never verification/", "mechanical cases off-model": r"handled by bin/turn and never reach you",
   "id reuse": r"CHANGED and REMOVED reuse the prior REQ id", "BASELINE carry-forward": r"bin/turn carries omitted ones forward verbatim",
   "spec from dispatch.md": r"plan/stage-N/dispatch\.md", "failing-tests map": r"failing-tests map", "retest only for wrong tests": r"only when the failing tests themselves are wrong"},
 "core-builder": {"never read verification": r"Never read verification/", "anti-gaming": r"skip/xfail", "3 reflections": r"At most 3 fix-and-rerun reflections",
   "offline boot": r"--network none --cpus 2 --memory 2g", "PORT": r"0\.0\.0\.0:\$PORT", "CDN ban": r"cdn\.tailwindcss\.com, unpkg\.com, fonts\.googleapis\.com, next/font/google", "commit via bin/run": r"bin/run commit -- bin/turn commit", "CSP": r"default-src 'self'",
   "preflight attachable": r"bin/run pre -- bin/preflight.*while it prints RUNNING", "vendor-fetch": r"bin/vendor-fetch", "rollback awareness": r"starts from the last accepted code", "HEALTH cli": r"or cli args", "vendored": r"vendor/", "VERDICT.md": r"review/VERDICT\.md"},
 "gate-verifier": {"black-box isolation": r"never stage-\*/ source, verification/lib/ or gate logs", "ledger-only tests": r"only the ledger rows",
   "gate.sh attachable": r"verification/gate\.sh run`; while it prints RUNNING", "committed tests": r"It tests the committed tests", "verify edit rule": r"During VERIFY, edit tests only after MUTANT_SURVIVED", "WEAK_TESTS": r"WEAK_TESTS", "fresh containers": r"fresh containers", "Phase A none": r"--network none \(Phase A\)", "Phase B internal": r"--internal network \(Phase B\)",
   "external host reject": r"rejects any external host", "mutants": r"output-fault mutants", "YAML VERDICT": r"review/VERDICT\.md = gate\.sh's YAML frontmatter",
   "verdict immutable": r"Edit a verdict's frontmatter", "no weakening": r"weaken or delete tests", "black-box repro": r"black-box repro"},
 "craft-reviewer": {"write only craft-review": r"WRITE ONLY review/stage-N/craft-review\.md", "never verification": r"Never read verification/",
   "no docker": r"run docker", "screenshots": r"ui-preview\*", "ui-audit": r"ui-audit\.json",
   "verdict line": r"`VERDICT: APPROVED` or `VERDICT: POLISH`", "1-5 changes": r"1 to 5 numbered", "max 1 polish": r"at most 1 polish cycle per stage",
   "NO_PROGRESS breaker": r"--action CRAFT_APPROVED --reason NO_PROGRESS", "four axes": r"on four axes",
   "release check": r"bin/run rel -- bin/release-check"},
}
# V1.3.4 ADR-009: per-seat `Harness:` / `Model:` / `Effort:` lines follow the target repo's active
# profile when present, or fall back to strict structural validation for standalone mandate dirs.
HOST_ROOT = os.path.join(os.path.dirname(os.path.abspath(BASE.rstrip("/\\"))), "host")
ACTIVE_PROF = pl.load_profile(HOST_ROOT) if os.path.isfile(os.path.join(HOST_ROOT, "opencode", "ACTIVE")) else None
TITLE = r"^# MANDATE @{seat} \(standing, task-agnostic, V\d+\.\d+\.\d+\)$"
ok = True
for f, inv in ROLE.items():
    s = open(BASE + f + ".md").read(); L = s.splitlines()
    first30 = "\n".join(L[:30]); e = t.estimate(s); mid = t.estimate_mid(s)
    errs = []
    want_hdr = pl.expected_mandate_header(ACTIVE_PROF["seats"][f]) if ACTIVE_PROF else None
    if want_hdr:
        if L[:3] != want_hdr: errs.append("header lines 1-3 must be " + " / ".join(want_hdr))
    elif (len(L) < 3 or L[0] != "Harness: OpenCode"
          or not L[1].startswith("Model: ") or not pl.MODEL_ID_RX.fullmatch(L[1][7:].strip())
          or not L[2].startswith("Effort: ") or not L[2][8:].strip()):
        errs.append("header lines 1-3 must be Harness: OpenCode / Model: <vendor>/<id> / Effort: <effort>")
    if len(L) < 4 or not re.match(TITLE.format(seat=re.escape(f)), L[3]): errs.append("line 4 must be the versioned MANDATE title")
    # `stage-<n>/x` reads as the endpoint `/x` to the organizers' vocabulary scan; write stage-N/.
    if "stage-<" in s: errs.append("stage-< notation (use stage-N/)")
    for k in ("## 1. Ownership", "## 2. NEVER", "## 3. Turn contract", "ACTION_REQUIRED:"):
        if k not in first30: errs.append("first30 missing " + k)
    bk = [i for i, l in enumerate(L) if l.startswith("## BOOKEND")][0]
    items = [l for l in L[bk+1:] if l.strip()]
    if len(items) != 6 or not all(re.match(r"^[1-6]\. ", l) for l in items): errs.append("bookend not 6 lines")
    for name, rx in {**COMMON, **inv}.items():
        if not re.search(rx, s, re.M): errs.append("missing " + name)
    dom = sorted(set(m.group(0) for m in re.finditer(DOMAIN, s, re.I)))
    if dom: errs.append("domain terms " + str(dom))
    if not (800 <= mid <= 1500) or e["heur"] > 2000: errs.append("budget")
    print(f"{f:15s} central≈{mid} (c40 {e['c40']}, high {e['heur']}) lines={len(L)} checks={len(COMMON)+len(inv)} -> {'PASS' if not errs else errs}")
    ok &= not errs
sys.exit(0 if ok else 1)
