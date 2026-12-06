# Stage 2 Infrastructure Contract — V1.1 (final)

**Normative.** "MUST" items are acceptance criteria for the Stage 2 build. Every command, flag, file, action and reason that a V1.1 mandate names is defined here (§12 lists them). When the two disagree, the mandate text is the contract and this file is the bug.
**Tiers.** Tier-1 is required before kickoff. Tier-2 is hardening, built only if the time box allows. Items marked VERIFY LOCALLY depend on platform behaviour that has not been tested yet.

---

## 1. Repository layout

```
FACTORY.md                      operator/judge overview (seats never need it; must not contradict mandates)
mandates/{lead-architect,core-builder,gate-verifier}.md
bin/turn  bin/run  bin/preflight  bin/stage-init  bin/outbox-hook  bin/lib/   (operator-owned, manifest-pinned)
.githooks/pre-commit                          core.hooksPath=.githooks
.gitignore                                    credentials, build output, node_modules/, .venv/, dist/, target/, .next/
plan/frozen                                   append-only list of frozen stage dirs ("stage-1/")
plan/stage-<n>/{dispatch.md, ledger.md, wo.md, state.json, gate.env, report.md}
stage-<n>/                                    service: source, Dockerfile, RUN.md, unit tests, lockfiles, vendor/
verification/gate.sh  verification/lib/       (operator-owned, manifest-pinned)
verification/stage-<n>/                       verifier's pytest files (+ optional conftest helpers)
review/VERDICT.md                             latest verdict (YAML frontmatter + DEFECTS)
review/stage-<n>/{state.json, <WO>-a<k>.md, receipts/<WO>-a<k>.json}
```

Outside the repo:
- `/opt/darkfactory/` (operator, read-only to seats) holds `manifest.sha256`, `base-images.txt` (pinned digests) and `config.json`.
- `/var/factory/` holds `turn/<seat>.json`, `outbox/<seat>.json`, `logs/<seat>/`, `logs/gate/`, `preflight/<tree>.ok` and `nudged.json`.

Who writes what:
- Seats write only their own paths (mandate §1).
- `state.json`, `gate.env`, `report.md`, `dispatch.md`, `plan/frozen`, `review/stage-<n>/**` and the frontmatter of `review/VERDICT.md` are written **only by bin/turn or gate.sh**.

## 2. Host and harness prerequisites

| Item | Tier | Requirement |
|---|---|---|
| Seat identity | 1 | Each OpenCode seat is launched with env `DF_SEAT=lead-architect\|core-builder\|gate-verifier`, `DF_HANDLE=@<seat>`, `DF_REPO=<abs path>`, plus a git author `<seat> <seat@factory.local>`. The model cannot change these. |
| Adapter | 1 | Headless Python `OpencodeAdapter`, `turn_timeout_s = 1200`, `fallback_send_agent_text = False`, post-turn hook = `bin/outbox-hook` (§7.3). VERIFY LOCALLY that the hook point exists and that 1200 s is honoured. |
| Tool permissions | 1 | Per-seat OpenCode config: deny `band_create_chatroom` and BAND memory/file tools for every seat; builder read/glob/grep tools deny `verification/**`, `/var/factory/logs/gate/**`, `/opt/darkfactory/**`; deny credential paths for every seat. VERIFY LOCALLY that path-level read deny is supported. Where it is not, the prompt plus `bin/run` is the Tier-1 control. |
| Images | 1 | Pre-pulled base images from `base-images.txt` (pinned by digest); `df-runner:<ver>` (Python 3, pytest, requests, Playwright + Chromium, plugin `df_req`, fixtures §10); `df-faultproxy:<ver>`; `df-execd` static binary (for `cli`). |
| Infra manifest | 1 | `manifest.sha256` covers `bin/**`, `.githooks/**`, `mandates/**`, `verification/gate.sh`, `verification/lib/**`, `FACTORY.md`. `gate.sh` diff_audit and `bin/turn` both verify it. |
| Credentials | 1 | `agent_config.yaml`, `.env*`, `*.key`, `*.pem`, `id_*` are in `.gitignore` and hook-rejected. API keys are passed only as adapter env. |
| Seat UIDs | 2 | Linux users `df-arch`, `df-build`, `df-verif`, `df-gate`. `verification/` and `logs/gate` are mode 0750 group df-verif. `gate.sh` runs as `df-gate` via a sudo rule. Receipts carry an HMAC with key `/opt/darkfactory/gate.key` (0400 df-gate). |
| Idle watchdog | 2 | If no room activity for 2 × `turn_timeout_s` while the latest stage is OPEN, re-deliver the git-located baton (§4.4) once per KEY through the outbox. This covers silent turns (residual R2). |

## 3. Message, KEY and commit formats

**ROUTE** (action → receiver):

| Action | Receiver |
|---|---|
| WRITE_TESTS, VERIFY | @gate-verifier |
| BUILD, REPAIR | @core-builder |
| TESTS_READY, ACCEPTED, ESCALATE, BLOCKED | @lead-architect |
| STAGE_DONE, STAGE_BLOCKED | `dispatch_author` (only from @lead-architect; any other seat forwards to @lead-architect) |

**Outbound MESSAGE**, printed by bin/turn and sent verbatim:

