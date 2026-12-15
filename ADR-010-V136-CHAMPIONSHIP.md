# ADR-010: V1.3.6 Championship Hardening, Fail-Closed Release Gate, Isolated Score Lab & Multi-Part Handoffs

- **Status:** Accepted (single `FREEZE.md` reopen: 5 non-ref files updated, 19 `ref/**` SHA-256 hashes unchanged)
- **Date:** 2026-12-14
- **Supersedes / Extends:** `ADR-008-PARADIGM-S.md` and `ADR-009-MULTI-MODEL-PROFILES.md` (multi-model profiles under `host/opencode/profiles/` remain unchanged)

## 1. Single FREEZE Reopen (5 Files Updated, 19 `ref/**` Intact)

Batch 1 and Batch 2 of V1.3.6 kept `FREEZE.md` locked (`24/24` hashes identical to `8d5f3d0`). Batch 3 (`T11'b`) reopens `FREEZE.md` **once** to align the four standing mandates and the Stage 2 infrastructure contract with verified B1–B3 invariants:

- Updated (exact 5 files): `mandates/lead-architect.md`, `mandates/core-builder.md`, `mandates/gate-verifier.md`, `mandates/craft-reviewer.md`, and `STAGE2-INFRASTRUCTURE-CONTRACT.md`.
- Unchanged (exact 19 files): every `ref/**` hash remains byte-identical to `8d5f3d0` (`tests/fixtures/b3/freeze_8d5f3d0.txt`), and all 99 reference tests remain untouched and green.
- Active profile (`host/opencode/ACTIVE` = `c17a-ow`) and lines 1–3 (`Harness:` / `Model:` / `Effort:`) of all four mandates are unchanged.
- **Addendum 22-A (B3.1):** single follow-up hash refresh on `mandates/lead-architect.md` only (NB-3 SLA header syntax alignment with `plan.parse_ledger`); all 23 other hashes (19 `ref/**`, 3 other mandates, and `STAGE2-INFRASTRUCTURE-CONTRACT.md`) remain unchanged from `9fb3b3e`.

## 2. Decision on F4 (`FIXTURE_CONTRACT` in `WRITE_TESTS`)

Audit 20 finding **F4** noted that `WRITE_TESTS` task blocks emit three extra lines in `FIXTURE_CONTRACT` describing the runner fixture signatures (`concurrent`, `assert_sla`, `previous_base_url`).

- **Decision:** Accept the three `FIXTURE_CONTRACT` lines as a factual runner-fixture API catalog emitted **only** in `WRITE_TESTS` task blocks so `@gate-verifier` knows exact callable signatures without reading `verification/lib/`.
- **Boundary:** Behavioral and policy instructions remain strictly forbidden inside dynamic task blocks; all standing rules live solely in `mandates/*.md`.

## 3. T10 — Fail-Closed Release Gate (`RECHECK` & Post-Polish `CLAIMED_WITH_FAILURES`)

Prior to B3, release-check enforcement checked only seat-authored `CRAFT_APPROVED` commits, leaving six bypass paths (including direct `STAGE_DONE` after accepted `WO-POLISH` without re-running `bin/release-check`, and `UNAVAILABLE` on official tracks when the harness runner image or Python runtime was missing).

- **Single Gate Module:** `bin/lib/dfturn/releasegate.py` implements the binding 60-row `gate()` and 391-row `route()` tables used across every stage-close path (seat commit, lead AUTO transition, polish accept, emergency craft close, protocol reissue, polish abort).
- **Receipt Freshness & Track Awareness:** Every release-check receipt records `official` (`bool`) and `stage_tree` (`git rev-parse HEAD:stage-N`). Stale receipts (`stage_tree != HEAD:stage-N`) are rejected. On official tracks, `UNAVAILABLE` or `ERROR` routes to `STAGE_BLOCKED(INFRA)`.
- **Mandatory Post-Polish `RECHECK`:** Accepting `WO-POLISH` on an official track when craft review is enabled routes back to `CRAFT_REVIEW` (`RECHECK`) so `@craft-reviewer` verifies the polished tree with a fresh `bin/release-check`.
- **Pre-Polish vs Post-Polish `CLAIMED_WITH_FAILURES`:** Pre-polish `CLAIMED_WITH_FAILURES` is rejected (forcing `CRAFT_POLISH`). Post-polish `CLAIMED_WITH_FAILURES` is permitted to close `STAGE_DONE` with an explicit evidence line so valid claimed stages remain in the scored stage chain.
- **No-Progress & Queue Reuse:** `@craft-reviewer --reason NO_PROGRESS` commits are always recorded and adjudicated fail-closed by the lead. Multi-spec queue `NEED_RELEASE_CHECK` reuses fresh receipts without redundant host runs. `bin/release-check --selftest` checks `df-harness-runner` presence, enforced by `factory-ctl fresh-run` step 9.

## 4. T12 — Isolated Evaluator & `bin/score-lab` Anti-Exfiltration Protocol

To measure numeric optimization quality without exposing organizer evaluator logic or leaking host secrets:

