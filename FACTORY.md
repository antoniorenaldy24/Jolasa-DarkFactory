# JOLASA Dark Factory — V1.3.7 (Topology D: 4-Seat Dual-Gate)

JOLASA Dark Factory is a deterministic, host-enforced, multi-agent software factory running over **BAND** with headless **OpenCode** workers driven by switchable multi-model profiles under `host/opencode/profiles/` (active default **`c17c-ow`**, open-weight API: `moonshotai/kimi-k3.1-pro` on lead, builder and craft; `deepseek/deepseek-v4.1-flash-1214` on verifier; secondary profiles `c17a-ow`, `c17b-hybrid` and `c15-apex`). Every seat pins `small_model` to its own model. Design decisions are recorded in `ADR-008-PARADIGM-S.md`, `ADR-009-MULTI-MODEL-PROFILES.md`, `ADR-010-V136-CHAMPIONSHIP.md`, and `ADR-011-V137-CHAMPIONSHIP.md`.

It solves the core dark-factory failure modes simultaneously:
1. **Closed Black-Box Separation:** Spec-to-test derivation (`@gate-verifier`) executes strictly before implementation (`@core-builder`), preventing white-box coupling or test overfitting to held-back organizer traps.
2. **Zero-Drop Baton Protocol:** All state transitions, commit-provenance checks, private-index commits, outbox confirmation, multi-part handoff transport, and deterministic AUTO routing execute inside host Python (`bin/preturn-hook`, `bin/run`, `bin/turn`, `bin/outbox-hook`, `.githooks/*`) rather than model-side memory.
3. **Dual-Gate Quality Assurance:** Every work order passes an offline Functional Gate (`verification/gate.sh` with concurrent SLA probes and output-fault mutation smoke) before a fail-closed Release & Craft Gate (`@craft-reviewer` running isolated `bin/release-check`, optional isolated `bin/score-lab`, optional 1-cycle `WO-POLISH` followed by mandatory post-polish `RECHECK`, and automatic rollback on polish failure).

---

## Seat Topology (4 Autonomous Seats + Deterministic Host Orchestrator)

| Seat | Port | Ownership (Write) | Strict Blindness (Read Denied) | Primary Responsibility |
| :--- | :---: | :--- | :--- | :--- |
| **`@lead-architect`** | `4096` | `plan/stage-N/{ledger.md,wo.md}` | `verification/**`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Parse human dispatches (materialized as `plan/stage-N/dispatch.md`), pin `REQ-*` observables plus SLA and UI headers verbatim, slice WOs (`<=12 REQs/WO`, configurable), resolve escalations. Host handles AUTO transitions and `FINAL_REPORT` deterministically. |
| **`@core-builder`** | `4097` | `stage-N/**` | `verification/**`, `review/stage-*/receipts/**`, `review/stage-*/state.json`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Implement modular services under `stage-N/` (listen backlog `>=128`, no per-request whole-state re-serialization), vendor dependencies via `bin/vendor-fetch`, verify locally via `bin/preflight` (never direct `docker`), optionally benchmark via `bin/score-lab`, submit `VERIFY`. |
| **`@gate-verifier`** | `4098` | `verification/stage-N/**`, `review/VERDICT.md` (`## DEFECTS` only) | `stage-*/**`, `verification/lib/**`, `verification/gate.sh`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Author cumulative `@pytest.mark.req` and `@pytest.mark.sla` black-box tests strictly from `ledger.md`, pass `bin/test-preflight` (AST arity & lint gate), execute `verification/gate.sh run`, report objective defects. |
| **`@craft-reviewer`** | `4099` | `review/stage-N/craft-review.md` (+ `bin/turn`-verified `release-check.json`) | `verification/**`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Release Reviewer: run `bin/run rel -- bin/release-check <N>` (fail-closed on official tracks, re-run on `RECHECK` after polish), optionally run `bin/score-lab <N>`, audit code/security/VLM JPEG previews (`review/stage-N/ui-preview*`) + `ui-audit.json`, approve or request 1 bounded `WO-POLISH` cycle. |

