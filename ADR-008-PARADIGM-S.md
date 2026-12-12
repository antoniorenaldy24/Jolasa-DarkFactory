# ADR-008: JOLASA Dark Factory V1.3.4 — Paradigm S (spec-anchored, harness-verified), layers L0 and L1

**Status:** ACCEPTED (11 Desember 2026). Layers L0 and L1 are implemented on branch `v1.3.4`, one operator commit per task with its tests; L2–L4 stay in the backlog (§5).  
**Amends:** ADR-007 (`ADR-TOPOLOGY-D.md`). Its rule "never edit the 23 frozen files" is replaced by one FREEZE reopen (§6).  
**Replaces:** the "Paradigm B+" V1.3.4 proposal (`01-antigravity-brief-v134.md` §5), after the hostile audit (`02-claude-audit.md`) and the verified intel packet (`03-antigravity-verified-intel.md`).  
**Event:** Starfield Labs × BAND Dark Factory Hackathon, kickoff Senin 14 Desember 2026. Model stays `qwen/qwen3.8-27b` on every seat.

---

## 1. Context

The V1.3.3 rehearsal (room `5152c06e…`, 4,723 messages) closed stages 1–3 and deadlocked in stage 4: the lead minted new ids `REQ-34/35 | CHANGED` instead of reusing `REQ-05`/`REQ-07`, so frozen stage-3 tests kept failing against the stage-4 rule. Active time was 331.81 min and spend $3.7209 (`opencode.db`; OpenRouter billed $3.7242, 0.09 % apart).

The audit then found problems that cost more than a stage, because the organizers' `harness check` disqualifies on them:

| Finding | Evidence | Effect |
|---|---|---|
| No `Harness:` / `Model:` line in any of the 4 mandates | official `check.py` on V1.3.3: 8 gate-1 findings on every track | gate 1 fails everywhere |
| `plan/stage-<n>/ledger.md` in 3 mandates | the official `terms_in` reads `<n>/ledger` as endpoint `/ledger`, which is in the TLV `dispatch` vocabulary: 4 gate-4 findings (`core-builder.md:27`, `craft-reviewer.md:8`, `craft-reviewer.md:25`, `lead-architect.md:4`) | disqualification on that track |
| `plan/stage-N/gate.env` written from ledger lines | the official credential scan treats `.env` as config, so an `ORGANIZER_CHECK` such as `TOKEN=$(curl …)` becomes an `env-assignment` finding; OpenCode's `*.env` deny also caused 6 false denials | disqualification risk, wasted turns |
| No content check on commits | nothing stopped a seat from committing a credential-shaped literal (tests, Dockerfile, vendor) | disqualification risk |
| `/opt/darkfactory/seats.env` not denied by `bin/run` for 3 seats | `DENY_SEAT` covered `/opt/darkfactory` for the builder only | credential exposure |
| BAND Web UI accepts at most 5,000 characters of pasted text; the `room.json` export drops attachments | operator test, 03 §4 | real stage-1 specs (12,848 B TLV dispatch, 24,482 B WD pocketful, 32,734 B SF dossier) cannot be dispatched in a message |
| OpenCode 1.19.6 with `small_model` unset sent background calls to `google/gemini-3.8-flash` ($0.000453 in the probe) | wire capture, 03 §2.3 | Small-Model eligibility risk |
| The custom `:exacto` model entry resolves to `attachment: false`, `input.image: false`, `variants: []`, `interleaved: reasoning_content`; the built-in entry has image input and variants | `opencode models openrouter --verbose`, 03 §1 item 3 | no screenshots for the craft seat; truncated reasoning fed back as input |
| `ui-preview.png` was `full_page` and reached 1,996,764 B in stage 3 | 2 MiB pre-commit cap in `paths.py` | stage-4 commit crash |

Provider facts used below (03 §2): Near AI costs $0.04 input / $0.018 cache read / $1.35 output per million tokens and accepts images; Chutes costs $0.034 / $0.016 / $1.25 and returns HTTP 400 on images; Near AI treats reasoning effort as on or off; the `/no_think` prompt suffix does not work.

## 2. Decision

Adopt **Paradigm S** in place of B+:
- **The spec is the source of truth.** The ledger is a derived, auditable artefact: verbatim quotes, ids that survive across stages, nothing the spec does not state.
- **The organizers' harness is the final oracle.** Our per-WO gate stays fast, and its job is to predict the harness.
- **Evidence is written to be read.** The room log and the git history are part of the product.

The work is split into five layers. Each layer assumes the one before it holds.

