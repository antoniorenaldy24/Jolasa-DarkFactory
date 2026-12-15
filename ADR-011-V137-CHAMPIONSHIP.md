# ADR-011: V1.3.7 Championship Hardening, Spec Fidelity, Benchmark Security & F-21 Symlink Closure

- **Status:** Accepted (single `FREEZE.md` reopen: 5 non-ref files updated, 19 `ref/**` SHA-256 hashes unchanged)
- **Date:** 2026-12-15
- **Supersedes / Extends:** `ADR-010-V136-CHAMPIONSHIP.md` (active open-weight profile `host/opencode/ACTIVE` remains `c17a-ow`; any future profile switch requires live `tools/ab_verifier.py` evidence and its own ratified commit)

## 1. Scope: Batch 4 (`T16`–`T18b`) and Batch 5 (`T19`–`T21`)

V1.3.7 delivers two ratified hardening batches on top of `07e70c9`:

- **Batch 4 (`T16` to `T18b`, GO @ `d5ba33e`):**
  - `T16`: strict readiness (`health_probe`), non-leaky `FAILURE_SUMMARIES` sidecar for `@craft-reviewer`, and shared secret-name scrubbing across Docker/airgap invocations.
  - `T17`: configurable `max_reqs_per_wo` and `run_max_output_chars` in `host/config.json`, separated cached image tag (`df-cand-c:`), and Phase-A `docker run -i` readiness fix (**Addendum 27-A**).
  - `T18a`: `MATERIALS:` ingestion into `plan/stage-N/materials/`, isolated `bin/bench` harness with host-generated seeds (`100_000_000..999_999_999`, **Addendum 27-B**), seed masking, literal-seed scanning, and `O_NOFOLLOW` reads on `/out/score.json` and `/out/bench.json`.
  - `T18b`: deterministic `WO-SCORE` optimization loop (`scoreloop.py`) with frozen `stage-N/bench/` and automatic rollback on regression or `NO_PROGRESS`.
- **Batch 5 (`T19` to `T21`):**
  - `T19`: pre-export and post-export symlink refusal in `bin/bench`, explicit `ERROR` (exit 4) on corrupt seed files, 4800s `bin/run` timeout, concise `BUILD` bench instruction line, and finite-float receipt coercion in `_bench_receipt_state`.
  - `T20a` and `T20b`: full spec embedding (or pointer above 60,000 chars, never truncated) with sanitization legend and `Materials:` summary in eligible handoffs, `CRAFT_REVIEW` negative-space audit guidance, F-20 oracle sync (`8b6a0ac6...`), auth-aware SLA probe (`AUTH_REQUIRED` advisory), unconditional `SLA_TEST_MISSING` enforcement, `df_req.py` deduplication, fixed-slot `capture_ui_state(page, name)` (`ui-state-[1-6](-mobile).jpg` + `ui-states.json`), and **F-21** container-writable symlink read closure (`O_NOFOLLOW` + `S_ISREG` + pre-read size cap + `dir_fd`).
  - `T21`: raises `max_reqs_per_wo` from `6` to `12` in `host/config.json`, adds `ADR-011-V137-CHAMPIONSHIP.md` to the `bin/run` internal-doc deny list for all four seats, updates the four standing mandates and `STAGE2-INFRASTRUCTURE-CONTRACT.md` §16, updates `FACTORY.md`, and reopens `FREEZE.md` once for the exact 5 non-ref files.

## 2. Single `FREEZE.md` Reopen (5 Non-Ref Files Updated, 19 `ref/**` Intact)

`T19`, `T20a`, and `T20b` left `FREEZE.md` untouched (`24/24` identical to `d5ba33e`). `T21` reopens `FREEZE.md` once to update exact 5 non-ref hashes (`mandates/lead-architect.md`, `mandates/core-builder.md`, `mandates/gate-verifier.md`, `mandates/craft-reviewer.md`, and append-only `STAGE2-INFRASTRUCTURE-CONTRACT.md` §16). All 19 `ref/**` hashes remain byte-identical to `tests/fixtures/b3/freeze_8d5f3d0.txt`.

## 3. Binding Design Decisions

1. **Rejected Config Key (`require_sla_test_on_numeric_limit`):** Rejected permanently. `SLA_TEST_MISSING` enforcement in `bin/turn` is unconditional whenever a ledger declares numeric SLA limits; adding a config toggle could only weaken coverage enforcement. The key `require_sla_test_on_numeric_limit` appears nowhere in `bin/`, `verification/`, `host/`, or `tools/`.
2. **F-21 Container-Writable Symlink Closure:** Every host read from container-writable directories (`gate_core` `report.json`, `proxy.json`, `junit.xml`, `sla-probe.json`, `ui-audit.json`, `ui-preview*.jpg`, `ui-states/`, `ctrl` requests, and `bin/test-preflight` outputs) uses `safeio` (`O_NOFOLLOW`, `S_ISREG`, pre-read size cap, and `O_DIRECTORY|O_NOFOLLOW` with `dir_fd` for `ui-states/`), eliminating host-file exfiltration through container-planted symlinks.
3. **Open-Weight Profile Discipline (`c17a-ow` + `tools/ab_verifier.py`):** B5 does not alter `host/opencode/**`. Active profile `c17a-ow` stays unchanged until live open-weight A/B evidence from `tools/ab_verifier.py` justifies a separate ratified profile-switch commit.
4. **Operator Post-Merge Config Sync:** After merging V1.3.7, operators run `host/install.sh --sync-config` to merge `max_reqs_per_wo: 12` (alongside B4 keys) into `/opt/darkfactory/config.json` without overwriting host-local settings.

## 4. Accepted Residual Risks

The following residual risks are explicitly accepted for V1.3.7:

1. **R-1 (Model Compliance):** Models may still under-utilize embedded spec text or `capture_ui_state`; mitigated by mandates, unconditional `SLA_TEST_MISSING` checks, and static `UI_PATHS` fallback previews.
2. **R-2 (Oversized Specifications > 60,000 Chars):** Specs exceeding 60,000 characters fall back to a file pointer instead of inline embedding to stay within multi-part handoff budgets.
3. **R-3 (`DF_BENCH_TIMEOUT` Operator Override):** Operator-supplied `DF_BENCH_TIMEOUT` carries no hardcoded upper clamp beyond process timeouts.
4. **R-4 (`AUTH_REQUIRED` Advisory Latency):** Authenticated endpoint latency is verified by `@pytest.mark.sla` tests rather than anonymous gate probes.
5. **R-5 (Dynamic TASK Truncation Ceiling):** `_format_work` caps dynamic TASK text at 6,000 characters; verified non-truncating on current templates.
6. **R-6 (Mandate Token Headroom):** `@craft-reviewer` sits close to the 1,480 central token ceiling; future mandate additions must replace rather than append text.
7. **R-7 (Retained Review History):** Unused `ui-state-<k>.jpg` files from prior accepted attempts remain in git history under `review/stage-N/`; `ui-states.json` is authoritative and handoffs reference only manifest-listed slots.