Ports are the `opencode serve` ports assigned on loopback (`127.0.0.1` only) with Basic authentication (`OPENCODE_SERVER_PASSWORD`). Each seat's mandate opens with `Harness: OpenCode`, `Model: <active profile seat model>`, and `Effort: default` (kept in sync by `tools/profile_switch.py`).

### Execution Flow (Dual-Gate State Machine)

```text
@human Dispatch (inline, SPEC_FILE queue, optional EVALUATOR)
   ─▶ @lead-architect (DISPATCH: ledger.md + wo.md + dispatch.md)
         │ AUTO [WRITE_TESTS]
         ▼
   @gate-verifier (black-box test_*.py + bin/test-preflight; AST arity + strengthen-only + coverage guards)
         │ AUTO [TESTS_READY -> BUILD WO-01]
         ▼
   @core-builder (stage-N/ + bin/vendor-fetch + bin/preflight + optional bin/score-lab -> VERIFY)
         │
         ▼
   @gate-verifier (verification/gate.sh: diff_audit ─▶ static_scan ─▶ airgap build/boot ─▶ df-runner pytest & SLA probe ─▶ M1/M2/M3 mutants ─▶ desktop/mobile JPEG UI audit)
      ├── TEST_DEFECT ─▶ @gate-verifier (TESTS.r<i> rewrite, never misrouted to builder)
      ├── REJECT      ─▶ @core-builder (REPAIR, up to 3 attempts; auto ESCALATE on cap/sig)
      └── ACCEPT      ─▶ AUTO next WO ─▶ all WOs ACCEPTED ─▶ @craft-reviewer (CRAFT_REVIEW + bin/release-check)
                                                               ├── CRAFT_APPROVED (fresh PASS receipt) ─▶ AUTO STAGE_DONE + freeze stage-N/ ─▶ next queued stage or FINAL_REPORT
                                                               └── CRAFT_POLISH (max 1 cycle: WO-POLISH)
                                                                      ├── gate ACCEPT ─▶ official RECHECK (@craft-reviewer) ─▶ STAGE_DONE / STAGE_BLOCKED
                                                                      └── any failure/stall ─▶ AUTO rollback to last_accepted_sha ─▶ fail-closed release gate
```

---

## Architecture Across V1.3.6 Batches (B1 + B2 + B3)

### 1. Eligibility Firewall, Host Isolation & Process Ancestry (`ADR-008`, `B2 T8`, `B3 T11'a`)
- **Process-Ancestry Seat Identity (`SEATCTX` / `host/seat-launch`):** Every OpenCode worker is launched under `seat-launch`. `bin/lib/dfref/seatctx.py` derives seat identity from process ancestry rather than forgeable environment variables, validates `bin/turn` ancestors via `/proc/<pid>/cmdline` and `/proc/<pid>/exe` realpath (closing `exec -a` spoofing), and rejects host-only commands (`emergency`, `sweep`, `preturn-hook`, `outbox-hook`) from inside any seat tree. `DF_HOOK=1` is honored only outside a seat context (host/adapter).
- **Authenticated Loopback OpenCode & Scrubbed Subprocesses:** OpenCode servers require Basic auth (`OPENCODE_SERVER_PASSWORD`), injected only by the host adapter client. Every child process spawned by `bin/run`, `bin/release-check`, `bin/score-lab`, and `tools/ab_verifier.py` strips credential-named variables via `secretscan.without_secret_names` and removes `OPENCODE_SERVER_PASSWORD`.
- **Hardened `bin/run` & Host Permissions (`--harden`):** `bin/run` blocks direct `docker` calls (including quoted forms), dynamic prefix path bypasses (`$PWD`, `$DF_REPO`, `$(pwd)`, backticks), reads of listed ADR documents (`ADR-TOPOLOGY-D`, `ADR-008`, `ADR-009`, `ADR-010`, `ADR-011`), credential files, `kickoff_roots`, cross-seat `/tmp/df-*`, and `verification/lib/`. `host/install.sh --harden` locks `/opt/darkfactory` to `root:<seat-group> 1775` (sticky) with root-owned executables and configs so same-UID seats cannot rename or replace host files while `factory-ctl switch-room` stays operational.
- **Credential & Vocabulary Hygiene:** Pre-commit hooks refuse credential patterns; tool outputs and room logs are redacted; `bin/turn` and `gate.sh` read `INTERFACE`, `HEALTH`, SLA, UI, and organizer-check directives directly from `ledger.md` without `gate.env`. Every `bin/turn commit` and `verification/gate.sh run` verifies SHA-256 parity across infrastructure files against `/opt/darkfactory/manifest.sha256`.

