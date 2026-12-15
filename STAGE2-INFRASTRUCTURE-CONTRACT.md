# Stage 2 Infrastructure Contract — V1.2.2 (final, frozen)

**Normative.** "MUST" items are acceptance criteria for the Stage 2 build. Every command, flag, file, action and reason that a V1.2 mandate names is defined here (§12).

**V1.2.2** closes the findings of the V1.2.1 re-audits: Carbon High (2 CRIT, 1 HIGH, 1 MED, 1 LOW) and Neon XHigh (M1–M5; verdict GO). All were local `ref/` code defects. Regression tests are in `ref/tests/test_v122_regressions.py`. `pytest -q ref/tests` → **99 passed**. `sim/ref_coupled_sim.py` drives the protocol model through the real `dfref.outbox` code. Mandates are unchanged from V1.2.1 and frozen.

**V1.2.1** closed the 20 findings of the V1.2 re-audits (Carbon High, Neon XHigh). All of them were in `ref/` code or in contract text. Every fix is pinned by a regression test whose name carries the finding id (`ref/tests/test_v121_regressions.py`). `pytest -q ref/tests` → **73 passed**.

**New in V1.2: executable seams.** Each seam between components (hook ↔ transition file sets, bin/run ↔ bin/turn, gate ↔ counters, guards) has a reference implementation and tests in `ref/` (the conformance kit).
- Stage 2 MUST keep the behaviour of `ref/` and MUST keep those tests green.
- When this text and `ref/` disagree, the `ref/` test that pins the behaviour wins. The text is then the bug and gets fixed in the same commit.

**Tiers.** Tier-1 is required before kickoff. Tier-2 is hardening, built if the time box allows. VERIFY LOCALLY marks platform behaviour that has not been tested yet.

---

## 1. Layout