```
@<to>
STAGE: <n>
WORK_ORDER_ID: <PLAN | TESTS | TESTS.r<i> | WO-xx | WO-xx.r<i>[a-c] | DONE | BLOCKED>
ATTEMPT: <k>/3
COMMIT_SHA: <40-hex sha of the event commit that produced this message>
ARTIFACTS: <comma-separated repo paths, or none>
ACTION_REQUIRED: <action>
REASON: <NONE | ATTEMPTS | SIGNATURE | TREE | REPAIR_CAP | INFRA | NO_PROGRESS | REFLECTIONS | AMBIGUOUS | DISPUTE | PROTOCOL>
[VIA: <REPLAY | NUDGE | FORWARD> <sha7 of HEAD at send>]
<≤6 summary lines, no other @mention>
```

Rules:
- **KEY** of an inbound baton is `S<n>/<WO>/A<k>/<ACTION>`. A human dispatch has KEY `S<n>/PLAN/A1/DISPATCH`. A malformed message escalated as PROTOCOL has KEY `S<n>/PROTO-<sha12>/A1/PROTOCOL`, where `sha12` = `sha256(sender + "\n" + body)[:12]`.
- **TAG** of an inbound message:
  - dispatch: `D<sha8 of body>`;
  - plain baton: `B`;
  - VIA REPLAY/NUDGE/FORWARD: `R<sha7>` / `N<sha7>` / `F<sha7>`;
  - PROTOCOL: `P`.
- **Event commit subject**, exactly one per handled KEY: `<KEY> -> <OUT_ACTION> in:<TAG>`, matching `^S\d+/[A-Za-z0-9.\-]+/A[1-3]/[A-Z_]+ -> [A-Z_]+ in:(D[0-9a-f]{8}|B|[RNF][0-9a-f]{7}|P)$`.
- **Commit body:** the MESSAGE without the `@<to>` and `COMMIT_SHA` lines, then `TO: @<to>`, `SUMMARY:` and an optional `NOTE:`. A replay rebuilds the message from the body plus the commit's own SHA.
- `ARTIFACTS` is `none` for a commit with no file change (a builder re-handoff of an identical tree is an empty commit).
- `ATTEMPT` starts at 1 for every WO id, increments only on REPAIR, and is 1 on TESTS, PROTOCOL and terminal messages.

## 4. `bin/turn begin --from <sender handle>` (message on stdin)

### 4.1 Contract

- Read-only with respect to the repo, except the PROTOCOL escalation commit (§4.5). It takes `flock /var/factory/git.lock` (30 s), reads state **only** from `HEAD` (`git show HEAD:plan/stage-<n>/state.json`), and resets the seat's turn counter.
- It writes `/var/factory/turn/<seat>.json` (§11.5) and prints exactly one of three outputs, ≤4,000 chars:

```
OUTCOME: NO_REPLY
WHY: <one line>
```

```
OUTCOME: SEND
TO: @<handle>
MESSAGE:
<message, verbatim>
```

```
OUTCOME: WORK
CASE: <DISPATCH|WRITE_TESTS|BUILD|REPAIR|VERIFY|TESTS_READY|ACCEPTED|ESCALATE|BLOCKED|PROTOCOL>
STAGE: <n>   WO: <id>   ATTEMPT: <k>/3
TASK:
<case-specific block, §4.6>
NEXT: <the exact bin/turn commit command line to run when done>
```

### 4.2 Classification order (first match wins)

1. **Human sender.** The sender is not one of the three seat handles.
   - Latest stage is OPEN and the DISPATCH KEY of that stage is answered:
     - TAG equals that commit's `in:` → **SEND** a replay (VIA REPLAY);
     - otherwise **NO_REPLY**. There is no mid-stage steering.
   - No stage exists, or the latest stage is DONE or BLOCKED → **WORK / DISPATCH** for `n = latest + 1`.
2. **Unusable header**, meaning any of: a required line is missing; the values fail their regexes; `COMMIT_SHA` is not an ancestor of HEAD; the message is code-fenced or carries prose only. Go to §4.4.
3. **Answered KEY** (P1/P2). A commit with subject prefix `<KEY> -> ` exists. If its author is this seat and its `in:` equals the inbound TAG → **SEND** the stored outbound (VIA REPLAY); otherwise **NO_REPLY**.
4. **Terminal note.** The inbound action is STAGE_DONE or STAGE_BLOCKED and the WO equals the stage's `current`. From @lead-architect → **SEND** to `dispatch_author`; any other seat → **SEND** to @lead-architect.
5. **Terminal guard.** Stage status is not OPEN → **NO_REPLY**.
6. **Stale.** The WO differs from `current`, or `k` is below the attempt recorded for `current` → **NO_REPLY**.
7. **Misroute.** `ROUTE[action]` is not this seat → **SEND** to the ROUTE receiver (VIA FORWARD).
8. **Otherwise** → **WORK** with CASE = inbound action.

### 4.3 Parsing tolerance

- Strip `@`, surrounding whitespace and code fences, and match header keys case-insensitively. The first `@handle` line, if present, is ignored.
- Unknown extra lines are ignored. Two header blocks in one message → unusable.

### 4.4 Malformed-message rule (baton locate)