### 2. Verifier Accuracy, AST Preflight & Proxy Performance (`B1 T1–T4`)
- **Structured `TEST_DEFECT` Routing (`B1 T2`):** Gate JUnit XML parsing and deterministic defect classification distinguish broken verifier tests (signature/arity `TypeError` in test helpers, `NameError`, import/collection errors) from product bugs (including product responses whose body happens to mention an exception class name), routing verifier defects back to `@gate-verifier` (`TESTS.r<i>`) instead of wasting builder `REPAIR` attempts.
- **AST Arity Preflight (`B1 T3`, `B3 T9`):** Shared `bin/lib/dfturn/testlint.py` (`ast_preflight`) checks verifier test files for helper/fixture arity mismatches, undefined names, and banned `wait_for_function` calls. `bin/test-preflight` writes a tamper-checked receipt required before `WRITE_TESTS` or `TEST_DEFECT` commits.
- **Debounced Fault Proxy (`B1 T1`):** `verification/lib/fault_proxy.py` debounces stats flushing instead of writing synchronously on every request, removing proxy-induced tail latency before concurrent SLA probes.

### 3. Provider Resilience, Concurrency SLA & Multi-Spec Autonomy (`B2 T5–T7`)
- **Error Taxonomy & Pause-Not-Block (`B2 T5`):** `bin/lib/dfturn/errors.py` classifies structured OpenCode/provider errors (credit exhaustion, transient DNS/network, rate limits, factory aborts) from structured payloads, suppresses raw SDK `send_failure` error text from leaking into BAND rooms, and pauses-and-probes transient/credit failures without falsely marking stages `STAGE_BLOCKED`.
- **Concurrent SLA Gate & Multi-Route UI Audit (`B2 T7`):** Ledgers declare `REQUEST_LIMIT`, `CONCURRENCY_LIMIT`, `SLA_PROBE_PATHS`, and `UI_PATHS`. `gate.sh` runs concurrent SLA probes directly against the candidate container before teardown (nearest-rank p99, failing on any exceedance above limit or p99 above half the limit across two consecutive runs), runs output-fault mutation smoke (`M1`/`M2`/`M3`), and captures viewport-bounded desktop (`1280x800`) and mobile (`375x812`) JPEG previews (`<=1 MiB` each) across declared `UI_PATHS`.
- **Multi-Spec Queue & `FINAL_REPORT` (`B2 T6`):** Human dispatches support multi-stage `SPEC_FILE:` queues materialized byte-for-byte from `kickoff_roots`. The adapter runs `bin/release-check` off the asyncio event loop (`asyncio.to_thread`), advances across queued stages automatically without human gaps, and posts a deterministic host-authored `FINAL_REPORT` on completion.