```
FACTORY.md                                  operator/judge overview (must not contradict mandates)
mandates/{lead-architect,core-builder,gate-verifier}.md
bin/turn  bin/run  bin/preflight  bin/vendor-fetch  bin/stage-init  bin/outbox-hook  bin/preturn-hook
bin/lib/dfref/                              shared library (from ref/lib/dfref)
.githooks/pre-commit  .githooks/commit-msg  core.hooksPath=.githooks
.gitignore                                  credentials + `**/node_modules/**`, `**/.venv/**`, `**/dist/**`, `**/target/**`, `**/.next/**`, `**/build/**`, then `!stage-*/vendor/**` (a bare `dist/` silently drops vendored `dist/` dirs: re-audit Carbon V1.2-CRIT-01)
plan/frozen                                 append-only list of frozen stage dirs ("stage-1/")
plan/stage-<n>/{dispatch.md, ledger.md, wo.md, state.json, gate.env, report.md}
stage-<n>/                                  service: source, Dockerfile, RUN.md, unit tests, lockfiles, vendor/
verification/gate.sh  verification/lib/     operator-owned, manifest-pinned
verification/stage-<n>/test_*.py            verifier tests
review/VERDICT.md                           latest verdict (gate frontmatter + DEFECTS)
review/stage-<n>/{state.json, <WO>-a<k>.md, receipts/<WO>-a<k>.json}
```

**`$DF_STATE`** (default `/var/factory`) lives outside the repo and outside every seat's OpenCode write scope:

| Path | Contents |
|---|---|
| `inbox/<seat>.json` | Raw inbound message, written by the adapter (§7.4) |
| `inbox/dispatch-stage-<n>.md` | Raw dispatch, saved by begin |
| `outbox/<seat>.json` | The current turn's slot only (SEND / NO_REPLY / WORK_PENDING), keyed by turn KEY |
| `confirmed/<seat>.jsonl` | Append-only set of commits this seat has posted to their own route (§11.7) |
| `counters/<seat>.json` | Per-KEY re-inject and defer counters, independent of the slot (§11.7, V1.2.2) |
| `turn/<seat>.json` | Turn context |
| `receipts/<stage>-<WO>-a<k>.json` | Master gate receipts |
| `mutants/<KEY>.json` | Intra-turn mutation record |
| `jobs/<id>/` | Attachable jobs |
| `defer/<seat>.json` | Deferred re-inject |
| `stash/` | Rollback/debris copies |
| `logs/<seat>/`, `logs/gate/` | Command and gate logs |
| `preflight/<tree>.ok` | Preflight stamps |
| `nudged.json` | Nudge memory |
| `git.lock` | Repo lock |

`/opt/darkfactory/` holds `manifest.sha256`, `base-images.txt` (pinned digests) and `config.json` (`turn_budget_s`, caps). It is read-only to seats.

**Who writes what:**
- Seats edit only their own working files (mandate §1).
- `state.json`, `dispatch.md`, `gate.env`, `report.md`, `plan/frozen`, `review/stage-<n>/**` and the VERDICT frontmatter are written only by bin/turn or gate.sh.

## 2. Host and harness prerequisites

| Item | Tier | Requirement |
|---|---|---|
| Seat identity | 1 | Each OpenCode seat runs with `DF_SEAT`, `DF_HANDLE`, `DF_REPO` and `DF_STATE`, set by the launcher. The model cannot change them. |
| Adapter | 1 | Headless Python `OpencodeAdapter`, `fallback_send_agent_text = False`, `turn_timeout_s = 1200`. Pre-turn hook = `bin/preturn-hook` (§7.4). Post-turn hook = `bin/outbox-hook` (§7.3). Both hooks post through the adapter's own BAND client, which is the same code path its `fallback_send_agent_text` uses, so "the adapter can post as the seat" is a property of the adapter, not a new capability. VERIFY LOCALLY: the hook points, tool-call visibility, and the 1200 s turn budget. |
| OpenCode bash tool | 1 | Default and maximum tool timeout ≥ 600 000 ms (`opencode.json`). Even if this override is impossible, long commands stay safe: `bin/run` turns gate/preflight/vendor-fetch into attachable jobs (§6.3), so a killed client never kills the job. VERIFY LOCALLY. |
| Tool permissions | 1 | Every seat: deny `band_create_chatroom` and BAND memory/file tools; deny write/edit outside its own working paths; deny credential paths and `$DF_STATE/**`. Builder additionally: deny read/glob/grep of `verification/**`, `$DF_STATE/logs/gate/**`, `/opt/darkfactory/**`. Verifier additionally: deny write/edit of `review/stage-*/**` and `stage-*/**`. VERIFY LOCALLY that path-level deny exists; where it does not, the prompt + `bin/run` + hook + gate are the controls. |
| Images | 1 | Pre-pulled base images from `base-images.txt`; `df-runner:<ver>` (Python 3, pytest, requests, Playwright + Chromium, plugin `df_req`); `df-faultproxy:<ver>`; static `df-execd`. |
| Infra manifest | 1 | `manifest.sha256` covers `bin/**`, `.githooks/**`, `mandates/**`, `verification/gate.sh`, `verification/lib/**` and `FACTORY.md`. It is checked by gate.sh diff_audit and by bin/turn. |
| Credentials | 1 | Never committed: `.gitignore` + hook. API keys live only in the adapter environment. |
| Seat UIDs | 2 | `df-arch`, `df-build`, `df-verif`, `df-gate`. `gate.sh` runs as df-gate via sudo. Receipts get an HMAC with a 0400 key owned by df-gate. Until this tier exists, read isolation under one UID is advisory (stated, not hidden). |

## 3. Message, KEY and commit formats

**ROUTE** (action → receiver):

| Action | Receiver |
|---|---|
| WRITE_TESTS, VERIFY | @gate-verifier |
| BUILD, REPAIR | @core-builder |
| TESTS_READY, ACCEPTED, ESCALATE, BLOCKED | @lead-architect |
| STAGE_DONE, STAGE_BLOCKED | `dispatch_author`, only from @lead-architect |

**MESSAGE** (printed by bin/turn, sent verbatim):

```
@<to>
STAGE: <n>
WORK_ORDER_ID: <PLAN | TESTS | TESTS.r<i> | WO-xx | WO-xx.r<i>[a-c] | DONE | BLOCKED>
ATTEMPT: <k>/3
COMMIT_SHA: <40-hex event commit>
ARTIFACTS: <comma-separated paths | none>
ACTION_REQUIRED: <action>
REASON: <NONE | ATTEMPTS | SIGNATURE | TREE | REPAIR_CAP | INFRA | WEAK_TESTS | NO_PROGRESS | REFLECTIONS | AMBIGUOUS | DISPUTE | PROTOCOL>
[VIA: <REPLAY | NUDGE | FORWARD | NOTE> <sha7>]
<≤6 summary lines, no other @mention>
```

**KEY:**
- Baton message: `S<n>/<WO>/A<k>/<ACTION>`.
- Dispatch: `S<n>/PLAN/A1/DISPATCH`.
- PROTOCOL: `S<n>/PROTO-<h12>/A1/PROTOCOL`, where `h12` = sha256 of the BAND `message_id` (fallback: sender + body), first 12 hex chars.

**Inbound TAG:**

| TAG | Meaning |
|---|---|
| `D<sha8 of raw body>` | Dispatch |
| `B` | Plain baton |
| `R<sha7>` / `N<sha7>` / `F<sha7>` / `T<sha7>` | VIA REPLAY / NUDGE / FORWARD / NOTE |
| `P` | PROTOCOL |
| `E` | Emergency (written by the hook) |

**Commit subject** (commit-msg hook regex, `ref/lib/dfref/paths.py`):
- Event commits: `<KEY> -> <OUT_ACTION> in:<TAG>`.
- Stage init: `S<n>/PLAN/A1/INIT -> INIT in:B`.
- Operator commits start with `OPERATOR: `.

**Commit body:** the MESSAGE without the `@<to>` and `COMMIT_SHA` lines, plus `TO:`, `SUMMARY:` and an optional `NOTE:`.

**Other rules:**
- `ARTIFACTS: none` on empty commits.
- `ATTEMPT` restarts at 1 for every WO id, increments only on REPAIR, and is 1 on TESTS, PROTOCOL and terminal messages.

## 4. `bin/turn begin` (no arguments)

### 4.1 Contract

1. Read `$DF_STATE/inbox/<seat>.json` (§11.6); the model never copies a message. Take `flock $DF_STATE/git.lock` and read state **only** from `HEAD`.
2. Idempotent per inbox `message_id`: a second call for the same message re-prints the same result and makes no new commit.
3. Write `turn/<seat>.json` and print one of the outputs below (≤4,000 chars).
4. Every outcome writes the slot `outbox/<seat>.json` for this turn's KEY: SEND (KEY, TO, MESSAGE, commit), NO_REPLY, or WORK_PENDING (V1.2.1). The slot is how the post-turn hook finishes any turn the model abandons, and a slot of another KEY is never posted. Writing the slot also removes this seat's `defer/` marker (the wake re-attaches the job). Re-inject and defer counts are **not** stored in the slot: they live per KEY in `counters/<seat>.json`, so neither a re-wake of the same KEY nor an interleaved NO_REPLY turn of another KEY can reset them (re-audit Carbon V1.2.1-CRIT-01 / Neon M1; `test_T37*`, `sim/ref_coupled_sim.py`).
5. Every wake-up (first delivery, redelivery, re-inject, deferred re-inject) refreshes `turn/<seat>.json.began`, resets the seat's 20-call counter and reaps its recorded background process groups (§6.6).

```
OUTCOME: NO_REPLY
WHY: <one line>
```

```
OUTCOME: SEND
TO: @<handle>
MESSAGE:
<message>
```

```
OUTCOME: WORK
CASE: <DISPATCH|WRITE_TESTS|BUILD|REPAIR|VERIFY|ESCALATE|BLOCKED>
STAGE: <n>   WO: <id>   ATTEMPT: <k>/3
TASK:
<case block, §4.6>
NEXT: <exact bin/turn commit command line>
```

### 4.2 Classification (first match wins)

1. **Human sender.**
   - The inbox `message_id` equals the `dispatch_message_id` of any stage, or the latest stage is OPEN and the raw-body D-tag equals its `dispatch_tag` → apply the replay rule (step 3). A byte-identical dispatch after a DONE/BLOCKED stage is a new stage (re-audit Neon V1.2-HIGH-02.1).
   - Else, if no stage exists or the latest stage is DONE or BLOCKED → **WORK / DISPATCH** for `n = latest + 1`.
   - Else → **NO_REPLY** (there is no mid-stage steering).
2. **Unusable header** (missing or ill-formed lines, `COMMIT_SHA` not an ancestor of HEAD, prose only) → §4.4.
3. **Answered KEY.** A commit `<KEY> -> …` exists.
   - Its author is this seat and its commit is **not** in `confirmed/<seat>.jsonl` → **SEND** it again (VIA REPLAY). No tag check is added: a guard that refuses replays for non-original tags deadlocks 964/1000 runs at crash_post 15% (`repro/v1.2/outbox_variants.txt`).
   - Otherwise → **NO_REPLY**.
   - Confirmed = posted by its own seat to its own route (§7.3). Replays therefore never duplicate a delivered message, including terminal ones (re-audit Neon HIGH-02.2).
4. **Terminal note.** The action is STAGE_DONE or STAGE_BLOCKED and the WO equals `current`.
   - Lead's terminal outbox confirmed → **NO_REPLY**.
   - Else lead → **SEND** to `dispatch_author`; any other seat → **SEND** to @lead-architect (VIA NOTE).
5. **Terminal guard.** Stage status is not OPEN → **NO_REPLY**.
6. **Stale.** The WO differs from `current`, or `k` is below the current attempt. The current attempt is the max `k` among commits of `current` in HEAD; it is derived from git, not from a state field (re-audit Carbon MED-01). → **NO_REPLY**.
7. **Misroute.** `ROUTE[action]` is not this seat → **SEND** to the ROUTE receiver (VIA FORWARD).
8. **AUTO** (lead only; mechanical, committed inside begin, then **SEND**): see §5.4.
9. **Otherwise** → **WORK**, after the side effects in §4.5.

### 4.3 Parsing tolerance

- Strip `@`, whitespace and code fences, and match header keys case-insensitively. Extra lines are ignored.
- Two header blocks in one message → unusable.

### 4.4 Malformed message (baton locate)

1. Let `baton` be the newest HEAD commit whose outbound is for the latest stage and `WO == current`, and which is either terminal and not confirmed, or has an unanswered KEY. If there is none → **NO_REPLY**.
2. `to = ROUTE[baton.action]`; a human receiver maps to @lead-architect for non-lead seats.
3. `to` is this seat → RECOVER: continue at step 3 of §4.2 with the baton's header.
4. `(seat, baton KEY)` not yet in `nudged.json` → record it and **SEND** the baton message to `to` (VIA NUDGE).
5. Stage OPEN → PROTOCOL (§4.7). Otherwise → **NO_REPLY**.

### 4.5 Side effects before WORK (all under the repo lock, all idempotent)

- **DISPATCH:**
  - save the raw body to `inbox/dispatch-stage-<n>.md`; the TASK points there, so the path exists before the lead reads it (re-audit Neon CRIT-02.1);
  - for n > 1, run `bin/stage-init <n>` (§7.1) **before** the lead edits plan files (re-audit CRIT-02.4). It is idempotent, and starts empty when the previous stage never committed code.
- **BUILD with k = 1:** restore `stage-<n>/` to the WO's restore policy (§11.1 `restore`):
  - `last_accepted` → the tree of `stage-<n>/` at `last_accepted_sha`; else at `stage_init_sha`; else empty;
  - `keep` → the tree of `stage-<n>/` at this WO's last VERIFY commit if one exists, else as `last_accepted` (re-audit Carbon V1.2-LOW-01.3: no half-finished debris survives a BLOCKED).

  The old content is copied to `stash/` (re-audit Carbon HIGH-01; `ref` test `test_builder_blocked_is_an_empty_commit_and_new_wo_rolls_back`).
- **New KEY for this seat** (differs from the previous `turn/<seat>.json` KEY): reset the seat's uncommitted working files to HEAD, after a stash copy:
  - lead: `plan/stage-<n>/{ledger,wo}.md`;
  - verifier: `verification/stage-<n>/`;
  - builder: nothing (its rollback is the BUILD rule).

  The **same** KEY (a redelivery after a crash) keeps the work (re-audit Neon MED-02.3).

### 4.6 TASK block per CASE (≤3,000 chars; long content by path)

| CASE | Contents |
|---|---|
| DISPATCH | `$DF_STATE/inbox/dispatch-stage-<n>.md`; previous ledger path; ledger and wo.md grammar (§11.8) |
| WRITE_TESTS | REQ IDs with verbatim rows: NEW/CHANGED, or for `TESTS.r<i>` the changed + retest REQs; fixtures `base_url`, `http`, `page`, `run_cli`; test dir |
| BUILD / REPAIR | REQ IDs + verbatim rows; REQs to keep green; base-image allowlist; INTERFACE/HEALTH; for REPAIR, the archived verdict path |
| VERIFY | Candidate SHA, WO, k, scope summary, and the line `bin/run gate -- verification/gate.sh run` |
| ESCALATE / BLOCKED | Reason, evidence paths (last 2 verdicts, signatures, the builder's note), budget `interventions i/icap`, `repairs r/cap`; the three allowed plan fixes |

### 4.7 PROTOCOL

- If `S<n>/PROTO-<h12>/A1/PROTOCOL` is answered → replay rule (step 3 of §4.2).
- Lead → AUTO re-issue (§5.4).
- Builder or verifier: begin commits an empty event `<KEY> -> BLOCKED|ESCALATE in:P` (REASON PROTOCOL, WO = `current`, `k` = current attempt) → **SEND** to @lead-architect.

## 5. `bin/turn commit`, AUTO transitions and emergency

### 5.1 Common algorithm

1. Take the lock and load `turn/<seat>.json`. If the KEY is already answered → print its stored outbound as **SEND** (idempotent).
2. Per-transition validation (§5.2). On failure: `REFUSED: <reason> — <exact fix>`, exit 3, nothing written.
3. Private index: `read-tree HEAD`, then `add -A` **only** the pathspecs the transition lists. An empty transition adds nothing.
4. Commit with `DF_TURN=1` (both hooks run), then `read-tree HEAD` on the main index (`ref/lib/dfref/gitops.py:commit`).
5. Write and confirm-pending the outbox; print **SEND**.

### 5.2 Model-driven transitions (`bin/turn commit [--action A] [--reason R] [--note "…"] [--retest REQ-…]`)

| Seat · CASE | Validation | Paths committed | Outbound |
|---|---|---|---|
| lead · DISPATCH | Ledger and wo.md parse (§11.8). Every NEW/CHANGED REQ in exactly one WO; ≤3 REQs per WO; BASELINE ids exist in an earlier ledger; INTERFACE and HEALTH present | `plan/stage-<n>/{ledger.md, wo.md, dispatch.md (copied from inbox), gate.env (from ledger header), state.json (OPEN, current TESTS, dispatch_author, wo_order, n_wo_initial = W, icap = max(5,W))}`. **No `review/`** | WRITE_TESTS · TESTS · A1 |
| verifier · WRITE_TESTS | Only `verification/stage-<n>/` changed. Every listed REQ has ≥1 collected test (`df-runner pytest --collect-only --df-req-report`). AST strengthen-only vs HEAD for REQs outside changed ∪ retest (`ref/lib/dfref/guards.py:strengthen_only`) | `verification/stage-<n>/`, `review/stage-<n>/state.json`: created on the first WRITE_TESTS (`cap = max(6,2W)` from plan state), `tests_version += 1`, `tests_sha256` | TESTS_READY |
| builder · `--action VERIFY` | Only `stage-<n>/` changed. `preflight/<tree>.ok` exists for `tree_of_worktree(stage-<n>)` | `stage-<n>/` | VERIFY · same k |
| builder · `--action BLOCKED --reason R --note` | R ∈ {REFLECTIONS, NO_PROGRESS, AMBIGUOUS, DISPUTE}; note ≤600 chars | **none (empty commit)**; working files stay on disk until the next BUILD k=1 rollback | BLOCKED |
| verifier · VERIFY | (a) The master receipt `$DF_STATE/receipts/<stage>-<WO>-a<k>.json` exists for this KEY and candidate. (b) Verdict MUTANT_SURVIVED → REFUSED ("strengthen and rerun"). (c) Staged `verification/stage-<n>/` equals HEAD's tests, or, only if `mutants/<KEY>.json` shows a survival this turn, the AST strengthen-only check vs HEAD passes **with no exemptions**; its hash must equal `receipt.tests_sha256` (re-audit Neon CRIT-03.1). (d) bin/turn **rebuilds** the VERDICT and archive frontmatter from the master receipt and **copies** the receipt byte-for-byte; only the `## DEFECTS` body comes from the working tree. DEFECTS are required (non-empty, ≤5 items, ≤6,000 chars) only for REJECT; WEAK_TESTS and INFRA need none (re-audit Neon V1.2-HIGH-03/-04.3) | `review/VERDICT.md`, `review/stage-<n>/{<WO>-a<k>.md, receipts/<WO>-a<k>.json, state.json}`, `verification/stage-<n>/` (only in case c-2) | `receipt.route` |
| verifier · `--action ESCALATE --reason NO_PROGRESS` | none | empty | ESCALATE |
| lead · ESCALATE/BLOCKED | Exactly one of the fixes below, else REFUSED "unchanged plan" | see below | see below |

The three plan fixes for lead · ESCALATE/BLOCKED (re-audit Neon HIGH-01, Carbon HIGH-02.2):
- **Re-slice:** the `current` row in wo.md is replaced by 1–3 rows `<base>.r<i>a/b/c` whose REQ union ⊇ the old row's REQs. Children get `restore: last_accepted` and the outbound is BUILD child-a.
- **Clarify:** only ledger.md changed. bin/turn diffs every `REQ-xx` row against HEAD to get `changed_reqs` (a BASELINE row becomes CHANGED; a NEW row stays NEW but is listed). It then auto-supersedes `current`, creates one child `<base>.r<i>a` with the same REQs and `restore: keep`, and sends WRITE_TESTS · `TESTS.r<i>`.
- **Retest:** `--retest REQ-a,REQ-b` with no plan edit. `retest_reqs` is recorded, the child is created with `restore: keep`, and the outbound is WRITE_TESTS · `TESTS.r<i>`.

Each fix does `interventions += 1`.

### 5.3 Guards (shared by commit and gate)

- **Strengthen-only (AST):** for every HEAD test of a REQ outside the exemption set:
  - the test still exists (node id);
  - the count of **effective assertions** is non-decreasing. Effective = non-constant `assert`, Playwright web-first `expect(<non-constant>).to_…()`/`not_to_…()`, or `pytest.raises(...)` as a context manager, counted only before an unconditional `return`/`raise`/`skip` (re-audit Neon M4);
  - REQ marks are kept;
  - no skip/xfail is added;
  - new tests carry `@pytest.mark.req`.

  In-place tightening (`<500` → `== 201`) passes (re-audit Carbon HIGH-02.1).
- **Exemption sets:** WRITE_TESTS: changed ∪ retest. VERIFY: none.

### 5.4 AUTO transitions (lead, inside `bin/turn begin`; the model never sees them)

| Inbound | Effect | Outbound |
|---|---|---|
| TESTS_READY | `current` = first PENDING in `wo_order` | BUILD A1 |
| ACCEPTED | Receipt check recomputed from git (verdict ACCEPT, executed exit codes 0, `commit_sha` = the builder commit of the VERIFY baton, tree/tests hashes match, `gate_sha256` matches the manifest). WO → ACCEPTED, `last_accepted_sha`. Next PENDING → BUILD; if none is left → stage close (§5.6) | BUILD or STAGE_DONE |
| ESCALATE WEAK_TESTS | Retest of the current WO's REQs (as `--retest`), `interventions += 1` | WRITE_TESTS · `TESTS.r<i>` |
| ESCALATE/BLOCKED while `current` is TESTS* (e.g. verifier NO_PROGRESS in WRITE_TESTS) | `TESTS.r<i>`, `interventions += 1` | WRITE_TESTS |
| any ESCALATE/BLOCKED with REASON PROTOCOL | Single child `<base>.r<i>a` (`restore: keep`), or `TESTS.r<i>`, `interventions += 1` | BUILD / WRITE_TESTS |
| any ESCALATE/BLOCKED with REASON INFRA, or `interventions == icap` | Stage BLOCKED | STAGE_BLOCKED → `dispatch_author` |

AUTO commits are lead-authored with `DF_TURN=1`. Their paths are always under `plan/` (re-audit CRIT-02.2/.3: review state is never written by the lead).

### 5.5 `bin/turn emergency` (invoked only by `bin/outbox-hook`, §7.3)

Refuses to run without `DF_HOOK=1` — `DF_HOOK=1` is only honored outside a seat context (adapter/host); seat identity comes from `seat-launch` ancestry (`dfref.seatctx`, A3-24). `bin/run` denies `bin/turn emergency|sweep` for every seat. The lead's DISPATCH emergency commit adds `plan/stage-<n>/state.json` with `status` and `current` `BLOCKED` and no ledger. The hook accepts exactly that, and only when `DF_HOOK=1` is honored outside a seat context and only `state.json`/`dispatch.md`/`report.md` (§8.1; re-audit Carbon V1.2.1-CRIT-02; `test_T39*`).

Deterministic, idempotent closing for a turn the model abandoned after the re-inject cap. It answers the inbound KEY with TAG `E`:

| Seat | Case | Emergency outbound |
|---|---|---|
| builder | any | BLOCKED NO_PROGRESS (empty commit) |
| verifier | any | ESCALATE NO_PROGRESS (empty) |
| lead | DISPATCH | STAGE_BLOCKED INFRA (state BLOCKED) |
| lead | ESCALATE/BLOCKED | the AUTO PROTOCOL re-issue |

### 5.6 Stage close (inside the AUTO ACCEPTED commit)

1. Preconditions: every WO is ACCEPTED or SUPERSEDED, and the last receipt ran the full stage scope with ORGANIZER_CHECK lines passing.
2. Append `stage-<n>/` to `plan/frozen`.
3. Generate `report.md` from state and receipts (no model text).
4. Set status DONE.
5. STAGE_BLOCKED sets status BLOCKED without freezing.

### 5.7 Forbidden

- No WO id may begin with `DONE`, `BLOCKED`, `PROTO` or `PLAN`.
- No transition is allowed for a stage whose status is not OPEN.

## 6. `bin/run` (`ref/bin/run`)

### 6.1 Usage

`bin/run <id> [--timeout N] -- <cmd> [args…]` or `bin/run <id> [--timeout N] -c '<pipeline>'`. `id` matches `[a-z0-9-]{1,32}`.

### 6.2 Allowlisted commands

Matched by exact argv prefix. They are **never content-scanned** (their arguments are fixed), which fixes the self-block of re-audit Carbon CRIT-03.

| argv prefix | Seats | Timeout | Mode |
|---|---|---|---|
| `bin/turn begin`, `bin/turn commit` | all | 120 s | direct (no other `bin/turn` subcommand is reachable) |
| `bin/preflight` | builder | 300 s | job |
| `bin/vendor-fetch` | builder | 300 s | job |
| `verification/gate.sh run` | verifier | 480 s | job |

### 6.3 Attachable jobs

- **Job identity** = sha256(seat, turn KEY, HEAD sha, fingerprint of the seat's working files **minus the job's own output**, argv). Own output is `/vendor/` for `bin/vendor-fetch` and `review/` for `gate.sh`, so a job never changes its own identity and kills itself on re-attach (re-audit Neon M3). The same command in the same turn on the same inputs re-attaches; a new KEY, a new commit or an edited file starts a new job and stops this seat's previous job. An undelivered result can never answer another WO or another stage (re-audit Carbon V1.2-CRIT-02).
- The first call starts a detached runner (`setsid`). `jobs/<id>/meta.json` holds pid, pgid, `started` and `deadline = started + timeout + grace + 10`; the runner writes its command's group to `child.json`. All writes are atomic (tmp + fsync + replace).
- The call waits ≤`DF_JOB_POLL_S` (default 100 s). If the job is not done, it prints `RUNNING job=<id> — run the same command again`, exit 75.
- **Liveness:** a re-attach that finds the runner dead (non-zombie check via `/proc`) or past its deadline kills both groups and reports exit 137 or 124 with "job process lost". It never waits forever (re-audit Neon V1.2-CRIT-04).
- The result is delivered once, with the job's **real exit code** (124, 3, 4 … are never masked to 1). The next identical call starts a fresh job.
- **Turn-budget deferral** (Plan B if the BAND turn budget is < 1200 s, VERIFY LOCALLY). `done` is checked **before** the budget. When `now − began > turn_budget_s − 60`, `bin/run` prints `OUTCOME: NO_REPLY` + `DEFERRED job=<id>` and writes `defer/<seat>.json`; the mandates already say to obey any OUTCOME a bin/* tool prints. The adapter's **asynchronous** poller (not the post-turn hook, which must return at once) re-injects the inbound message when the job ends. This is not counted against the re-inject cap. At most 3 defers per KEY (`counters/<seat>.json`). A 4th would-be defer kills the job and returns `EXIT: 124 … commit BLOCKED/ESCALATE (NO_PROGRESS) now`. The `defer/` marker is removed when the result is delivered and on every wake. `OUTCOME: NO_REPLY` is always the first output line: the NO-PROGRESS banner is printed only with `EXIT`/`RUNNING` (re-audit Neon M5).

### 6.4 Every other command

- 120 s.
- `setsid`; stdin `/dev/null`; stdout+stderr go to `logs/<seat>/<ts>-<ms>-<pid>-<id>.log` (no collisions within a second).
- Malformed arguments (`--timeout` without a number or command) → usage text, exit 2.
- On timeout: TERM to the process group, after `DF_RUN_GRACE` seconds KILL, exit 124 (`ref` test `test_timeout_kills_the_whole_group`).
- Output: `EXIT/TIME/LOG` line + log ≤3,900 chars (first 900 + `…[n chars cut]…` + last 2,900).

### 6.5 Deny rules (exit 126, `DENIED: <why>`)

| Applies to | Denied |
|---|---|
| All seats | git write subcommands, found by **parsing** every pipeline segment (split on `| ; & && || ( )` **and newlines**, skipping `VAR=value`, wrappers and git global options: `git -C . commit`, `env git tag`, `true⏎git tag` are caught) plus a text-level backstop regex for writes hidden in nested shells; separator-aware lookaheads (`[^|;&\n]`) for the curl/docker rules; `--no-verify`; credential paths; `curl/wget/nc` to anything other than localhost; any path under `$DF_STATE` (built from the live value, not a hard-coded `/var/factory`); `bin/turn emergency|sweep` |
| builder | the word `verification`, `/opt/darkfactory`, `git cat-file|archive|ls-files|bundle|fast-export`, any git global option other than `--no-pager`, `docker run/create` without `--network none`. **Git only as a plain argv command** (`bin/run <id> -- git <sub> …`): any `git` word inside a `-c` pipeline, behind a wrapper (`env`, `timeout`, `nice`, `xargs`, `VAR=value` …), or inside a nested shell/interpreter (`bash -c`, `python3 -c`) is denied (re-audit Carbon V1.2.1-HIGH-01). `git log/show/diff/grep/…` get `':(exclude)verification' ':(exclude)review/stage-*/receipts'` appended, after an existing `--` if there is one. `git blame` takes one file, so it is not rewritten; a `receipts` target is denied (re-audit Carbon MED-01) |
| lead | `docker` |
| verifier | `docker` (gate.sh runs containers); redirects or `tee` into `stage-*` |