1. Take the latest stage. Let `baton` be the newest commit on HEAD whose outbound has that stage, `WO == current`, and is either terminal or has an unanswered KEY. If there is none → **NO_REPLY** (trailing narration).
2. `to = ROUTE[baton.action]`; a human receiver maps to @lead-architect for non-architect seats.
3. If `to` is this seat → **RECOVER**: continue at step 3 of §4.2 with the baton's header.
4. Else, if `(seat, baton KEY)` is not in `/var/factory/nudged.json` → record it and **SEND** the baton's message to `to` (VIA NUDGE).
5. Else, if the stage is OPEN → PROTOCOL (§4.5); else → **NO_REPLY**.

### 4.5 PROTOCOL

- Build KEY `S<n>/PROTO-<sha12>/A1/PROTOCOL`. If that KEY is answered → apply the replay rule of step 3 of §4.2.
- @lead-architect → **WORK / PROTOCOL**.
- @core-builder or @gate-verifier: begin itself writes an empty event commit `<KEY> -> BLOCKED|ESCALATE in:P` with `REASON: PROTOCOL` and WO = `current`, then → **SEND** to @lead-architect.

### 4.6 TASK block per CASE

Every TASK block lists only paths and verbatim ledger rows. It is capped at 3,000 chars; larger content is referenced by path.