### 4. Fail-Closed Release Gate, Isolated Score Lab, Multi-Part Handoffs & Verifier A/B (`B3 T10, T12, T11'a, T9, T11'b`)
- **Fail-Closed Release Gate (`B3 T10`):** Single decision module `bin/lib/dfturn/releasegate.py` guards every stage-close path. Receipts bind `official` and `stage_tree` (`HEAD:stage-N`); stale receipts are rejected. Official tracks require fresh `PASS` (or post-polish `CLAIMED_WITH_FAILURES` with evidence), mandate post-polish `RECHECK`, block on official `UNAVAILABLE`/`ERROR` (`INFRA`), reuse fresh receipts in the queue, and enforce `df-harness-runner` presence during `factory-ctl fresh-run`.
- **Isolated Score Lab (`B3 T12`):** `specfile.parse_dispatch_directives()` supports optional `EVALUATOR: <absolute path>` alongside `SPEC_FILE:`. `bin/score-lab <N>` runs the operator-supplied standalone evaluator in a hardened container on an isolated `--internal` Docker network (`--read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 512 --memory 2g --cpus 2`) with stdout/stderr discarded unread and strict numeric-only `/out/score.json` validation. Receipts stay in `$DF_STATE/receipts/` and surface via `Score lab:` handoff lines when fresh.
- **Multi-Part Handoffs (`B3 T11'a`):** Outbox `slot["message"]` carries full handoffs without a 24,000-character truncation cap. Messages over 20,000 characters split deterministically into integrity-checked `HANDOFF_PART` messages (repeating `@mention`), parsed after stripping BAND's leading `@mention` block, reassembled from `0600` disk buffers across restarts, delivered verbatim to both `preturn-hook` and the LLM prompt, and protected by a 120-second orphan timeout (`HANDOFF_PARTS_MISSING`). Product-failure lines in `TEST_DEFECT` handoffs print only `<exc_class> on <nodeid>`.
- **Verifier Model A/B Harness (`B3 T9`):** `tools/ab_verifier.py` evaluates candidate verifier models against generic scenarios (`tests/fixtures/b3/ab_scenarios.json`) using `testlint.ast_preflight`, enforcing hard USD spend caps (`--max-usd`), `--runs >= 3` for live evaluations, and read-only profile protection.
- **Reproducible Operations (`host/`, `tools/`):** `host/install.sh` installs templates with timestamped backups and manifest attestation; `factory-ctl doctor --skip-seats` checks freeze checksums, manifest checksums, `lint12` invariants, profile sync, runner images, and directory hardening; `python3 tools/submission_check.py <repo> --check <package> <track>`, `tools/export_evidence.py`, and `tools/export_usage.py` support offline pre-submission verification and telemetry export.

---

## V1.3.7 Championship Hardening & Fidelity (B4 + B5)

- **Strict Readiness, Non-Leaky Summaries & Configurable Caps (`B4 T16–T17`, `B5 T21`):** `health_probe.py` requires HTTP 200 (and JSON `status == "ok"` when enabled); Phase-A probes pass `-i` to `docker run`; `bin/release-check` writes bounded `FAILURE_SUMMARIES` to a `$DF_STATE` sidecar for `@craft-reviewer` without leaking test node IDs into `craft-review.md`; cached Docker builds use separate `df-cand-c:` tags; `host/config.json` sets `max_reqs_per_wo: 12` and `run_max_output_chars: 8000` (applied to `/opt/darkfactory/config.json` via `host/install.sh --sync-config`).
- **Materials, Hardened `bin/bench` & Deterministic `WO-SCORE` (`B4 T18a–T18b`, `B5 T19`):** `MATERIALS:` directives materialize read-only reference files under `plan/stage-N/materials/`. `bin/bench` runs builder-authored `stage-N/bench/run.py` in a hardened container with host-selected seeds (`100_000_000..999_999_999`), pre-export and post-export symlink checks, `ERROR` (exit 4) on corrupt seed files, 4800s `bin/run` timeout, and finite-float receipt validation driving the `WO-SCORE` loop (`scoreloop.py`).
- **Handoff Spec Fidelity, Auth-Aware SLA, `capture_ui_state` & F-21 (`B5 T20a–T20b`):** Eligible turns embed the full sanitized stage specification (or a pointer above 60,000 chars) and `Materials:` summary; anonymous 401/403 SLA probes classify as `AUTH_REQUIRED` advisory while `bin/turn` enforces `@pytest.mark.sla` coverage unconditionally (`SLA_TEST_MISSING`); `df_req.py` deduplicates top-level definitions and provides `capture_ui_state(page, name)` (up to 6 fixed slots `ui-state-[1-6](-mobile).jpg` + `ui-states.json`); every container-writable host read in `gate_core` and `bin/test-preflight` enforces `O_NOFOLLOW` + `S_ISREG` + size cap (`F-21`).