### 6.6 Other behaviour

- **Background commands:** `<cmd> >/tmp/bg.log 2>&1 </dev/null &` (mandate literal; seats hold the baton one at a time, so the shared path never collides in practice). `bin/run` records process groups that are still alive (non-zombie) when it returns in `turn/<seat>-pgids.json`; `bin/turn begin` and `bin/turn commit` kill them (`procs.reap`).
- **No-progress banner:** after 20 consecutive calls with an unchanged owned-path fingerprint (`git status --porcelain` + mtimes of the seat's paths), prefix the output with `NO-PROGRESS: 20 calls without a file change — commit BLOCKED/ESCALATE (NO_PROGRESS) now.` (`procs.count_call`; `bin/turn` calls are not counted). Owned paths: builder `stage-*`; verifier `verification` and `review/VERDICT.md` (its DEFECTS edits count as progress, re-audit Carbon LOW-01); lead `plan`.
- **POSIX only:** `bin/run` and `dfref.gitops` stop with a clear message outside Linux/WSL2.

## 7. Other helpers

### 7.1 `bin/stage-init <n>` (called by begin, `ref/lib/dfref/gitops.py:stage_init`)

- For n > 1: private index → `read-tree --prefix=stage-<n>/ HEAD:stage-<n-1>` → commit as `factory-bot` (`S<n>/PLAN/A1/INIT -> INIT in:B`) → materialise `stage-<n>/` in the working tree. Everything runs under the (re-entrant) repo lock.
- **Idempotent:** if `HEAD:stage-<n>` already exists, it returns the INIT commit and re-materialises `stage-<n>/` **only if that directory is missing or empty**. It never overwrites work already on disk, so a late re-call cannot roll anything back (V1.2.2; `test_stage_init_recall_never_overwrites_work_on_disk`). If `HEAD:stage-<n-1>` does not exist (previous stage BLOCKED before any code), stage `n` starts empty and nothing is committed. The returned commit is stored as `stage_init_sha` (re-audit V1.2-HIGH-01 / Neon CRIT-02).
- `restore_dir(repo, rel, commit)` accepts only a commit (or `None` = empty). A tree or subtree sha raises **before** the directory is touched.
- No empty skeleton directories are committed.
- The hook accepts factory-bot only if the previous stage is closed and the copy is exact.

### 7.2 `bin/preflight` (builder, job mode)

1. `tree = tree_of_worktree(stage-<n>)` (private index, under lock).
2. `git archive <tree>` to a temp dir. This is byte-identical to what the gate will build, and deleted files cannot break the export (re-audit Carbon LOW-01, Neon LOW-01.3).
3. Run static_scan (shared `guards.static_scan`).
4. Run `docker build --network none --pull=never --target test` (if present), then the final target; every `FROM` must be in the allowlist.
5. Run the Phase A probe (shared `bin/lib/airgap.sh`).
6. On green, write `preflight/<tree>.ok`.

The preflight never reads `verification/`.

### 7.3 `bin/outbox-hook` (post-turn, Tier-1)

Inputs: seat, inbox message, the turn's tool calls, the slot `outbox/<seat>.json`, `confirmed/<seat>.jsonl`. The hook returns at once; it never sleeps on a job. Order (V1.2.1, reference decision function `dfref.outbox.hook_decision`):

1. `defer/<seat>.json` exists → the turn belongs to a deferred job. Settle with `band_no_reply`; the adapter's asynchronous poller re-injects when the job ends. No re-inject is counted (re-audit Carbon V1.2-HIGH-02.1).
2. A slot whose `key` differs from this turn's KEY is stale and is **never** posted (re-audit Carbon V1.2-HIGH-02.2).
3. A `band_send_message` matches the slot when its `(to, COMMIT_SHA, ACTION_REQUIRED)` equal the slot's (whitespace-insensitive, `@to` taken from either the body or the mentions list) → append the commit to `confirmed/<seat>.jsonl`.
4. A send that does not match (garbled, wrong TO, half a header) → post the slot's message and confirm it. The stray message is handled by receivers as malformed or misrouted (§4.4, §4.2-7).
5. No send, slot mode SEND → post it and confirm. Slot mode NO_REPLY → settle. A `band_no_reply` the protocol did not ask for (slot WORK_PENDING, no `defer/` marker) is **not** a settlement and falls through to step 6 (re-audit Neon M2).
6. No send, slot mode WORK_PENDING (the model never reached `bin/turn commit`):
   - re-inject the inbound to the same seat, up to `REINJECT_CAP` (lead 3, others 2) per KEY (`counters/<seat>.json`);
   - after that, run `DF_HOOK=1 bin/turn emergency` (§5.5; `DF_HOOK=1` is only honored outside a seat context (adapter/host); seat identity comes from `seat-launch` ancestry) and post its outbox.

   **Nothing is ever dropped** (re-audit Carbon CRIT-01 / Neon HIGH-02.1).

**Startup sweep** (adapter boot or restart, before the first new message): every slot in mode SEND whose commit is not confirmed is posted now (`dfref.outbox.sweep`). This covers a crash between an emergency/AUTO commit and its post, where BAND will not redeliver anything (re-audit Neon V1.2-HIGH-02.2).

Model check (`sim/protocol_sim_v12.py`, faithful bounded caps, Counter-based invariants): 0 deadlock, 0 CORRUPT and 0 duplicate terminal messages in every scenario up to all faults at 40%, with deferral. `sim/ref_coupled_sim.py` drives the same model through the real `dfref.outbox` (set_slot on every outcome, hook_decision on every abandoned turn): 0 re-injects beyond cap, 0 dropped batons, 0 LIVELOCK, including a seat stuck forever on one WO and hallucinated `band_no_reply` (V1.2.2-DISPOSITION §4).

### 7.4 `bin/preturn-hook` (adapter, before waking the model)

1. Write `inbox/<seat>.json` atomically, with the raw body and the platform `message_id` (`ref/lib/dfref/inbox.py`).
2. Run `bin/turn begin`. For SEND/NO_REPLY (including every AUTO case), the adapter posts or settles directly and does **not** wake the model. Only WORK wakes the model, whose first call re-reads the same result.
3. If the platform does not allow a pre-turn hook, the model's first call does the same thing. It is the same command and the same outbox, so the post-turn hook still guarantees closure.

### 7.5 `bin/vendor-fetch` (builder, job mode)

- Detects the stack from lockfiles and runs `go mod vendor`, `pip download --only-binary=:all: -d vendor/`, or `npm ci --offline=false && npm pack`-style vendoring **inside the allowlisted base image the Dockerfile uses**. Wheels therefore match the build platform (glibc vs musl) (re-audit Neon MED-01).
- It is the only builder command with network access.

## 8. Hooks (`ref/lib/dfref/hookcheck.py`, `ref/hooks/*`)

### 8.1 pre-commit

**Author:** `git var GIT_AUTHOR_IDENT`. bin/turn sets it from `DF_SEAT`.

**Stage resolution** (re-audit CRIT-02.1):
- Let `L` be the latest stage in HEAD state.
- `n = L` if L is OPEN.
- Else, for a lead commit with `DF_TURN=1` that **adds** `plan/stage-<L+1>/state.json` with status OPEN (and L is 0, DONE or BLOCKED): `n = L+1`. That opening commit must also add the ledger.
- factory-bot: `n = L+1`, only if L is DONE or BLOCKED.
- Otherwise a seat commit is refused.

**Path map:**

| Author | May write |
|---|---|
| lead-architect | `plan/stage-<n>/{ledger.md, wo.md}`. With `DF_TURN=1` also `plan/stage-<n>/{state.json, dispatch.md, gate.env, report.md}` and `plan/frozen` (append-only). Never `review/` |
| core-builder | `stage-<n>/**` |
| gate-verifier | `verification/stage-<n>/**`, `review/VERDICT.md`. With `DF_TURN=1` also `review/stage-<n>/**`. Never `plan/` |
| factory-bot | additions under `stage-<n>/` that form an exact copy of `HEAD:stage-<L>` |
| operator | anything (subject `OPERATOR: …`) |

**Global rejects:**
- paths of frozen stages;
- infra paths;
- credentials;
- files over 2 MB outside `stage-<n>/vendor/`;
- build output;
- state JSON with the wrong `schema` prefix or `stage`;
- **deletion** of `plan/frozen` (only append is allowed) and deletion of any `review/` file;
- a staged `review/VERDICT.md` or archive `review/stage-<n>/<WO>-a<k>.md` without a frontmatter block, or whose 8 receipt fields differ from the master receipt in `$DF_STATE/receipts/` (CRLF normalised, outer quotes stripped, `null` = JSON null);
- a staged `review/stage-<n>/receipts/<WO>-a<k>.json` that is not byte-identical to `$DF_STATE/receipts/<n>-<WO>-a<k>.json`;
- a factory-bot commit when `stage-<L>/` was never committed;
- a lead commit adding `plan/stage-<L+1>/state.json` with status BLOCKED unless `DF_HOOK=1` is honored outside a seat context (adapter/host; seat identity comes from `seat-launch` ancestry; the emergency DISPATCH close, §5.5), and such a commit touching anything except that stage's `state.json`, `dispatch.md`, `report.md`.

**Proof:** `ref/tests/test_git_seams.py`, which drives the full two-stage flow, 6 forbidden writes, the state-only-by-bin/turn rule, verdict tampering, frozen append-only, the subject regex, exact factory-bot copy and the private index.

### 8.2 commit-msg

Event subject regex (§3). Operator commits start with `OPERATOR: `. The subject is not visible to pre-commit; that is why V1.2 adds this second hook.

**Backstop:** `--no-verify` and hook edits are caught by gate.sh diff_audit (manifest + path map over the commit range), which returns INFRA.

## 9. `verification/gate.sh run`

### 9.1 Inputs and outputs

**Inputs**, all from git and `$DF_STATE`, never from arguments:
- stage, WO and k from `turn/gate-verifier.json`;
- the candidate is the builder commit of the VERIFY baton;
- scope = BASELINE ∪ REQs of ACCEPTED WOs ∪ REQs of the current WO;
- `gate.env`.

**Tests used:**
- First run in a turn: `HEAD:verification/stage-*/`. Working-tree edits are ignored.
- After a MUTANT_SURVIVED recorded in `mutants/<KEY>.json`: the working tree, if strengthen-only vs HEAD passes (no exemptions).

**Outputs:**
- master receipt `$DF_STATE/receipts/<stage>-<WO>-a<k>.json`;
- `review/VERDICT.md` (frontmatter §11.4 + empty DEFECTS on REJECT) and a copy of the receipt under `review/stage-<n>/receipts/`;
- stdout: VERDICT, ROUTE, REASON, per-step status.

Everything is labelled `darkfactory.run=<run_id>`, pre-swept at start, swept on `trap EXIT`.

### 9.2 Steps (stop at the first FAIL; one internal retry for infra errors only)

| # | Step | Budget | Pass condition |
|---|---|---|---|
| 1 | diff_audit | 15 s | Tests strengthen-only vs HEAD with the guard of §5.3 (now also refuses constant asserts, asserts after an unconditional return/skip, module/class `pytestmark` skips, bare `skip()`, collection/run hooks in any test or conftest file, duplicate class::method ids, syntax errors); repro literals are extracted quote-pair-correctly and standard HTTP header/MIME literals are exempt (re-audit Carbon V1.2-HIGH-04). Infra manifest unchanged; the commit range `last_accepted_sha..candidate` obeys the path map per author; no anti-gaming patterns in `stage-<n>/` (excluding vendor/); repro literals from earlier DEFECTS used in comparisons, **minus any literal in the ledger or dispatch** (`guards.repro_literal_hits`); `(tree, tests_sha256, scope_hash)` not in `rejected` → else TREE; every FROM in the allowlist |
| 2 | static_scan | 10 s | `guards.static_scan`: a **single-pass, string-aware lexer** removes `/* */` and `//` (escapes, template literals and `scheme://` respected; `//` stays in CSS `url()`), `<!-- -->` in markup and `//`/`/* */` inside `<script>`, Python comments via `tokenize`. Unit-test files (`test_*.py`, `*_test.py|go`, `*.test|spec.js|ts`) and `vendor/` are not served and not scanned. Host pattern `(https?:)?//host.tld`; allow localhost/127.0.0.1/0.0.0.0 and `xmlns` w3.org; plus `next/font/google` (re-audit Neon V1.2-CRIT-03.2, Carbon MED-03) |
| 3 | docker_build | 160 s | `git archive <candidate> stage-<n>` → `docker build --network none --pull=never --no-cache -t df-cand:<tree>` (reused if the tag exists) |
| 4 | airgap_boot (Phase A) | 30 s | Fresh container, `--network none --cpus 2 --memory 2g -e PORT=8080`, non-root. **http:** sidecar probe on HEALTH (or TCP). **cli:** `df-execd` runs the HEALTH args |
| 5 | isolated_suite (Phase B) | 140 s | **Fresh** candidate on the `--internal` network, behind `df-faultproxy` in mode `pass` (counts requests by test id). `df-runner` runs `pytest --df-req-scope <scope>`. Tests of a **CHANGED** REQ come from the newest stage dir that defines it; tests of a **BASELINE** REQ are the **union** of every stage dir that marks it, so a shallow test in a later stage can never shadow earlier ones (re-audit Carbon V1.2-MED-01.2). The last WO of a stage also runs the ORGANIZER_CHECKs. Pass = 0 failures, ≥1 test per scope REQ, 0 external requests. Also records `requests_seen` for the current WO's tests |
| 6 | mutation_smoke | 90 s | **Three fresh pairs** `(cand-m<i>, proxy-m<i>)` from `df-cand:<tree>` (no rebuild), run in parallel with `--cpus 0.6 --memory 640m` each, or sequentially if the host has fewer than 4 CPUs. Each pair reruns only the current WO's REQ tests. Operators are seeded by `tree_sha`: **M1** status/exit flip (always applicable when traffic exists), **M2** scalar perturbation, **M3** field drop/truncation. For `cli`, `df-execd` applies plain-text operators: M1 flips exit 0↔1; M2 changes one digit (else one letter) of the first non-empty stdout line; M3 drops the last stdout line (re-audit Neon V1.2-HIGH-04.2). The proxy recomputes `Content-Length`, and mutates only test-traffic responses that are not the HEALTH path and not static assets (css/js/image types). Not applicable → INVALID (not killed) |

`cli` details (re-audit Neon HIGH-03.3):
- `gate.sh` reads `Config.Entrypoint` and `Config.Cmd` with `docker image inspect`.
- It mounts `/opt/darkfactory/df-execd:/df-execd:ro`, runs with `--entrypoint /df-execd` and passes `DF_CLI_TARGET` = the original argv.

### 9.3 Verdict and ROUTE (`ref/lib/dfref/route.py`)

- **Infra error after one retry** → INFRA / ESCALATE / INFRA.
- **Manifest or path violation** → INFRA.
- **TREE** → REJECT / ESCALATE / TREE, with no build.
- **Fail at steps 1–5** → REJECT, then the first match below:
  1. `k == 3` → ESCALATE ATTEMPTS;
  2. same signature as the previous attempt and the failing count did not shrink → ESCALATE SIGNATURE;
  3. `repairs_sent ≥ cap` → ESCALATE REPAIR_CAP;
  4. otherwise → REPAIR at k+1.

  `signature = sha256(failed_step | sorted failing ids | first assertion class)[:16]`.
- **Step 6** (`route.mutation_decision`; the record lives in `mutants/<KEY>.json`, owned by gate.sh, so it survives across the reruns of one turn — re-audit CRIT-04.1):

| Condition | Result |
|---|---|
| `requests_seen == 0` | WEAK_TESTS / ESCALATE / WEAK_TESTS (no "skipped ACCEPT" any more) |
| No survivor | ACCEPT |
| First survival | MUTANT_SURVIVED / NONE (the verifier strengthens) |
| Rerun with unchanged `tests_sha256` | MUTANT_SURVIVED again, **not counted** |
| Second counted survival, M1 dead, only M2/M3 survive | ACCEPT with `metrics.mutation: weak` |
| Second counted survival, M1 survives | WEAK_TESTS / ESCALATE (AUTO retest) |

### 9.4 Review-state delta (applied by bin/turn commit at VERIFY)

| Event | Delta |
|---|---|
| REJECT | append `(tree, tests, scope)` to `rejected`; `signatures[WO] = {k, sig, n_failed}` |
| REPAIR | `repairs_sent += 1` |
| ACCEPT | archive the verdict |

`last_accepted_sha` lives in plan state (written by AUTO ACCEPTED).

## 10. Test-runner contract

- Tests live in `verification/stage-<n>/test_*.py`. Every test carries `@pytest.mark.req("REQ-xx")`.
- Plugin `df_req`: `--df-req-scope`, `--df-req-report`; an unmarked test is a collection error.
- **Fixtures:**

| Fixture | Behaviour |
|---|---|
| `base_url` | `http://sut:8080` |
| `http` | requests session, timeout 10 s |
| `page` | Playwright page: routes `**/*` and aborts any host other than `sut` (`EXTERNAL_REQUEST` failure); console errors fail the test except a 404 for `/favicon.ico` |
| `run_cli(args, stdin=None, timeout=20)` | `(exit, stdout, stderr)` via `df-execd` |

- **Forbidden in tests:** reading candidate source, any network other than `sut`, sleeps over 5 s, skip/xfail.
- **`gate.env`:** `INTERFACE`, `HEALTH`, `ORGANIZER_CHECK_<i>` (UI routes come from the verifier's tests, which follow the ledger). If the ledger says `unspecified`, the builder's RUN.md first two lines are used.

## 11. Schemas

### 11.1 `plan/stage-<n>/state.json` (lead-authored only)

```json
{"schema":"df.plan/1.2","stage":2,"status":"OPEN|DONE|BLOCKED","dispatch_author":"@handle","dispatch_tag":"D1a2b3c4d",
 "interface":"http|cli","health":"/path|tcp|args","current":"TESTS|TESTS.r2|WO-03|WO-03.r1a|DONE|BLOCKED",
 "n_wo_initial":7,"icap":7,"interventions":0,"baseline_reqs":["REQ-01"],"changed_reqs":[],"retest_reqs":[],
 "last_accepted_sha":null,"stage_init_sha":"<INIT commit or null>","dispatch_message_id":"…",
 "wo_order":["WO-01","WO-02"],
 "wo":{"WO-01":{"reqs":["REQ-02"],"status":"PENDING|IN_PROGRESS|ACCEPTED|SUPERSEDED","restore":"last_accepted|keep",
                "accepted_sha":null,"parent":null}}}
```

### 11.2 `review/stage-<n>/state.json` (verifier-authored only; created by the first WRITE_TESTS)

```json
{"schema":"df.review/1.2","stage":2,"cap":14,"repairs_sent":3,"tests_version":2,"tests_sha256":"…",
 "rejected":[{"tree":"…","tests":"…","scope":"…"}],"signatures":{"WO-02":{"k":2,"sig":"…","n_failed":3}},
 "verdicts":["review/stage-2/WO-01-a1.md"]}
```

### 11.3 Receipt (master in `$DF_STATE/receipts/`, copy in `review/stage-<n>/receipts/`)

```json
{"schema":"df.receipt/1.2","run_id":"…","key":"S2/WO-02/A2/VERIFY","stage":2,"work_order":"WO-02","attempt":2,
 "commit_sha":"<candidate>","tree_sha":"…","tests_sha256":"…","tests_source":"HEAD|worktree-after-mutant",
 "scope":["REQ-01"],"scope_hash":"…","verdict":"ACCEPT|REJECT|MUTANT_SURVIVED|WEAK_TESTS|INFRA",
 "route":"ACCEPTED|REPAIR|ESCALATE|NONE","reason":"NONE|ATTEMPTS|SIGNATURE|TREE|REPAIR_CAP|INFRA|WEAK_TESTS",
 "signature":null,"exit_codes":{"diff_audit":0,"static_scan":0,"docker_build":0,"airgap_boot":0,"isolated_suite":0,"mutation_smoke":0},
 "metrics":{"tests_total":12,"tests_failed":0,"failing_ids":[],"requests_seen":31,
            "mutants":{"M1":"killed","M2":"killed","M3":"invalid"},"mutation":"ok|weak","durations_s":{}},
 "gate_sha256":"…","hmac":null}
```

### 11.4 `review/VERDICT.md`

Gate-written frontmatter (`stage`, `work_order`, `attempt`, `commit_sha`, `verdict`, `route`, `reason`, `exit_codes`, `metrics`, `tests_sha256`, `receipt`), then `## DEFECTS` written by the verifier: ≤5 items, ≤1,200 tokens, black-box, no `verification/` paths.

### 11.5 `$DF_STATE/mutants/<KEY>.json`

`{"survivals": 1, "tests": ["<sha of run 1>"]}`

### 11.6 `$DF_STATE/inbox/<seat>.json`

`{"seat":"…","sender":"@…","message_id":"…","body":"<raw>","received_at":"…"}`

### 11.7 `$DF_STATE/outbox/<seat>.json` (slot) and `$DF_STATE/confirmed/<seat>.jsonl` (set)

Slot, overwritten every turn (`dfref.outbox.set_slot`):

`{"key":"S2/WO-02/A1/BUILD","mode":"SEND|NO_REPLY|WORK_PENDING","to":"@…","message":"…","commit":"…","confirmed":false}`

Counters, per KEY, never reset by slot writes (`dfref.outbox.bump/count`):

`{"reinjects":{"S2/WO-02/A1/BUILD":1},"defers":{"S2/WO-03/A1/VERIFY":2}}`

Confirmed set, append-only, one commit sha per line, never rewritten. Replay, terminal-note and baton-locate decisions read **only this set**. The V1.2 single-slot design forgot earlier confirmations: 699/1000 runs sent duplicate terminal messages (up to 103 copies) and 1 LIVELOCKed at dup 15%, reproduced in `repro/v1.2/outbox_variants.txt` (re-audit Neon V1.2-CRIT-01).

### 11.8 Plan file grammar

```
# plan/stage-<n>/ledger.md
INTERFACE: http|cli|unspecified
HEALTH: <path>|tcp|<cli args>|unspecified
CONSTRAINT: <text>                 (0..n)
ORGANIZER_CHECK: <command>         (0..n)
ASSUMPTION-<xx>: <text>            (0..n)
REQ-<xx> | NEW|CHANGED|BASELINE | <observable behaviour> | <black-box check> | "<dispatch quote>"

# plan/stage-<n>/wo.md
WO-<xx>[.r<i><a-c>] | REQ-<xx>[, REQ-<yy>[, REQ-<zz>]] | <goal> | <done-when>
```

REQ ids are global and stable across stages. `RUN.md` starts with `INTERFACE:` and `HEALTH:`.

## 12. Mandate ↔ contract sync matrix

| Mandate reference | Defined in |
|---|---|
| `bin/run begin -- bin/turn begin` (reads the inbox, never pasted); OUTCOME WORK/SEND/NO_REPLY; "obey any OUTCOME a bin/* tool prints" | §4, §6.3, §7.4 |
| `bin/run commit -- bin/turn commit` (every commit goes through bin/run, like every command) · `--action VERIFY` · `--action BLOCKED --reason <R> --note` · `--action ESCALATE --reason NO_PROGRESS` · `--retest <REQ IDs>` | §5.2, §6.2 |
| Header incl. REASON values (… WEAK_TESTS …) | §3 |
| Lead: three plan fixes; "accepted work, ready tests, lost batons and spent budgets are handled by bin/turn" | §5.2, §5.4 |
| Builder: `bin/run pre -- bin/preflight` (RUNNING → again), `bin/run vf -- bin/vendor-fetch`, "starts from the last accepted code", RUN.md HEALTH path/tcp/cli args | §6.3, §7.2, §7.5, §4.5 |
| Verifier: `bin/run gate -- verification/gate.sh run` (RUNNING → again); "tests the committed tests"; edit tests in VERIFY only after MUTANT_SURVIVED; tightening in place allowed; fresh-container mutants | §9.1–9.3, §5.3 |
| `bin/run` 120 s, `-c`, ≤4,000 chars, `>/tmp/bg.log 2>&1 </dev/null &`, 20-call banner | §6 |
| Hook-enforced ownership, frozen stages, credentials, no rooms/BAND memory | §8, §2 |

`tools/lint12.py` checks the mandate side (33–39 invariants per file). `ref/tests` checks the executable seams.

## 13. Acceptance tests (MUST pass before kickoff)

| # | Test | Status in V1.2 package |
|---|---|---|
| T1 | Redelivered baton → replay only while the outbox is unconfirmed; never a second post after confirmation | sim v12 + Stage 2 unit |
| T2 | Kill between work and commit → same KEY keeps the work; commit succeeds | Stage 2 unit (gitops ready) |
| T3 | Stray `git add` in the main index does not leak into a seat commit | **ref: passing** |
| T4 | Forbidden writes (6 cases), state only via bin/turn, frozen, factory-bot exact copy, subject regex | **ref: passing** |
| T5 | Builder deny rules + git pathspec rewrite | **ref: passing** |
| T6 | Timeout kills the whole process group | **ref: passing** |
| T7 | Unvendored dependency → gate REJECT at docker_build; preflight shows the same | Stage 2 (Docker) |
| T8 | Inline script + data-URI font + mandate CSP → Phase B passes | Stage 2 (Docker) |
| T9 | External host in a page → static_scan FAIL; the Phase B guard also fails; comment URLs ignored | **ref (scan): passing**; Docker part Stage 2 |
| T10 | Same `(tree, tests, scope)` → ESCALATE TREE without a build | Stage 2 (route ready) |
| T11 | Mutation: first survival; rerun with unchanged tests not counted; second survival M2-only → ACCEPT weak; M1 survives → WEAK_TESTS; zero traffic → WEAK_TESTS | **ref (route): passing**; Docker part Stage 2 |
| T12 | VERDICT frontmatter tampering refused (hook + receipt) | **ref: passing** |
| T13 | Stage 2 BASELINE REQ tests from stage-1 run in every Stage 2 gate | Stage 2 |
| T14 | `FROM scratch` http + `HEALTH: tcp`; `cli` via image-inspect entrypoint | Stage 2 (Docker) |
| T15 | Model ends with plain text / nothing → outbox posted, or re-inject ≤ cap, then emergency; never silence | sim v12 + Stage 2 adapter |
| T16 | `python3 sim/protocol_sim_v12.py 1000` → 0 CORRUPT, 0 LIVELOCK, 0 DEADLOCK, 0 duplicate terminal, incl. deferral | **passing** (V1.2.1-DISPOSITION §4) |
| T17 | 9B dry run, 2 stages → zero human messages between dispatch and STAGE_DONE | Stage 2 |
| T18 | Stage 1 open, WRITE_TESTS, BUILD, VERIFY, stage close, Stage 2 init + open pass the real hooks | **ref: passing** |
| T19 | Dispatch with `$PORT`, backticks, `.env`, `docker`, `EOF`, quotes, `->`, `verification/` → byte-exact in the inbox and dispatch.md; `bin/run begin -- bin/turn begin` never DENIED | **ref: passing** |
| T20 | Verifier deletes a failing test mid-VERIFY → gate uses HEAD tests; commit REFUSED | **ref (guard): passing**; gate wiring Stage 2 |
| T21 | Attachable gate job survives the client being killed and is never started twice | **ref: passing** |
| T22 | Builder BLOCKED commits nothing; the next WO starts from the last accepted tree | **ref: passing** |
| T23 | In-place assert tightening accepted; assert removal/skip refused; retest REQs exempt | **ref: passing** |
| T24 | Spec literals in DEFECTS are not flagged as hard-coding | **ref: passing** |
| T25 | Ledger-only clarification creates an auto child and routes to WRITE_TESTS; `--retest` routes to WRITE_TESTS; ESCALATE while TESTS* → `TESTS.r<i>` | sim v12 + Stage 2 unit |
| T26 | Vendored `dist/`, `build/`, `node_modules/` under `stage-*/vendor/` are committed; the same dirs outside vendor are not | **ref: passing** |
| T27 | `stage_init` twice → one INIT commit; previous stage without code → empty start; `restore_dir` refuses a subtree sha without touching files | **ref: passing** |
| T28 | An undelivered gate/preflight job of an old KEY never answers a new KEY; real exit code delivered; dead runner → 137, never stuck in RUNNING | **ref: passing** |
| T29 | Turn budget exhausted → `OUTCOME: NO_REPLY` + DEFERRED + `defer/` file; after the job ends `done` wins over the budget | **ref: passing** |
| T30 | Builder denials: `git -C . commit`, `git -c … add`, `cat verification`, `git log -p` in `-c`, `cat-file`, `archive`, `$DF_STATE` paths, `bin/turn emergency`; `git log -p [-- .]` and `git show` never print verification content | **ref: passing** |
| T31 | 20 unchanged calls → NO-PROGRESS banner, reset by a file change; background groups recorded and reaped | **ref: passing** |
| T32 | Strengthen-only refuses `assert True`, early return, module `pytestmark` skip, bare `skip()`, `skipif`; class methods do not collide; multi-arg `req`; conftest collection hooks and syntax errors are errors | **ref: passing** |
| T33 | static_scan lexer: `"/*"` strings cannot hide a CDN; escaped backslash; CSS `url(//…)`; inline Python comments, `<script>` comments and unit-test files are not flagged | **ref: passing** |
| T34 | Repro literals: quote parity correct; `Content-Type`/`application/json` comparisons are not hard-coding | **ref: passing** |
| T35 | `plan/frozen` deletion refused; VERDICT without frontmatter refused; quoted YAML + CRLF + `null` accepted; receipt copy and archive must match the master | **ref: passing** |
| T36 | Confirmed set survives later turns; hook order (defer first, stale slot never posted, re-inject cap then EMERGENCY); startup sweep finds unconfirmed SEND | **ref: passing** |
| T37 | Re-inject cap reached across wakes of one KEY and across interleaved turns of other KEYs; hallucinated `band_no_reply` on WORK → REINJECT | **ref: passing** |
| T38 | A wake clears a stale `defer/` marker; a SEND slot is then posted | **ref: passing** |
| T39 | Emergency DISPATCH close (stage 1 and stage > 1) passes the hook with `DF_HOOK=1`; without it, or with a ledger, it is refused *(frozen `ref/` retains the `DF_HOOK=1` contract)* | **ref: passing** |
| T40 | Builder: newline, `VAR=` prefix, subshell, `env`/`timeout` wrapper, `bash -c`, `python3 -c` git → 126 and no leak; newline `curl` → 126; nested git writes → 126 for every seat | **ref: passing** |
| T41 | `git blame <file>` works for the builder; a receipts target is denied; verifier DEFECTS edits reset NO-PROGRESS | **ref: passing** |
| T42 | `bin/vendor-fetch` filling `vendor/` re-attaches to one job; defer cap 3 then `EXIT 124`; `OUTCOME` stays the first line | **ref: passing** |
| T43 | Playwright `expect(...).to_…()` and `pytest.raises` count; hollow `expect(x)`, `expect(True)` and `pass` do not; `stage_init` re-call never overwrites work on disk | **ref: passing** |
| T44 | `sim/ref_coupled_sim.py`: real `dfref.outbox` → 0 re-injects beyond cap, 0 dropped batons, 0 LIVELOCK | **passing** (V1.2.2-DISPOSITION §4) |

## 14. VERIFY LOCALLY and residual risks

**VERIFY LOCALLY:**
1. Adapter pre/post-turn hook points with tool-call visibility, and posting through the adapter client.
2. `turn_timeout_s = 1200` honoured; if not, set `turn_budget_s` and rely on §6.3 deferral.
3. OpenCode bash tool timeout override.
4. Per-seat path deny in OpenCode.
5. `band_create_chatroom` deny.
6. `docker build --network none --pull=never` with pinned bases on WSL2.
7. Chromium start time inside `--internal`.
8. Real gate wall time on the slowest stack < 445 s.
9. After a turn closed with `band_no_reply`, the adapter can post an unsolicited message as the seat (needed by the deferred re-inject, emergency and startup sweep) (re-audit Neon V1.2-HIGH-01.3).

**Residuals:**
- **R1:** if the adapter cannot run hooks at all, the factory falls back to V1.1 behaviour (model-only closure), which is fragile at the dispatch turn. Check this on day 1.
- **R2:** the simulator models bin/turn and the hooks, not model obedience. T17 measures obedience.
- **R3:** with one UID, read isolation of `verification/` is advisory until Tier-2.
- **R4:** output-level mutation does not measure internal branch coverage.
- **R5:** token and rate cost per BAND turn is several LLM requests. AUTO cases and pre-run reduce it, but it still needs budgeting.
- **R6:** the `ref/` kit covers git, hooks, bin/run, guards, route and the outbox/hook decision logic. Docker-dependent steps (T7–T10, T13, T14) and the adapter's real hook wiring are specified but not yet executed.

---

## 15. V1.3.6 Infrastructure Amendments (SEATCTX, Fail-Closed Release Gate, Score Lab, Multi-Part Handoffs, FINAL_REPORT)

### 15.1 SEATCTX and `seat-launch` Process Ancestry (A3-24)

In production (`bin/lib/dfref/seatctx.py`, `host/seat-launch`, `host/factory-ctl`), every OpenCode worker is spawned under `seat-launch`. Process ancestry is authoritative:

- `DF_HOOK=1` is only honored outside a seat context (adapter/host); seat identity comes from `seat-launch` ancestry, never from forged child environment variables (`DF_SEAT`, `DF_REPO`, `DF_STATE`, `DF_CONFIG`).
- Host-only commands (`bin/turn emergency`, `bin/turn sweep`, `bin/preturn-hook`, `bin/outbox-hook`) refuse execution whenever called from inside a `seat-launch` descendant process tree.
- `bin/lib/dfref/seatctx.py` verifies `bin/turn` ancestry via `/proc/<pid>/cmdline` + `/proc/<pid>/exe` realpath checks (rejecting `exec -a` spoofing while accepting legitimate Python invocations of `<repo>/bin/turn`).
- Frozen `ref/` remains byte-identical (`FREEZE.md`) and continues to test the reference `DF_HOOK=1` contract (`ref/tests/`).

### 15.2 Fail-Closed Release Gate (`K10`, `bin/lib/dfturn/releasegate.py`)

All stage-closing paths on official tracks pass through the single decision functions `releasegate.gate()` and `releasegate.route()`:

- Every `bin/release-check` receipt records `official` (`bool`) and `stage_tree` (`git rev-parse HEAD:stage-N`); stale receipts whose `stage_tree` differs from current `HEAD:stage-N` are rejected.
- On official tracks, `CRAFT_APPROVED` requires a fresh receipt with `PASS` (or post-polish `CLAIMED_WITH_FAILURES`, which closes `STAGE_DONE` with an evidence line). `OVERSHOOT`, `FAIL`, `ERROR`, or pre-polish `CLAIMED_WITH_FAILURES` block approval and require `CRAFT_POLISH`. `UNAVAILABLE` or `ERROR` on an official track routes to `STAGE_BLOCKED(INFRA)`.
- After `WO-POLISH` is accepted on an official track, the engine routes to a mandatory post-polish `CRAFT_REVIEW` (`RECHECK`) instead of closing `STAGE_DONE` directly.
- `--reason NO_PROGRESS` commits from `@craft-reviewer` are accepted by `bin/turn commit` and adjudicated fail-closed on the lead side (`STAGE_BLOCKED(PROTOCOL)` if the release gate does not pass).
- The multi-spec queue reuses fresh receipts on `NEED_RELEASE_CHECK` without redundant host runs. `bin/release-check --selftest` verifies `df-harness-runner` presence, enforced by `factory-ctl fresh-run`.

### 15.3 Isolated Score Lab (`K12`, `bin/score-lab`, `bin/lib/dfturn/scorelab.py`)

- Human dispatches may include `EVALUATOR: <absolute path>` alongside `SPEC_FILE: <absolute path>` via `specfile.parse_dispatch_directives()` (leaving `requested_paths()` unchanged).
- The evaluator is an operator-supplied standalone single-file script materialized read-only (`0444`) under `$DF_STATE` with SHA-256 tracking across queued stages; absolute host paths are never written to `state.json`.
- `bin/score-lab <N>` (allowed for `@core-builder` and `@craft-reviewer`, denied for `@lead-architect` and `@gate-verifier`) runs the evaluator in a hardened container (isolated `--internal` Docker network reaching only candidate `cand:8080`, `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 512`, `--memory 2g`, `--cpus 2`, `--tmpfs /tmp:rw,size=256m`, non-root `--user`, `:ro` evaluator mount, single writable `/out`).
- Evaluator stdout/stderr are discarded unread to prevent source exfiltration; only `/out/score.json` matching the strict numeric-only whitelist is accepted. Receipts are stored solely in `$DF_STATE/receipts/` (never in the repository) and summarized via a `Score lab:` line in `CRAFT_REVIEW`/`STAGE_DONE` handoffs when fresh.

### 15.4 Multi-Part Handoffs (`K11a`, `bin/lib/dfturn/handoff.py`, `adapter.py`)

- The outbox schema is unchanged (`slot["message"]` holds the complete handoff, removing the 24,000-character truncation cap).
- Messages exceeding 20,000 characters are deterministically split by `split_handoff_parts()` into `M` sequential parts carrying `[HANDOFF_PART i/M KEY=<turn_key> COMMIT=<sha7> SHA=<sha256[:16]> LEN=<len>]` headers (up to 12 parts of ≤20,000 chars), each repeating the identical `@mention` so BAND delivers every part to the recipient seat.
- The receiving adapter buffers incoming parts on disk (`0600`) without running `preturn-hook` or waking the LLM until part `M/M` arrives and passes SHA/length verification, surviving adapter restarts and interleaved non-part messages. If incomplete parts age past 120 seconds, an orphan timeout delivers one turn annotated with `HANDOFF_PARTS_MISSING` and logs a structured JSONL event.

### 15.5 Multi-Spec Queue & `FINAL_REPORT` (`B2 T6`)

- Human dispatches may queue multiple `SPEC_FILE:` stages in one message. When a stage reaches `STAGE_DONE`, the adapter advances to the next queued spec automatically after reusing or obtaining a fresh release check.
- When the final queued stage completes (or halts on `STAGE_BLOCKED`), the host/adapter generates and posts `FINAL_REPORT` deterministically; seats never author `FINAL_REPORT`.

## 16. V1.3.7 Hardening, Spec Fidelity & Benchmark Contract (B4 + B5)

Batch 4 (`T16`–`T18b`) and Batch 5 (`T19`–`T21`) extend the V1.3.6 infrastructure contract while leaving frozen `ref/**`, `scoreloop.py`, `releasegate.py`, and the core mutation and SLA math blocks unchanged:

### 16.1 Strict Readiness, Non-Leaky Release Failure Summaries & Configurable Limits (`T16`, `T17`)

- `bin/lib/dfturn/health_probe.py` enforces strict HTTP 200 readiness (requiring JSON `status == "ok"` when `health_require_status_ok` is enabled, rejecting non-200 and malformed payloads). Phase-A readiness probes pass `-i` to `docker run` so the piped Python probe actually executes in the container.
- `bin/release-check` records bounded `FAILURE_SUMMARIES` in a sidecar under `$DF_STATE` (never leaking pytest node IDs into `craft-review.md`, enforced by `hookcheck`) and prints sanitized failure summaries solely on `@craft-reviewer` stdout.
- `host/config.json` controls `max_reqs_per_wo` (raised to `12` at `T21`), `run_max_output_chars` (`8000`), `bench_timeout_s`, `bench_seeds`, and `score_opt_cap` while keeping code defaults backward-compatible. `gate_core` separates cached build tags (`df-cand-c:`) from `--no-cache` tags (`df-cand:`), and shared secret-name scrubbing covers all Docker CLI and `airgap.sh` invocations.

### 16.2 Materialized `MATERIALS:`, Isolated `bin/bench` & Deterministic `WO-SCORE` (`T18a`, `T18b`, `T19`)

- `specfile.parse_dispatch()` parses optional `MATERIALS:` paths inside `kickoff_roots` alongside `SPEC_FILE:` and `EVALUATOR:`, materializing read-only files under `plan/stage-N/materials/` (while `parse_dispatch_directives()` remains unchanged).
- `bin/bench <N>` runs builder-authored `stage-N/bench/run.py` inside a hardened container against host-generated seeds (`100_000_000..999_999_999`, `K>=3`, masked from diagnostics, scanned against source literals) with pre-export and post-export symlink refusal (`O_NOFOLLOW` on `/out/bench.json`), `ERROR` exit 4 on corrupt seed files, 4800s `bin/run` timeout, and strict finite-float receipt coercion (`_bench_receipt_state`).
- When a ledger declares `SCORE_OBJECTIVE:` and `BASELINE_ENV:`, the engine schedules deterministic `WO-SCORE` iterations (`scoreloop.decide`) with `stage-N/bench/` frozen during optimization and automatic rollback on regression or stall (`--action BLOCKED --reason NO_PROGRESS`).

### 16.3 Handoff Spec Fidelity, Auth-Aware SLA, `capture_ui_state` & F-21 `O_NOFOLLOW` (`T20a`, `T20b`)

- Eligible turns (`WRITE_TESTS`, `BUILD`, `REPAIR`, `RETEST`, `WO-SCORE`, `CRAFT_REVIEW`, `RECHECK`) embed the full sanitized `plan/stage-N/dispatch.md` specification (or a line-count pointer when exceeding 60,000 characters; never truncated) plus a `Materials:` directory summary, placed before `sanitize_handoff()` so protocol headers and `@mention` routing remain intact.
- `verification/lib/sla_probe.py` classifies all-401/403 anonymous probe responses as `AUTH_REQUIRED` advisory (never false-green `PASS`), while `bin/turn` unconditionally enforces `@pytest.mark.sla` coverage whenever numeric SLA limits are declared (`SLA_TEST_MISSING`).
- `verification/lib/df_req.py` deduplicates all top-level definitions and exposes `capture_ui_state(page, name)` (active only for non-mutant `pb` runs via `DF_UI_STATE_DIR=/df-out/ui-states`, up to 6 fixed slots `ui-state-[1-6](-mobile).jpg` plus sanitized `ui-states.json`, committed only on `ACCEPT` and listed in `CRAFT_REVIEW` handoffs).
- **F-21 Container-Writable Read Hardening:** Every host read from container-writable directories (`gate_core` `report.json`, `proxy.json`, `junit.xml`, `sla-probe.json`, `ui-audit.json`, `ui-preview*.jpg`, `ui-states/`, `ctrl` requests, and `bin/test-preflight` outputs) uses `safeio` (`O_NOFOLLOW` + `S_ISREG` + pre-read size cap; `O_DIRECTORY|O_NOFOLLOW` + `dir_fd` for `ui-states/`), preventing host-file exfiltration via container-planted symlinks.