- **Dispatch Directive:** `specfile.parse_dispatch_directives()` parses `SPEC_FILE:` and optional `EVALUATOR:` in any order while `requested_paths()` remains unchanged (continuing to reject `EVALUATOR:`).
- **Operator-Supplied Standalone Evaluator:** Because reference track evaluators are libraries rather than standalone CLIs, `EVALUATOR:` points to an operator-supplied standalone single-file script within `kickoff_roots`, materialized read-only (`0444`) under `$DF_STATE` with SHA-256 verification across queued stages. Absolute host paths are never persisted in `state.json`.
- **Anti-Exfiltration Sandbox:** `bin/score-lab <N>` (permitted for `@core-builder` and `@craft-reviewer`, denied for `@lead-architect` and `@gate-verifier`) executes the evaluator inside a hardened container (isolated `--internal` Docker network reaching only candidate `cand:8080`, `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 512`, `--memory 2g`, `--cpus 2`, `--tmpfs /tmp:rw,size=256m`, non-root `--user`, read-only evaluator mount, single writable `/out`) with scrubbed child environment (`secretscan.without_secret_names` + `OPENCODE_SERVER_PASSWORD` removed).
- **Strict Output Whitelist:** Evaluator stdout and stderr are discarded unread. Only `/out/score.json` matching the strict numeric-only schema (required `value`, plus optional `baseline_value`, `p50_ms`, `p99_ms`, `max_ms`, `violations`, `seeds` — finite numbers and non-negative integer counts only, `<=4096` bytes) is accepted; any string, boolean, NaN/Inf, or unknown key is rejected.

## 5. T11' — Multi-Part Handoffs, Orphan Timeout & Host Hardening

- **Full-Fidelity Multi-Part Transport:** The outbox schema stays unchanged while removing the 24,000-character truncation cap. `handoff.split_handoff_parts()` deterministically splits messages over 20,000 characters into `M` parts carrying `[HANDOFF_PART i/M KEY=<turn_key> COMMIT=<sha7> SHA=<sha256[:16]> LEN=<len>]` headers (up to 12 parts of `<=20,000` chars) with identical `@mention` tags on every part so BAND delivers all parts.
- **Crash-Safe Reassembly & 120 s Timeout:** The receiving adapter strips BAND's leading `@mention` block on line 1 (`^(?:@\S+\s+)*`, Addendum 22-A), buffers parts on disk (`0600`), suppresses `preturn-hook` and LLM turns until part `M/M` passes integrity checks, passes the full reassembled text into both `preturn-hook` and the LLM prompt (`super().on_turn` + retry/reinject paths), tolerates restarts and interleaved messages, and enforces a 120-second orphan timeout (`HANDOFF_PARTS_MISSING` banner + structured JSONL event).
- **A3-13 & Hardening (`F5`–`F9`, `--harden`):** Product-failure summaries in `TEST_DEFECT` handoffs omit raw exception message bodies (`<exc_class> on <nodeid>`). `bin/run` blocks dynamic prefix path bypasses (`$PWD`, `$DF_REPO`, `$(pwd)`, backticks), quoted docker tokens, and reads of listed ADR documents (`ADR-TOPOLOGY-D.md`, `ADR-008`, `ADR-009`, `ADR-010`), while fixing verifier read false positives. `host/install.sh --harden` sets the target directory to `root:<seat-group> 1775` (sticky) with root-owned binaries/configs so same-UID seats cannot rename or replace host files while `switch-room` continues working.

## 6. A3-24 — `SEATCTX` and `seat-launch` Process Ancestry Identity

Seat identity no longer trusts forgeable environment variables (`DF_SEAT`, `DF_REPO`, `DF_STATE`, `DF_CONFIG`):

- Every OpenCode worker runs under `host/seat-launch`. `bin/lib/dfref/seatctx.py` resolves seat identity from process-tree ancestry, validates `bin/turn` ancestors via `/proc/<pid>/cmdline` and `/proc/<pid>/exe` realpath (closing `exec -a` spoofing, F8), and rejects host-only commands inside any seat tree.
- `DF_HOOK=1` is only honored outside a seat context (adapter/host). `STAGE2-INFRASTRUCTURE-CONTRACT.md` lines 279, 384, and 437 are updated to record this invariant, while line 665 (T39) explicitly notes that frozen `ref/` retains the reference `DF_HOOK=1` contract.

## 7. Explicit Closure of A3-5 and A3-9

- **A3-5 (Closed — Not Required):** Reversing `bin/release-check`'s strict "never prints test names" policy to forward shipped test logs to `@lead-architect` or `@gate-verifier` would weaken black-box anti-leakage guarantees without proven benefit. The no-leakage invariant stands.
- **A3-9 (Closed — Not Required):** `bin/score-lab` writes receipts solely to `$DF_STATE/receipts/` and never writes inside the repository working tree, eliminating any need to expand git pre-commit allowlists.

## 8. Accepted Residual Risks

The following residual risks from Contract 22 §8 are explicitly accepted for V1.3.6:

1. **Same-UID argv-memory overwrite (`setproctitle`):** A same-UID process could theoretically overwrite its own `/proc/<pid>/cmdline` memory. `K11a.7` closes trivial `exec -a` spoofing, direct `git` remains denied by `bin/run`, while interactive interpreter options such as `python3 -i <repo>/bin/turn` or `PYTHONPATH`/`sitecustomize` remain part of the same-UID direct-interpreter residual (F-11).
2. **Interpreter heredoc reads of gate code (F5):** Code passed inside an interpreter heredoc is not a shell path operand; `@gate-verifier` retains read access to its own workspace as in B2.
3. **Interpreter-level docker string obfuscation (`'do'+'cker'`, F6):** Shell quoting obfuscation is closed; arbitrary runtime string construction inside interpreters remains bounded by the existing allowlisted-tool residual.
4. **Same-UID ownership of `seats.env` after `--harden`:** Retained so operator `switch-room` works under the same UID; `seats.env` remains text-denied by `bin/run` and excluded from child environments.
5. **Total transport drop of a handoff part in BAND:** External transport loss cannot be prevented by the factory; mitigated by the 120-second orphan timeout (`HANDOFF_PARTS_MISSING`) and complete git-committed artifacts in the repository.
6. **Live BAND message-length ceiling for 20,000-character parts:** Unverified on live BAND transport until post-GO operator rehearsal checks `deliveryStatus` on multi-part handoffs.