---

## Telemetry & Iteration History

| Release | Metric | Value | Source |
| :--- | :--- | :--- | :--- |
| V1.3.3 | Four-stage total model spend | $3.72 | audit 02 T3 |
| V1.3.3 | Active four-stage wall-clock duration | 331.8 min | audit 02 T4 |
| V1.3.3 | Cross-stage retest deadlock on changed requirement | S4 | audit 02 F1 |
| V1.3.4 rehearsal 3 | Stages completed with release-check PASS | 4/4 | audit 12 sec.2 |
| V1.3.4 rehearsal 3 | Four-stage rehearsal model spend | $1.44 | audit 12 sec.2 |
| V1.3.4 rehearsal 3 | Total rehearsal delivery time | ~109 min | audit 12 sec.2 |
| V1.3.4 rehearsal 3 | Human dispatch gaps motivating multi-spec queue | ~28 min | audit 12 sec.2 |
| V1.3.5 | Incomplete initial-stage run model spend | $3.05 | audit 12 sec.3 |
| V1.3.5 | Verifier test arity defects routed as REPAIR after retest | 23 -> 26 | audit 12 K4 |
| V1.3.5 | Provider credit / DNS / factory-aborted error events | 8 / 4 / 63 | contract 19 D2 |
| V1.3.5 | Default HTTP server socket listen backlog | 5 | audit 14 sec.1 |
| V1.3.5 | Concurrent latency exceedances on small state | 10/50 and 16/50 | audit 14 sec.1 |
| V1.3.5 | Concurrent latency exceedances on single blob store (builder-side measurement) | 29/50 | plan 13 (builder-side measurement) |
| V1.3.6 B2 | Blob-store fixture vs reference fixture concurrent latency | p99 0.91-1.31 s vs ~75 ms | contract 19 D5 |
| V1.3.6 B2 | Fault-proxy latency overhead (synchronous vs debounced flush) | +35.64 ms -> -9.83 ms | commit f1a221b message; independently replicated in validation 20 (+37 ms vs -0.6..-10 ms) |
| V1.3.4 rehearsal 3 | Raw provider error events leaked to room before suppression | 4 | contract 19 D2 |
| V1.3.6 B1.1 | Passing test suite at initial batch baseline | 421 | validation 18 |
| V1.3.6 B2.1 | Passing test suite at second batch baseline | 490 | validation 21 |
---

## V1.3.7 Production Run — Exposure Track (Stages 1–4)

The submitted repository (`main`, preserving all 353 agent commits intact up to `d4c2478`) records a complete four-stage Exposure run driven by profile **`c17c-ow`** (100% open-weight models via OpenRouter) from **one** human `SPEC_FILE` queue dispatch (`2026-12-17T18:05:43Z`) through host-generated `FINAL_REPORT` (`2026-12-19T03:47:31Z`).

### Measured Time, Collaboration & Model Spend