| Layer | What it secures | Backlog items (02 §5) | On this branch |
|---|---|---|---|
| L0 eligibility firewall | gates 1–4 of `harness check`; without it the score is zero | M5′, A1, A2, M4′ (fast part), N3 | yes (T1–T7) |
| L1 spec → ledger at scale | the factory survives 30 KB specs and stage-to-stage changes | A3b, A4, M1′, M2′ (JPEG part), D1′ (fixture part) | yes (T8–T14) |
| L2 judge-grade verification | sidecars, restarts, honest mutants, official harness at stage close | A5, A6, A7, A8, D2′ | no |
| L3 evidence for judges | handoffs carry requirements, room per stage, telemetry in FACTORY.md | A9, A10, N1′ | no |
| L4 model efficiency | effort per case, `finish=length` breaker | M3′, Spike-0B | no |

## 3. L0 — eligibility firewall

| Task | Change |
|---|---|
| T1 | `tools/gen_manifest.py` rebuilds the host manifest from git (`--rev`, `--check-clean`); the V1.3.3 manifest is reproduced byte for byte. |
| T2 | Mandates: lines 1–3 `Harness: OpenCode` / `Model: qwen/qwen3.8-27b` / `Effort: default`, a versioned title on line 4, `stage-N/` notation, background jobs only as `<cmd> >"$TMPDIR/bg.log" 2>&1 &` (bin/run sets `TMPDIR`), the NEW/CHANGED/REMOVED/BASELINE ledger, the verifier's black-box wording, the builder's build-network wording. `craft-reviewer.md` is rewritten to the shared contract. `tools/lint12.py` covers 4 seats plus header and notation checks; `tools/mandate_vocab.py` runs the official tokeniser offline. FREEZE reopen (§6). |
| T3 | `bin/lib/dfturn/secretscan.py` carries the official `SECRETS` patterns verbatim (in `dfturn` because the frozen `ref/lib/dfref` shadows `dfref` when both suites share one pytest process). Seat commits are refused when a staged text file matches, and `bin/turn` shows the hook's reason instead of a traceback; `bin/preflight` reports matches in the stage tree by path and pattern, never by value; the gate's JSON writer escapes `=` as `\u003d` and redacts matches; text that `bin/turn` writes (state, report, `dispatch.md`, events) is redacted; `bin/run` redacts command output, because the room log carries every tool result and is scanned too. |
| T4 | `gate.env` is gone. One resolver reads `INTERFACE`/`HEALTH`/`ORGANIZER_CHECK` from the ledger, then a legacy `gate.env`, then `RUN.md`; gate and preflight both use it. |
| T5 | `bin/run`: every seat is denied `/opt/darkfactory`, `seats.env`, OpenCode's auth store and `/proc/*/environ`; children get an allowlisted environment (`DF_*`, `PATH`, `HOME`, locale, proxy and Docker variables; never a credential-named one); a missing command exits 127, a non-executable one 126, a denied one 126. The adapter marks itself non-dumpable, and its hooks and `git` calls get no credential-named variables. |
| T6 | `host/` holds the OpenCode templates, `config.json`, `seats.env.example` (names only), `factory-ctl` (doctor: FREEZE count, lint12 ×4, mandate headers, config rules of §8, drift against `host/`, `--skip-seats`) and `install.sh` (backup first, never touches `seats.env`, `handles.json`, `base-images.txt`, `df-execd` or `run/`). OpenCode 1.19.6 warns that `serve` runs without `OPENCODE_SERVER_PASSWORD`, so `bin/run` also denies commands aimed at the seat ports 4096–4099. |
| T7 | FACTORY.md states the real port table, what M2 perturbs and that receipts are SHA-256 digests. `tools/submission_check.py` runs the official checks on an assembled repo. |

## 4. L1 — spec to ledger at scale