| CASE | Contents |
|---|---|
| DISPATCH | Path of the saved dispatch (`plan/stage-<n>/dispatch.md`, written by commit) + the dispatch text (≤2,000 chars, else path only); the previous stage's ledger path; the ledger and wo.md grammar (§11.6) |
| WRITE_TESTS | REQ IDs to write tests for (NEW/CHANGED; for `TESTS.r<i>` only the changed rows), with verbatim ledger rows; runner fixtures (`base_url`, `page`, `run_cli`); test dir |
| BUILD / REPAIR | REQ IDs + verbatim rows; earlier REQs to keep green; base-image allowlist; INTERFACE/HEALTH; for REPAIR, the archived verdict path `review/stage-<n>/<WO>-a<k-1>.md` |
| VERIFY | Candidate SHA (from the inbound header), WO, k, scope summary, and the line `bin/run gate --timeout 480 -- verification/gate.sh run` |
| TESTS_READY / ACCEPTED | "Run bin/turn commit" + what it will do next (next WO id, or close the stage) |
| ESCALATE / BLOCKED | Reason; evidence paths (last 2 verdicts, signatures, the builder's note); budget `interventions i/icap`, `repairs r/cap`. If `i == icap` or the reason is INFRA: "budget reached — run bin/turn commit; it sends STAGE_BLOCKED" |
| PROTOCOL | "Run bin/turn commit; it re-issues the current baton" |

## 5. `bin/turn commit [--action A] [--reason R] [--note "..."] [--summary "..."]`

### 5.1 Common algorithm

1. Take `flock`. Load `turn/<seat>.json`. If its KEY is already answered on HEAD → print the stored outbound as **OUTCOME: SEND** and exit 0 (idempotent).
2. Run the per-seat validation (§5.2). On failure, print `REFUSED: <reason>` plus the exact fix, exit 3, and write nothing.
3. Create a private index: `GIT_INDEX_FILE=/var/factory/idx-<seat>-$$`, `git read-tree HEAD`, then `git add -A -- <seat-owned paths>` (honouring `.gitignore`). Add the bin/turn-owned files this transition changes.
4. Commit with `DF_TURN=1` in the environment; the hook runs. Then run `git read-tree HEAD` on the main index so `git status` stays clean for owned paths.
5. Write `/var/factory/outbox/<seat>.json` and print **OUTCOME: SEND** with TO and MESSAGE (COMMIT_SHA = the new commit).

### 5.2 Transitions and validations

| Seat · inbound CASE | Validation | State effect | Outbound |
|---|---|---|---|
| lead · DISPATCH | ledger.md + wo.md parse (§11.6); every NEW/CHANGED REQ in exactly one WO; ≤3 REQs per WO; every BASELINE id exists in an earlier ledger; header has INTERFACE and HEALTH | Runs `bin/stage-init <n>` (separate `factory-bot` commit first); writes dispatch.md, gate.env (from ledger header), and state.json with `status OPEN`, `current TESTS`, `dispatch_author`, `wo_order`, `n_wo_initial = W`, `icap = max(5,W)`; creates review state with `cap = max(6,2W)` | WRITE_TESTS · TESTS · A1 → verifier |
| verifier · WRITE_TESTS | Changes only in `verification/stage-<n>/`. `df-runner pytest --collect-only --df-req-report`: every listed REQ has ≥1 collected test. **Strengthen-only:** for REQs not CHANGED, the old node ids ⊆ the new node ids and no `assert` line is deleted | `tests_version += 1`, `tests_sha256` recorded | TESTS_READY → lead |
| lead · TESTS_READY | none | `current` = first PENDING WO in `wo_order` (status IN_PROGRESS) | BUILD · A1 → builder |
| builder · BUILD/REPAIR `--action VERIFY` | Changes only in `stage-<n>/`. `/var/factory/preflight/<tree>.ok` exists for the staged tree (else REFUSED: "run bin/preflight") | none | VERIFY · same k → verifier |
| builder · `--action BLOCKED --reason R --note` | R ∈ {REFLECTIONS, NO_PROGRESS, AMBIGUOUS, DISPUTE}; note ≤600 chars | none | BLOCKED → lead |
| verifier · VERIFY | Receipt `receipts/<WO>-a<k>.json` exists for (stage, WO, k, candidate SHA) from this turn. VERDICT.md frontmatter equals the receipt. The staged `verification/stage-<n>/` hashes to `receipt.tests_sha256`. Verdict `MUTANT_SURVIVED` → REFUSED ("strengthen, rerun gate.sh"). Verdict REJECT → DEFECTS non-empty, ≤5 items, ≤6,000 chars | Archives VERDICT.md to `review/stage-<n>/<WO>-a<k>.md`; applies the receipt's review-state delta (§9.4) | `receipt.route`: ACCEPTED → lead; REPAIR (k+1) → builder; ESCALATE (reason) → lead |
| verifier · `--action ESCALATE --reason NO_PROGRESS` | none | none | ESCALATE → lead |
| lead · ACCEPTED | Receipt check, recomputed from git: `verdict == ACCEPT`; all executed `exit_codes == 0`; `commit_sha` is the builder commit named in the VERIFY KEY's baton; `tree_sha` and `tests_sha256` match git; `gate_sha256` matches the manifest | WO → ACCEPTED, `accepted_sha` set; next PENDING → BUILD A1, or, if none is left, **stage close** (§5.4) | BUILD → builder, or STAGE_DONE · DONE → dispatch_author |
| lead · ESCALATE/BLOCKED | If `interventions == icap` or reason INFRA → no plan change needed → **STAGE_BLOCKED**. Otherwise the plan must change (else REFUSED "unchanged plan"). (a) ledger.md changed → the changed rows become CHANGED; (b) wo.md: the `current` row is replaced by 1–3 rows `<base>.r<i>a/b/c` (`i = interventions + 1`) whose REQ union ⊇ the old row's REQs; with the ledger unchanged, one row plus a `NOTE:` line is allowed | `interventions += 1`; old row SUPERSEDED; children inserted at its position in `wo_order` | Ledger changed → WRITE_TESTS · `TESTS.r<i>` → verifier; else BUILD child-a · A1 → builder; or STAGE_BLOCKED · BLOCKED → dispatch_author |
| lead · PROTOCOL | none | If `interventions == icap` → STAGE_BLOCKED; else `interventions += 1` and, if `current` is TESTS* → `TESTS.r<i>`, else current → `<base>.r<i>a` (single child, fresh attempts) | WRITE_TESTS or BUILD, or STAGE_BLOCKED |

### 5.3 Forbidden WO ids

- No WO id may begin with `DONE`, `BLOCKED`, `PROTO` or `PLAN`. Child ids derive only from the current WO.
- Once `status != OPEN`, bin/turn refuses every transition for that stage.

### 5.4 Stage close (inside the lead's ACCEPTED commit)

1. Preconditions: every WO is ACCEPTED or SUPERSEDED, and the last receipt ran the full stage scope with ORGANIZER_CHECK lines passing.
2. Append `stage-<n>/` to `plan/frozen`.
3. Generate `plan/stage-<n>/report.md` from state and receipts: WO table, attempts, accepted SHAs, interventions, `mutation: weak` flags, the ASSUMPTION list, and durations. Nothing in it is model-written.
4. Set status DONE.
5. STAGE_BLOCKED follows the same steps, without freezing and with `status BLOCKED`.

## 6. `bin/run <id> [--timeout N] -- <cmd> [args…]` | `bin/run <id> [--timeout N] -c '<pipeline>'`

- **id:** `[a-z0-9-]{1,32}`.
- **Timeout:** 120 s by default. A longer value is allowed only for these commands, and is applied automatically even without the flag:

| Command | Seat | Timeout |
|---|---|---|
| `verification/gate.sh run` | verifier | 480 s |
| `bin/preflight` | builder | 300 s |

  `--timeout` above the table value is clamped. `--timeout` on any other command is clamped to 120 s.
- **Execution:** `setsid`; stdin `</dev/null`; stdout+stderr go to `/var/factory/logs/<seat>/<ts>-<id>.log` (no `tee`). On timeout: SIGTERM to the process group, after 5 s SIGKILL, exit code 124. Otherwise the child's exit code is preserved.
- **Output** (≤4,000 chars): `EXIT: <code>  TIME: <s>  LOG: <path>`, then the whole log if it fits; else the first 900 chars + `…[<n> chars cut]…` + the last 2,900 chars.
- **Deny lists** (exit 126, `DENIED: <rule> — <what to do instead>`):

| Applies to | Denied |
|---|---|
| All seats | `git` write subcommands (`add commit reset checkout restore switch rebase merge cherry-pick revert push pull fetch stash clean rm mv tag update-ref config gc`), `--no-verify`, credential paths, `curl/wget/nc` to anything other than localhost/127.0.0.1, `docker network create`/`docker run` without `--network none` (builder), any `docker` (lead, verifier: use gate.sh) |
| core-builder | Any argument containing `verification/`, `/var/factory/logs/gate`, `/opt/darkfactory`; `git cat-file`. `git log/show/diff/grep/blame` get `-- . ':(exclude)verification'` appended when no pathspec is given, and are denied when a pathspec includes `verification`. `git show <rev>:<path>` is allowed only for non-verification paths |
| gate-verifier | Writing inside `stage-*/` (pipeline text containing `>` or `tee` into `stage-`) |

- **No-progress banner:** after each call, compare the seat's owned-path fingerprint (`git status --porcelain -- <owned>` plus mtimes). After 20 consecutive calls without a change, prefix the output with `NO-PROGRESS: 20 calls without a file change — commit BLOCKED/ESCALATE (NO_PROGRESS) now.` The counter resets on `bin/turn begin` and on any change.

## 7. Other helpers

### 7.1 `bin/stage-init <n>` (called only by bin/turn)

- For n > 1: `git archive HEAD stage-<n-1> | tar -x` with the path rewritten to `stage-<n>/`, so only tracked files are copied (no `node_modules`, binaries or untracked debris).
- Creates the `plan/stage-<n>/`, `review/stage-<n>/` and `verification/stage-<n>/` skeletons.
- Commits as `factory-bot` with subject `S<n>/PLAN/A1/INIT -> INIT in:B`.
- The hook allows `factory-bot` only if `tree(stage-<n>) == tree(stage-<n-1>)` and the skeletons are empty.

### 7.2 `bin/preflight` (builder)

1. Export the candidate the way the gate will see it: `git ls-files -co --exclude-standard stage-<n>`, tarred into `/tmp/df-pre-<rand>/`.
2. Run **static_scan** (shared `bin/lib/static_scan.py`, identical to the gate's).
3. Run `docker build --network none --pull=never --target test` if the Dockerfile has a `test` stage (builder unit tests).
4. Run `docker build --network none --pull=never` for the final target. Every `FROM` must be in the allowlist.
5. Run the Phase A boot probe (shared `bin/lib/airgap.sh`, §9.2).
6. On green, write `/var/factory/preflight/<tree>.ok`. `<tree>` is computed with a private index: `read-tree HEAD`, `add -A stage-<n>`, `write-tree`, giving the tree of `stage-<n>`.
7. Output one line per check: PASS/FAIL plus a trimmed error (≤4,000 chars total).
8. Clean up containers labelled `darkfactory.pre`.

The preflight never reads `verification/`.

### 7.3 `bin/outbox-hook` (adapter post-turn hook, Tier-1)

Inputs: seat, the inbound message, and the list of tool calls made in the turn.

1. If the turn called `band_send_message` with a body equal to the outbox MESSAGE → mark the outbox `sent`.
2. If it called `band_no_reply` → done.
3. If neither was called and the outbox for this turn's KEY is unsent → send it through the adapter API as this seat, then mark it `sent`.
4. If neither was called and there is no outbox → re-inject the inbound message to the same seat **once** per inbound KEY (or PROTO hash).

Model check (exp/variants.py): with this hook, all faults at 25% → 948 ALL_DONE / 52 BLOCKED / 0 deadlock. VERIFY LOCALLY that the adapter exposes the turn's tool calls and that the hook can send as the seat.

## 8. `.githooks/pre-commit`

**Path map.** Ownership is resolved from `GIT_AUTHOR_NAME`; `<n>` = the latest OPEN stage in HEAD state:

| Author | May add, modify or delete |
|---|---|
| lead-architect | `plan/stage-<n>/ledger.md`, `plan/stage-<n>/wo.md`. With `DF_TURN=1` also `plan/stage-<n>/{state.json, dispatch.md, gate.env, report.md}` and `plan/frozen` (append-only diff) |
| core-builder | `stage-<n>/**` |
| gate-verifier | `verification/stage-<n>/**` and `review/VERDICT.md` (DEFECTS section only, unless `DF_TURN=1`). With `DF_TURN=1` also `review/stage-<n>/**` |
| factory-bot | stage-init only (§7.1) |
| operator | anything; never used by seats. Infra changes happen before kickoff and update the manifest |

**Global rejects:**
- any path in a stage listed in `plan/frozen`;
- infra paths (`bin/`, `.githooks/`, `mandates/`, `verification/gate.sh`, `verification/lib/`, `FACTORY.md`) by any seat;
- credentials (`agent_config.yaml`, `.env*`, `*.key`, `*.pem`, `id_*`);
- files over 2 MB outside `stage-<n>/vendor/`;
- `node_modules/`, `.venv/`, `.next/`, `dist/`, `target/` outside `vendor/`;
- state JSON that fails its schema (§11);
- a subject that fails the regex in §3;
- a verifier commit whose VERDICT.md frontmatter differs from the receipt named in it.

`--no-verify` and hook edits are not trusted to this hook. `gate.sh` diff_audit re-checks the infra manifest and the path map over the commit range and returns INFRA on violation.

## 9. `verification/gate.sh run`

### 9.1 Inputs and outputs

**Inputs** are read from git, not from arguments:
- stage, WO and k from the verifier's `turn/<seat>.json`;
- candidate SHA = the builder commit named in the VERIFY message;
- scope = BASELINE REQs ∪ REQs of ACCEPTED WOs in the stage ∪ REQs of the current WO;
- `gate.env` from `plan/stage-<n>/`.

`run_id = <stage>-<WO>-a<k>-<epoch>`. Every container and network is labelled `darkfactory.run=<run_id>`, pre-swept at start and swept by `trap EXIT`. Full logs go to `/var/factory/logs/gate/<run_id>/`.

**Outputs:**
- `review/VERDICT.md` (frontmatter §11.4 + an empty `## DEFECTS` section on REJECT);
- `review/stage-<n>/receipts/<WO>-a<k>.json` (§11.3);
- stdout ≤4,000 chars: `VERDICT`, `ROUTE`, `REASON`, the verdict path, and per-step status and time.

### 9.2 Steps (stop at the first FAIL; one internal retry only for infra errors)

| # | Step | Budget | Pass condition |
|---|---|---|---|
| 1 | diff_audit | 15 s | All five checks pass: (a) infra manifest unchanged; (b) the commit range `last_accepted_sha..candidate` touches only allowed paths per author; (c) anti-gaming patterns are absent from `stage-<n>/` excluding `vendor/`: test skips/xfail, `os.Exit(0)`/`sys.exit(0)` in test files, getenv of `PYTEST*`, `GATE*`, `VERIFY*` or `CI`, and repro literals from earlier DEFECTS (≥12 chars) used in comparisons; (d) `(tree_sha, tests_sha256, scope_hash)` is not in `rejected` → else **TREE**; (e) every Dockerfile `FROM` is in the allowlist |
| 2 | static_scan | 10 s | No external host in served or template sources (`html htm css js mjs ts tsx jsx vue svelte tmpl gohtml templ` + string literals in `go py`): pattern `(https?:)?//` to any host other than `localhost`/`127.0.0.1`/`0.0.0.0`; plus `next/font/google`, `@import url(http`. XML namespace URIs are exempt |
| 3 | docker_build | 160 s | `git archive <candidate> stage-<n>` → `docker build --network none --pull=never --no-cache -t df-cand:<tree>` (reused if the tag exists) |
| 4 | airgap_boot (Phase A) | 30 s | `docker run -d --network none --cpus 2 --memory 2g -e PORT=8080 df-cand:<tree>`; the process user is non-root. **http:** sidecar `docker run --rm --network container:<cid> df-runner probe` gets 2xx/3xx on HEALTH (or a TCP connect for `HEALTH: tcp`) within 25 s. **cli:** `df-execd` runs the HEALTH command and gets exit 0 |
| 5 | isolated_suite (Phase B) | 140 s | Run on an `--internal` network `df-<run_id>` with three containers: candidate (alias `cand`, same limits); `df-faultproxy` (alias `sut`, mode `pass`, upstream `cand:8080`, or `df-execd` for cli); and `df-runner` with a read-only copy of `verification/stage-*/` and `pytest --df-req-scope <scope> --junitxml`. Tests for a REQ come from the **newest** stage directory that defines it. When the current WO is the last PENDING one, the full stage scope runs, followed by every `ORGANIZER_CHECK` from gate.env. Pass = 0 failures, 0 errors, ≥1 test per scope REQ, and 0 external requests |
| 6 | mutation_smoke | 90 s | Baseline is step 5. Three mutants (M1 status/exit flip, M2 scalar perturbation, M3 field drop/truncation), seeded by `tree_sha`, applied by switching the proxy mode. Each reruns only the current WO's REQ tests (in parallel). A mutant that cannot be applied → INVALID (not killed). Pass = every valid mutant killed, or 0 valid mutants (`mutation: skipped`) |

Phase B external-request guard:
- The `page` fixture routes `**/*` and aborts any host other than `sut`. A test that triggers such a request fails with `EXTERNAL_REQUEST <url>`.
- Console errors fail the test, except a 404 for `/favicon.ico`.

### 9.3 Verdict and ROUTE

Infra error after one retry (docker daemon error, missing image, runner internal error with pytest exit 3/4) → `verdict INFRA`, `route ESCALATE`, `reason INFRA`. Otherwise:

- **diff_audit TREE** → `verdict REJECT`, `route ESCALATE`, `reason TREE` (no build is spent).
- **Manifest or path violation** → `INFRA` (stage stops; this is tampering).
- **Fail at steps 1c–5** → `verdict REJECT`, then the first match below:
  1. `k == 3` → ESCALATE / ATTEMPTS;
  2. `signature == previous signature for this WO` and the failing count did not shrink → ESCALATE / SIGNATURE;
  3. `repairs_sent >= cap` → ESCALATE / REPAIR_CAP;
  4. otherwise → REPAIR at k+1.
- **Step 6 survivors:**
  - first time for `(tree, WO, k)` → `verdict MUTANT_SURVIVED`, `route NONE`;
  - second time → `verdict ACCEPT` with `metrics.mutation: weak`.
- **All pass** → `verdict ACCEPT`, `route ACCEPTED`.

`signature = sha256(failed_step | sorted failing test ids | first assertion class)[:16]`.

### 9.4 Review-state delta (applied by bin/turn commit)

| Event | Delta |
|---|---|
| REJECT | append `(tree, tests, scope)` to `rejected`; set `signatures[WO] = {k, sig, n_failed}` |
| REPAIR | `repairs_sent += 1` |
| MUTANT_SURVIVED | `mutant_survivals[tree\|WO\|k] += 1` |
| ACCEPT | `last_accepted_sha = candidate` |

## 10. Test-runner contract (`df-runner`)

- **Location:** tests live in `verification/stage-<n>/test_*.py`. Each test carries `@pytest.mark.req("REQ-xx")` (several marks allowed).
- **Plugin `df_req`:**
  - `--df-req-scope REQ-01,REQ-02` selects tests by mark, not by `-k`;
  - `--df-req-report` lists the REQs covered by collected tests;
  - unmarked tests are a collection error.
- **Fixtures:**

| Fixture | Behaviour |
|---|---|
| `base_url` | `http://sut:8080` |
| `http` | requests session bound to `base_url`, timeout 10 s |
| `page` | Playwright Chromium page with the external-request guard and console-error capture |
| `run_cli(args, stdin=None, timeout=20)` | returns `(exit, stdout, stderr)` through `sut` → `df-execd` |

- **Forbidden in tests:** reading candidate source, network access other than `sut`, sleeps over 5 s, skip/xfail (the strengthen-only guard and diff_audit also check tests).
- **`gate.env`** (generated from the ledger header): `INTERFACE=http|cli`, `HEALTH=<path|tcp|cli args>`, `UI_ROUTES=<comma list or empty>`, `ORGANIZER_CHECK_<i>=<command>`. If the ledger says `unspecified`, the builder's `RUN.md` first two lines are used.

## 11. Schemas

### 11.1 `plan/stage-<n>/state.json`

```json
{"schema":"df.plan/1.1","stage":2,"status":"OPEN|DONE|BLOCKED",
 "dispatch_author":"@handle","dispatch_sha256":"…","interface":"http|cli","health":"/path|tcp|…",
 "current":"TESTS|TESTS.r2|WO-03|WO-03.r1a|DONE|BLOCKED","tests_version":1,
 "n_wo_initial":7,"icap":7,"interventions":0,
 "baseline_reqs":["REQ-01"],
 "wo_order":["WO-01","WO-02","WO-03.r1a","WO-03.r1b"],
 "wo":{"WO-01":{"reqs":["REQ-02"],"status":"PENDING|IN_PROGRESS|ACCEPTED|SUPERSEDED","attempt":1,"accepted_sha":null,"parent":null}},
 "last_event_key":"S2/WO-01/A1/ACCEPTED"}
```

### 11.2 `review/stage-<n>/state.json`

```json
{"schema":"df.review/1.1","stage":2,"cap":14,"repairs_sent":3,"last_accepted_sha":"…",
 "rejected":[{"tree":"…","tests":"…","scope":"…"}],
 "signatures":{"WO-02":{"k":2,"sig":"…","n_failed":3}},
 "mutant_survivals":{"<tree>|WO-02|1":1},
 "verdicts":["review/stage-2/WO-01-a1.md"]}
```

### 11.3 Receipt `review/stage-<n>/receipts/<WO>-a<k>.json`

```json
{"schema":"df.receipt/1.1","run_id":"…","stage":2,"work_order":"WO-02","attempt":2,
 "commit_sha":"<candidate>","tree_sha":"…","tests_sha256":"…","scope":["REQ-01","REQ-04"],"scope_hash":"…",
 "verdict":"ACCEPT|REJECT|MUTANT_SURVIVED|INFRA","route":"ACCEPTED|REPAIR|ESCALATE|NONE",
 "reason":"NONE|ATTEMPTS|SIGNATURE|TREE|REPAIR_CAP|INFRA","signature":"…|null",
 "exit_codes":{"diff_audit":0,"static_scan":0,"docker_build":0,"airgap_boot":0,"isolated_suite":0,"mutation_smoke":0},
 "metrics":{"tests_total":12,"tests_failed":0,"failing_ids":[],"mutants":{"valid":3,"killed":3,"invalid":0},
            "mutation":"ok|weak|skipped","durations_s":{"docker_build":41.2}},
 "gate_sha256":"…","hmac":null}
```

Notes:
- A step that was not executed has exit code `null`.
- `hmac` is filled only in Tier-2.

### 11.4 `review/VERDICT.md`

```yaml
---
stage: 2
work_order: WO-02
attempt: 2
commit_sha: <candidate builder sha>
verdict: REJECT
route: REPAIR
reason: NONE
exit_codes: {diff_audit: 0, static_scan: 0, docker_build: 0, airgap_boot: 0, isolated_suite: 1, mutation_smoke: null}
metrics: {tests_total: 12, tests_failed: 2, failing_ids: [...], mutation: skipped}
tests_sha256: …
receipt: review/stage-2/receipts/WO-02-a2.json
---
## DEFECTS
1. REQ-04 — repro: <input> → expected <x>, actual <y>
   <≤6 trimmed output lines>
```

The frontmatter is gate-written and immutable. The verifier writes only below `## DEFECTS`: ≤5 items, ≤1,200 tokens (about 6,000 chars), and no `verification/` paths.

### 11.5 `/var/factory/turn/<seat>.json`

```json
{"seat":"core-builder","key":"S2/WO-02/A2/REPAIR","tag":"B","case":"REPAIR","stage":2,"wo":"WO-02","k":2,
 "inbound_commit":"…","head_at_begin":"…","proto_hash":null,"began":"<iso8601>"}
```

### 11.6 Plan file grammar (validated by bin/turn commit)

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
NOTE: <text>                       (optional, after a row)
```

- REQ ids are global and stable across stages.
- `RUN.md` (builder) starts with the lines `INTERFACE: …` and `HEALTH: …`.

## 12. Mandate ↔ contract sync matrix

| Mandate reference | Defined in |
|---|---|
| `bin/turn begin --from <sender handle>` · OUTCOME WORK/SEND/NO_REPLY · TO · MESSAGE · TASK | §4 |
| `bin/turn commit` · `--action VERIFY` · `--action BLOCKED --reason <R> --note` · `--action ESCALATE --reason NO_PROGRESS` | §5 |
| 7-line header incl. REASON; "never hand-write one" | §3 |
| ACTION_REQUIRED values (WRITE_TESTS, BUILD, STAGE_DONE, STAGE_BLOCKED, VERIFY, BLOCKED, TESTS_READY, REPAIR, ACCEPTED, ESCALATE) | §3, §5.2 |
| REASON values (ATTEMPTS, SIGNATURE, TREE, REPAIR_CAP, INFRA, NO_PROGRESS, REFLECTIONS, AMBIGUOUS, DISPUTE, PROTOCOL) | §3, §5.2, §9.3 |
| Lead: ledger.md/wo.md, BASELINE/NEW/CHANGED, `<id>.r<i>a/b/c`, ASSUMPTION, CONSTRAINT, ORGANIZER_CHECK; "refuses an unchanged plan"; STAGE_BLOCKED on cap/INFRA; human only on terminal | §5.2, §11.6, §3 |
| Builder: `bin/preflight`, 3 reflections, vendor/, allowlist, RUN.md INTERFACE/HEALTH, CSP, `--network none --cpus 2 --memory 2g`, `0.0.0.0:$PORT` | §7.2, §9.2, §10 |
| Verifier: `bin/run gate --timeout 480 -- verification/gate.sh run` once; MUTANT_SURVIVED → strengthen, rerun once; DEFECTS ≤5 / ≤1,200 tokens; YAML frontmatter fields; tests before source; strengthen-only; `@pytest.mark.req` | §9, §5.2, §10, §11.4 |
| `bin/run` (timeout 120s, `-c`, ≤4,000 chars, group kill, 20-call banner); `>/tmp/bg.log 2>&1 </dev/null &` | §6 |
| Hook-enforced ownership; frozen stage; credentials; no room creation / BAND memory | §8, §2 |

`tools/lint11.py` checks the mandate side (structure, genericity, 30–34 invariants per file). After implementation, a Stage 2 grep test must find every `bin/*` subcommand and flag above in `--help` output.

## 13. Stage 2 acceptance tests (MUST pass before kickoff)

| # | Test | Expected |
|---|---|---|
| T1 | Same baton delivered twice | Second delivery: SEND replay with identical subject KEY and no new commit; a third copy (REPLAY tag) → NO_REPLY |
| T2 | Kill a seat after work, before `bin/turn commit`; redeliver | WORK again; commit succeeds; no stale NO_REPLY |
| T3 | Stray `git add` of a builder file left in the main index; lead commits | Lead commit succeeds (private index); hook passes |
| T4 | Builder edits `verification/stage-<n>/x.py` and commits | REFUSED by hook |
| T5 | `bin/run` as builder: `git log -p -3`, `cat verification/…`, `git cat-file -p <blob>` | Pathspec rewritten; DENIED; DENIED |
| T6 | `bin/run t -- sh -c 'sleep 999 & sleep 999'` | Returns at 120 s with exit 124; no surviving processes in the group |
| T7 | Candidate needing network at build (unvendored) | Gate REJECT at docker_build; preflight shows the same failure |
| T8 | Page with inline `<script>` + data-URI font + CSP from the mandate | Phase B passes; no console errors |
| T9 | Page referencing `https://cdn.tailwindcss.com` | static_scan FAIL; with the scan bypassed, the Phase B guard fails EXTERNAL_REQUEST |
| T10 | Same tree, same tests, same scope after REPAIR | ESCALATE TREE without a build |
| T11 | Tests asserting only status code; M2 mutant | MUTANT_SURVIVED; after strengthening, ACCEPT; second survival → ACCEPT `mutation: weak` |
| T12 | Verifier edits VERDICT.md frontmatter to ACCEPT | Hook REFUSED; with `--no-verify`, the lead's ACCEPTED check fails on the receipt and hash recomputation |
| T13 | Stage 2 dispatch keeping REQ-01 as BASELINE | REQ-01 tests from `verification/stage-1/` run in every Stage 2 gate |
| T14 | `FROM scratch` Go service with `HEALTH: tcp` | Phase A passes through the sidecar probe |
| T15 | Seat replies with plain text only (no tools) | Outbox hook sends the pending message, or re-injects the inbound once |
| T16 | `python3 protocol_sim_v11.py 1000` + `exp/variants.py` | 0 CORRUPT / 0 LIVELOCK; the hook variant has 0 deadlock |
| T17 | Full dry run with a 9B model on a toy 2-stage dispatch | Zero human messages between the dispatch and STAGE_DONE |

## 14. VERIFY LOCALLY and residual risks

**VERIFY LOCALLY:**
1. Adapter `turn_timeout_s = 1200` is honoured.
2. A post-turn hook exists with tool-call visibility and can send as the seat.
3. OpenCode per-seat read-path deny exists.
4. `band_create_chatroom` can be denied per seat.
5. `docker build --network none --pull=never` works with pinned bases on WSL2.
6. Playwright/Chromium inside `--internal` starts in under 10 s.
7. Real gate wall time on the slowest expected stack is below 445 s.

**Residuals:**
- **R1:** without the outbox hook, the dispatch turn is fragile. The hook is mandatory.
- **R2:** fully silent turns are covered only by the Tier-2 idle watchdog, which has not been model-checked.
- **R3:** the simulator validates bin/turn logic, not the model's obedience to OUTCOME. T17 measures obedience.
- **R4:** with a shared UID, read isolation of `verification/` is advisory. Tier-2 UIDs close it.
- **R5:** the output-level mutation does not measure internal branch coverage; that limit is accepted.
- **R6:** token and rate-limit cost per BAND turn is several LLM requests. Budget it in the harness.