- **Room Log (`room.json`):** 15,840 total events — **1 human message** (initial multi-stage dispatch) and **15,835 agent events** (`core-builder`: 9,331; `gate-verifier`: 5,086; `lead-architect`: 1,045; `craft-reviewer`: 377; 7,685 tool calls + 7,685 tool results + 465 text messages).
- **Git Provenance (`d4c2478`):** 353 agent commits balanced across all four seats (`gate-verifier`: 123, `core-builder`: 112, `lead-architect`: 109, `craft-reviewer`: 6, `factory-bot`: 3).
- **Wall-Clock Duration (`plan/final-report.md`):**
  - Stage 1: `59,331.0s` (includes an offline operator infrastructure pause & recovery after a `422` notice-mention bug during early Stage 1, resolved in host code `0830864` with zero manual edits to `stage-1/`).
  - Stage 2: `16,238.4s` (**4.5 h**, zero human intervention).
  - Stage 3: `22,056.9s` (**6.1 h**, zero human intervention).
  - Stage 4: `23,668.4s` (**6.6 h**, zero human intervention).
- **Exact OpenCode / OpenRouter Model Spend (`usage.json`, 269 sessions, 4,963 assistant turns):**

| Model (Open-Weight via OpenRouter) | Seats | Sessions | Input (uncached) | Cache Read | Output + Reasoning | Measured Spend |
| :--- | :--- | :---: | ---: | ---: | ---: | ---: |
| `moonshotai/kimi-k3.1-pro` | lead, builder, craft | 144 | 12,588,112 | 184,813,620 | 1,861,631 | **$40.38** |
| `deepseek/deepseek-v4.1-flash-1214` | gate-verifier | 125 | 5,459,186 | 67,447,424 | 1,955,974 | **$1.31** |
| **Total** | **4 seats** | **269** | **18,047,298** | **252,261,044** | **3,817,605** | **$41.69** |

Routing the high-volume black-box test author (`@gate-verifier`, 41% of all LLM turns and 123 commits) to `deepseek-v4.1-flash-1214` cost only `$1.31` (3.1% of total spend) while keeping `0` recorded `TEST_DEFECT`s across all four stages.

### Concrete Bad Results Caught & Recovered Autonomously

1. **53 Functional Gate Rejections (`21 + 10 + 12 + 10` across Stages 1–4):** `@gate-verifier`'s spec-first black-box suites, concurrent SLA probes, and mutation checks caught defects before any WO could advance, forcing targeted `@core-builder` repairs and `@lead-architect` WO re-slicing (e.g., Stage 3 `WO-06` split into `r1a/r2a/r1b/r1c`; Stage 4 `WO-02/WO-03/WO-05` iteratively repaired until all checks passed).
2. **3 Automatic Score-Regression Rollbacks (`aaf92e9`, `06cd971`, `c677ef7`):**
   - On Stage 3 `WO-SCORE-2`, a planner change regressed benchmark loss from `-115,902` to `-116,824`. Host `scoreloop.py` rejected the regression, automatically committed `ROLLBACK` (`06cd971`) back to the prior best tree, and allowed `WO-SCORE-3` to improve to `-115,866` (`04bba2d`).
   - On Stage 4 `WO-SCORE-3`, a stale benchmark receipt triggered automatic `ROLLBACK` (`c677ef7`), preserving `WO-SCORE-2`'s best candidate (`-224,097` vs starting-policy baseline `-283,791`, `+59,694` gain on the in-run bench).
3. **White-Box Craft Review Catches (`Stage 1` & `Stage 4` `CRAFT_POLISH`):**
   - Even after `stage-4/` passed the official isolated `bin/release-check 4` (`1..4: pass`), `@craft-reviewer` audited `stage-4/dashboard.py` plus desktop/mobile previews (`review/stage-4/ui-preview*.jpg`) and caught a missing empty-state UX indicator when an ecosystem filter matches zero open exposures (`e6e82b7`, `CRAFT_POLISH`).
   - `@core-builder` implemented the fix one-shot (`099c445`) inside the fleet panel while keeping `exposures` container children strictly compliant with REQ-62/REQ-63, passed functional gate re-verification (`1a13e55`), and passed mandatory post-polish `bin/release-check 4` `RECHECK` (`137.96s`, `stages 1..4: pass`) before `CRAFT_APPROVED` (`26b535e`).