| Task | Change |
|---|---|
| T8 | A human dispatch may be the single line `SPEC_FILE: <path>`. The host (not the seat) reads the file under `kickoff_roots` and writes it to `plan/stage-N/dispatch.md` with an identical SHA-256 (unless the credential redaction of T3 had to change it, which `state.json` `dispatch_source.redacted` records). A path outside the roots, a missing, empty, binary, non-UTF-8 or over-1-MiB file, or extra text in the message is refused with `NO_REPLY` and a line in `$DF_STATE/logs/spec-file.log`, before any side effect, so no stage number is used up. `tools/spec_file_check.py` runs the same check for the operator before posting. `stage-N/` is the builder's graded folder, so the spec does not go there. |
| T9 | The DISPATCH task inlines a spec only when the whole of it fits (V1.3.3 inlined the first 2,200 characters of any dispatch, which reads as complete to the model). Otherwise it gives a read plan: consecutive `offset`/`limit` ranges of at most 140 lines (the OpenCode read tool is 1-indexed), starting at section headings, with the `#`/`##` titles in each range, covering every line; the lead appends each range's rows to `ledger.md` before reading the next. The "6–12 REQs across 2–4 WOs" hint is replaced by a coverage rule (every normative statement lands in a REQ, CONSTRAINT or ASSUMPTION; no upper bound on counts). WD pocketful stage 1 (600 lines) gets 5 ranges in a 2,247-character TASK. |
| T10 | Ledger rows may be `REMOVED`. `CHANGED`, `REMOVED` and `BASELINE` must reuse the id of a prior-stage REQ still in force and `NEW` must use an id no earlier stage used; a refusal names the ids in force and the next free id (the V1.3.3 stage-4 deadlock started with `REQ-34 \| CHANGED`). Prior REQs the lead omits are appended to the ledger by `bin/turn` as `BASELINE` rows copied from their latest row. A REMOVED REQ leaves the regression scope: the gate deselects its earlier-stage tests (as for CHANGED), the final-scope check ignores it, and the BUILD task names it. A Clarify may turn a carried `BASELINE` row into `REMOVED`; when that is the only change the child WO goes straight back to BUILD. Deleting a row in a Clarify is refused. |
| T11 | Receipts carry `failing_reqs` and `failing_tests_by_req` (JUnit ids matched to the df_req node ids, so each failing test keeps its stage folder). The ESCALATE task prints that map with the usual fix per REQ: an earlier stage's test failing on a BASELINE REQ points to Clarify as CHANGED (or REMOVED). The repair signature follows the WO lineage (`lineage:<WO>`), so a child whose first run fails exactly like its parent escalates at once. `--retest` is refused for REQs whose tests did not fail in the lineage's last suite failure, for REQs whose failing tests all sit in an earlier stage (the V1.3.3 TESTS.r8–r10 loop), and for REMOVED REQs. A retest whose TESTS revision is byte-identical to HEAD is refused (`TESTS_UNCHANGED`); after a Clarify, unchanged tests stay allowed because the clarified wording may already match them. A Clarify that turns a prior REQ CHANGED attaches it to the child WO, so the builder is told to implement it; `baseline_reqs` is never pruned for CHANGED. `tests/test_v134_routing.py` replays the stage-4 deadlock end to end without a model. |
| T12 | The UI audit saves viewport-bounded JPEG previews (`ui-preview.jpg` 1280×800, `ui-preview-mobile.jpg` 375×812; quality 70, then 45 and 25 if needed; a file still over 1 MiB is dropped), checked by JPEG magic and size on the host before writing; nothing else is committed. A real Playwright run on a 3,000-row page yields both files at the right dimensions. A `placeholder` attribute no longer counts as a label. The craft task lists the previews and says to open them with the read tool (the seat's model entry now accepts images, T6); no gate decision depends on reading them. |
| T13 | WRITE_TESTS states the exact runner fixtures and image versions (`run_cli(args, stdin=None, timeout=20) -> (exit, stdout, stderr)`, `http` with a 10 s timeout, `page` 1280×720 failing on console errors; pytest 9.0.2, requests 2.32.3, playwright 1.50.0, no httpx; a test checks the text against `df_req.py`). The V1.3.3 advice to call `wait_for_function` is gone and the call is refused (it needs `unsafe-eval` under the mandated CSP; 02 F7 measured 36 min lost). Verifier tests get a standard-library `ast` undefined-name check (scope-insensitive, so no false positives from scoping; star imports and annotations skipped), at WRITE_TESTS and when tests change during VERIFY, so a test bug is not routed to the builder as a REPAIR. `bin/run` denies the verifier the gate's own code: `verification/lib/`, `verification/gate.sh`, the module names, globs outside `verification/stage-N/` and the bare `verification` directory (recursive `grep`, `find`, `cd`), while `verification/gate.sh run` stays allowlisted. |
| T14 | `kickoff_roots` = `/home/wsl/kickoff` and `/home/wsl/df-audit-bridge/refs` in `host/config.json` (the installer adds the key; installed values win); README and FACTORY.md describe L1; final install and all checks. The SF kickoff package stays outside the roots until the operator decides otherwise. |

The mandates frozen in T2 describe the end state of L1. Between the T2 commit and T10/T11, `bin/turn` lags behind the text (for example it does not accept `REMOVED` yet). No rehearsal runs on those intermediate commits.

## 5. Not done, and why

Rejected:
- **Sanitising `VERDICT.md`.** It hides evidence from the builder without closing a real channel.
- **`BENCHMARK_CMD` as new ledger grammar.** The track metric comes from the official `report.json` in L2 (A6).
- **Broad AST bans** (`resp.text`, home-made `NameError` rules). Only the undefined-name check stays (T13).
- **Fast-Path A that routes every test crash to `WEAK_TESTS`.** It would let broken tests pass as weak ones.
- **Any gate decision that depends on the model reading an image** before image input is proven end to end in this factory. Screenshots stay evidence for the craft seat.
- **Blocking `<rev>:<path>` git syntax wholesale.** It breaks legitimate reads such as `git show HEAD:plan/stage-1/ledger.md`.
- **pyflakes or ruff.** Neither is installed on the host, in the venv or in `df-runner:v1`; the standard `ast` module is enough.
- **`/no_think`.** Probe P6 produced 464 reasoning tokens with it, more than without it.
- **Pruning `baseline_reqs` on Clarify.** It guarantees the "Final receipt missing REQs" block.
- **HMAC receipts.** The key would sit in the same exposure class as `seats.env`. The `hmac` field stays `null` and reserved.

Deferred to L2 with the policy fixed now:
- **Networked builds (A8):** allowed at build time only, behind `DF_ALLOW_BUILD_NET=1`; run time stays `--network none`. The judges build with network and the SF dossier spec installs from PyPI. The builder mandate already says the TASK grants it.
- **One room per stage (A10):** runbook only. Seats join shortly before the single dispatch of their stage.
- **Committing previews only at stage close.**
- **Spec-trace report (A12):** normative clauses of the spec against ledger quotes, report-only first.
- **Effort per case and the `finish=length` breaker (L4):** the breaker will use variant `none`, which returned 0 reasoning tokens and a valid tool call on both providers.

## 6. Deviations from frozen documents

- **FREEZE reopen (once).** The 3 mandate hashes are replaced and `mandates/craft-reviewer.md` becomes entry 24. `STAGE2-INFRASTRUCTURE-CONTRACT.md` and `ref/**` keep their hashes and their text.
- **`STAGE2-INFRASTRUCTURE-CONTRACT.md` still describes `gate.env`.** This ADR supersedes that part: the factory no longer writes the file, and a legacy one is only read as a fallback.
- **The frozen 99 `ref/tests`** still test `ref/lib/` and keep passing; `bin/lib/` diverges from `ref/lib/` as it already did for the fourth seat.

## 7. Security model

- **What is secret:** the BAND agent keys in `/opt/darkfactory/seats.env` (mode 0600) and the OpenRouter credential in OpenCode's auth store under `~/.local/share/opencode/`. No seat reads either, and no tool prints them.
- **Layers between a seat and a secret:**
  1. OpenCode permissions: external directories denied, read denies in each seat config;
  2. `bin/run`: denies for every seat (T5, T6), and children run with an allowlisted environment. The deny names OpenCode's auth path (`opencode/auth.json`, `.local/share/opencode`), not every file called `auth.json`, so a service may still have one. It also covers the seats' OpenCode servers (127.0.0.1:4096–4099, no password), which a seat could otherwise use to read another seat's sessions; a command that hides the address from the text still gets through, so a server password is L2 work;
  3. `factory-ctl` unsets `BAND_API_KEY*` before it starts OpenCode;
  4. the adapter that holds a key is non-dumpable, so a same-user process cannot read its memory or `/proc/<pid>/environ`.
- **What leaves the factory:** every seat commit passes the content gate (T3) with the strictest official variant: `.json` counts as config (SF, WD), and url-credentials has no `[redacted]` exemption and per-stage `room-<n>.json` files count as config (WD). The room export carries all 2,282 tool calls and 2,282 tool results of the V1.3.3 run (652 of them `bin/run` output), so `bin/run` output and `bin/turn` events are redacted as well. OpenCode's own read and write tool calls reach the room unfiltered; the BUILD and WRITE_TESTS tasks carry a credential rule so seats do not write such literals in the first place. Operator and `factory-bot` commits are not scanned at commit time; `bin/preflight` and `tools/submission_check.py` scan the tracked tree.
- **Receipts:** SHA-256 digests. The master receipt in `$DF_STATE/receipts` is compared byte for byte by the pre-commit hook. Gate JSON escapes `=` and redacts matches, so a test id that contains a credential-shaped string cannot leak into the repo.

## 8. OpenCode configuration rules (`host/opencode/`)

1. `small_model` is `openrouter/qwen/qwen3.8-27b` in all four configs.
2. The model entry keeps only `cost` (the Near AI rates above), `limit` and `options.provider`. It sets no `id` (no `:exacto`), `name`, `reasoning`, `temperature`, `tool_call`, `interleaved` or `options.reasoning`, so the built-in registry entry with image input and variants is inherited.
3. `limit.output` (16,384) is always paired with `limit.context` (262,144). OpenCode 1.19.6 refuses to start on `output` alone.
4. Lead, builder and verifier route to Near AI, then Chutes, with fallbacks allowed. The craft seat routes to Near AI only with `allow_fallbacks: false`, because Chutes rejects images with HTTP 400.
5. Seats may not read this ADR or `host/**`.
6. Verification costs nothing: `opencode models openrouter --verbose` per config and an `opencode serve` start on ports 4190–4193. No prompt is sent.

## 9. Verification criteria

- `harness check` from the SF, TLV and WD packages on an assembled repo: 0 gate-1 and 0 gate-4 findings on all five tracks (SF toy and dossier, TLV dispatch and toy, WD tablekeeper). The only expected finding is SF dossier's missing live `dossier-runway.com.json`.
- `tools/lint12.py` PASS ×4, `tools/mandate_vocab.py` 0 findings, FREEZE 24/24.
- Fast suite and Docker suite green at every task commit; each task adds `tests/test_v134_*.py`.
- After install: `factory-ctl doctor --skip-seats` PASS and `/opt/darkfactory/manifest.sha256` equal to `tools/gen_manifest.py` output for the installed revision.

## 10. Rollback

- **Code:** `main` stays at V1.3.3 (`ce8e072`); every V1.3.4 change is on `v1.3.4`, one commit per task, so a single task can be reverted with `git revert`.
- **Host:** `host/install.sh` backs up every file it replaces before writing. Rolling back means copying the backup into `/opt/darkfactory`, then running `factory-ctl doctor`. `tests/data/manifest-ce8e072.sha256` is the V1.3.3 manifest for comparison.
- **Seats:** the operator restarts seats; no task in this ADR starts or stops them.

## V1.3.5 Real-Track Hardening Amendment (2026-12-12)

Following the 4-stage Toy Rehearsal 3 forensic & clean-slate hostile audit (`V1-3-4-Toy-Rehearsal3.json`), the following real-track scale and rubric invariants were added (with one clean `FREEZE.md` hash sync, keeping `24/24` hashes, `lint12 PASS x4`, and `0` vocabulary collisions):
- **Build-time network & spec-host allowlist (`B1`):** `host/config.json` enables `allow_build_net: true` (`DF_ALLOW_BUILD_NET=1`) matching official grading harnesses while keeping runtime containers strictly airgapped (`--internal`/`--network none`); `guards.static_scan` accepts spec-named hosts from `plan/stage-N/dispatch.md`.
- **Large-spec scale & gate parity (`B2`/`B3`/`B5`):** `DF_MAX_STEPS_PER_TURN=60`, `DF_MAX_SESSION_STEPS=90`, WO cap `<=6 REQs/WO`, automatic `HEALTH`/`INTERFACE` carry-forward across stages, `3g` / `450s` primary gate and `1536m` / `180s` mutant limits, `2400s` `bin/release-check` timeout with `df-web-*` / `df-*-mockweb*` Docker delta cleanup and safe stage `<=N` metric extraction, plus atomic `df_restart()` (`SIGKILL` + `docker start`) crash-durability testing inside `gate_core.py` + `df_req.py`.
- **Scored Optimization Objectives & Usage Telemetry (`B4`/`B6`):** Generic, zero-track-vocabulary mandate directives require beating any baseline starting policy when a dispatch specifies a scored optimization objective; `craft-reviewer` rejects `RELEASE_CHECK: ERROR`, verifies `RUN.md` stage alignment, mutating click safety, and `null`/boolean/bounds validation; `tools/export_usage.py` exports read-only OpenCode `opencode.db` token usage into the official `usage.json` schema; committed `plan/stage-N/state.json` stores only basename `dispatch_source` metadata (no host paths), while `$DF_STATE/inbox/dispatch-stage-N.meta.json` retains local package discovery for `bin/release-check`.