### Official Isolated Harness & Post-Run Full-Scale Exposure Evaluation

| Stage | Official `--mode isolated` (`--all`) | Official `share` / `overshoot` | Unseen Full-Scale 90d×200-Dep Score (`world_1..4` + `held.quarter_score`) |
| :---: | :--- | :---: | :--- |
| **1** | `PASS` (`8/8`) | `1.0` / `null` | **42.1 / 100** (`34.5`, `45.0`, `46.7` · `0` broken · `slowest 0.076–0.146s`) |
| **2** | `PASS` (`8/8`, `12/12`) | `1.0` / `null` | **57.0 / 100** (`52.5`, `54.3`, `64.2` · `0` broken · `slowest 0.068–0.145s`) |
| **3** | `PASS` (`8/8`, `12/12`, `6/6`) | `1.0` / `null` | `0.0 / 100` (`3/3` quarters hit `POST /plans > 1s` on peak 200-dep day) |
| **4** | `PASS` (`8/8`, `12/12`, `6/6`, `6/6`) | `1.0` / `null` | `0.0 / 100` (`4/4` quarters hit `POST /plans > 1s` on peak 200-dep day) |

**Engineering Post-Mortem (Honest Limitation):** Every stage folder builds cleanly in `--mode isolated`, passes all shipped functional & upgrade-transfer checks (`4/4` claimed), maintains `<300 LOC` per Python module, and keeps `0px` mobile UI overflow with CSP/`nosniff`. On full-size 90-day × 200-deployment quarters, Stages 1–2 cut exposure loss by **42.1%–57.0%** with sub-150ms worst-case latency. However, in Stages 3–4, `@core-builder`'s in-run `stage-N/bench/run.py` benchmarked on 12–20 deployments to fit turn timeouts; as a result, `dependency_optimizer.py`'s beam/greedy dependency search shipped without a `time.monotonic()` deadline guard and exceeded the 1.0s `POST /plans` limit on peak 200-deployment days. In keeping with hackathon autonomy rules, no manual edits were applied to `stage-3/` or `stage-4/` after the run. A future factory revision should require `bin/bench` to include at least one full-scale (`200`-deployment) latency canary seed.

---

## Standing Up This Factory (Reproducibility Guide)

Another team can deploy and run this factory against any multi-stage HTTP/CLI specification:

1. **Prerequisites:** Linux / WSL2 host, Python 3.10+, Docker daemon, OpenCode CLI, BAND room + 4 seat accounts (`@lead-architect`, `@core-builder`, `@gate-verifier`, `@craft-reviewer`), and an OpenRouter API key.
2. **Build runner images & install host control plane:**
   ```sh
   docker build -t df-runner:v1 verification/lib/runner
   docker build -t df-faultproxy:v1 verification/lib/faultproxy
   sudo host/install.sh --sync-config --harden
   ```
3. **Configure credentials outside the repo:** Copy `host/seats.env.example` to `/opt/darkfactory/seats.env` (`0600`) with your BAND seat tokens, and configure OpenRouter credentials in OpenCode's `auth.json` (`0600`).
4. **Verify host readiness & start a fresh sandbox:**
   ```sh
   /opt/darkfactory/factory-ctl doctor --skip-seats
   /opt/darkfactory/factory-ctl fresh-run --room <BAND-ROOM-UUID>
   /opt/darkfactory/factory-ctl start
   ```
5. **Dispatch specs in BAND:** Send a single `@lead-architect` message naming one or more `SPEC_FILE: <path>` lines (plus optional `MATERIALS:` paths). The factory executes planning, black-box testing, implementation, score optimization, craft review, and official `release-check` across every queued stage automatically.
