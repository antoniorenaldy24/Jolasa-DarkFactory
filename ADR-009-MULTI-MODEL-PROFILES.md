# ADR-009: Multi-Model Profiles, Cross-Family Verification & Post-L1 Security Hardening (V1.3.4)

- **Status:** Accepted (reopens `FREEZE.md` mandate headers only; `24/24` SHA-256 preserved)
- **Date:** 2026-12-11
- **Supersedes:** Single-model `qwen/qwen3.8-27b` hardcoding in `ADR-008-PARADIGM-S.md` §8

## 1. Context & Official Rule Change

On 2026-12-10, Starfield Labs removed the `<= 32B` small-model category for the Dark Factory Hackathon (kickoff 2026-12-14) and stated:

> "All models are allowed. Focus on open-weight models through an API, and running a model locally is optional."

With frontier models permitted, passing Stages 1-4 is table stakes; winning depends on Factory + Teamwork rubric quality (50-75% across SF/TLV/WD), cross-family verification rigor, zero `harness check` violations, and predictable cost/speed.

## 2. Empirical Evidence (Live Spike-Model Tier A-E via OpenCode 1.19.6)

Live probes through headless OpenCode 1.19.6 (total spend `$0.235`, 75 real multi-step calls, real `df-runner:v1` Playwright JPEGs) verified:

- **`moonshotai/kimi-k3.1-pro` (`["Fireworks", "DeepInfra"]`):** 57.2 tok/s on Fireworks, 96.6% prompt cache hit, 0 HTTP errors, 0 `finish=length`, exact 40-hex SHA echo, and 4/4 VLM defect + clean control accuracy at 8.03s (`$0.009/call`). Fireworks reports `quantization: "unknown"` on OpenRouter, so open-weight seats MUST omit a global `quantizations` filter and rely on explicit `order` + `allow_fallbacks: false`.
- **`xiaomi/mimo-v2.6-pro` (`["DeepInfra", "Xiaomi"]`, MIT):** 46.3 tok/s, 99.4% cache hit, 0 HTTP errors across 21 live calls despite `reff=0` metadata, exact 40-hex SHA echo.
- **`deepseek/deepseek-v4.1-flash-1017` (`["DeepInfra", "Cohere"]`, MIT):** 84-141.5 tok/s, 99.1% cache hit, and decisive Tier C black-box verifier knockout (17 pytest tests in 24.02s, `$0.0016`, 0 AST errors, 100% reference pass, 3/3 mutants killed vs Tencent Hy4 stalling 85s with 0 files written).

## 3. Decision: Three Switchable Profiles (`c17a-ow` Active Default)

Profile bundles live under `host/opencode/profiles/<name>/` (`profile.json` + four `opencode-<seat>.json` files), with `host/opencode/ACTIVE` selecting the active profile and `tools/profile_switch.py <name>` atomically syncing `host/opencode/opencode-*.json`, `mandates/*.md` lines 1-3, and `FREEZE.md`.

| Profile | `lead-architect` | `core-builder` | `gate-verifier` | `craft-reviewer` | Routing Policy | Est. 4-Stage Cost (`0.55x` / `1.0x`) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`c17a-ow`** *(active, P3)* | `moonshotai/kimi-k3.1-pro` | `moonshotai/kimi-k3.1-pro` | `deepseek/deepseek-v4.1-flash-1017` | `moonshotai/kimi-k3.1-pro` | Explicit `order`, `allow_fallbacks: false`, no `quantizations` | `$3.20` / `$5.80` |
| **`c17b-hybrid`** | `anthropic/claude-opus-5.5` | `xiaomi/mimo-v2.6-pro` | `deepseek/deepseek-v4.1-flash-1017` | `google/gemini-4-hydrogen` | Proprietary omits `options`; OW pinned | `$3.39` / `$6.16` |
| **`c15-apex`** | `anthropic/claude-opus-5.5` | `anthropic/claude-sonnet-5.5` | `google/gemini-4-hydrogen` | `google/gemini-4-neon` | Proprietary omits `options` (sticky cache) | `~$40-$48` (`1.0x`) |

Key invariants enforced by `tools/profile_lib.py`, `tools/lint12.py`, `host/install.sh`, and `host/factory-ctl`:

1. **Per-seat JSON is SSOT (closes audit F1):** `factory-ctl start` reads `provider_id` and `model_id` strictly from `opencode-<seat>.json`. Legacy `OPENCODE_MODEL_ID_*` entries in `seats.env` are ignored with a warning and can no longer override the installed profile.
2. **OpenCode 1.19.6 config safety:** `small_model == model` on every seat; no colon suffix (`:exacto`); paired `limit.context` + `limit.output` (`262144` for Kimi/MiMo, `131072` for DS Flash, `1000000`/`1048576` for proprietary; output `16384`); no `interleaved` or `reasoning` overrides.
3. **Mandate header parity:** `host/install.sh --profile <name>` refuses installation unless committed `mandates/*.md` lines 1-3 match the target profile (`Harness: OpenCode`, `Model: <seat model>`, `Effort: default`).

## 4. Security & Correctness Hardening Included in Batch 1 (F1-F6, A6-sec)

- **F2 (`plan.py`):** `validate_req_lineage` rejects `BASELINE` rows whose whitespace-collapsed `observable` or `check` drifted from prior-stage `live[rid]` (while allowing updated citation quotes).
- **F3 (3-layer builder receipts isolation):** (1) `opencode-core-builder.json` denies `review/stage-*/receipts/**` and `review/stage-*/state.json`; (2) `bin/run` denies builder access to `review/` receipts/state paths (including `git show HEAD:review/...`, `cd review/...`, and wildcards) without blocking an app's own `stage-*/receipts.py` or `/receipts` routes, and excludes `review/stage-*/state.json` from builder git history; (3) `plan.render_verdict_frontmatter` strips `failing_ids` and `failing_tests_by_req` from `review/VERDICT.md` while keeping full maps inside `receipts/*.json` for verifier and lead.
- **F4 (per-seat `TMPDIR`):** `factory-ctl` and `bin/run` isolate each seat to `/tmp/df-<seat>` (`0700`); `external_directory` narrows to `"/tmp/df-<seat>/**"`; `bin/run` denies cross-seat `/tmp/df-*` access and wildcards.
- **F5 & F6 (`engine.py`):** `BUILD`/`REPAIR` filters `target_ids` out of `keep_ids`; Clarify excludes `REMOVED` IDs from `changed_reqs`; DISPATCH summary reports `(+N more WOs)` when `len(wos) > 4`.
- **A6-sec (`bin/run`):** Non-allowlisted seat commands referencing configured `kickoff_roots` are denied (`bin/turn begin` stays allowlisted for `SPEC_FILE`).
- **ADR read-deny:** Every seat JSON denies `ADR-009-MULTI-MODEL-PROFILES.md` alongside `ADR-008-PARADIGM-S.md`.


## 5. Batch 2 Championship Multipliers (A9 & A6)

- **A9 (`bin/lib/dfturn/handoff.py`, `engine.py`, `adapter.py`):** Deterministic commit-tree `== HANDOFF ==` reconstruction for live and REPLAY messages (credential-redacted, `@`-neutralized, header-escaped, 24,000-char cap) paired with verbatim `slot["message"]` delivery in `ToolCallRecorder` so `bin/run` stdout truncation never strips WO-scoped handoffs in BAND chat logs.
- **A6 (`bin/release-check`, `bin/run`, `hookcheck.py`, `engine.py`, `mandates/craft-reviewer.md`):** Evolves Seat #4 into a Release Reviewer running the official isolated harness (`bin/run rel -- bin/release-check <N>`) with immediate Stage `N+1` probe deletion, zero raw stdout leakage, SIGINT/SIGTERM Docker delta cleanup, graceful `UNAVAILABLE` fallback, and hook-enforced byte-identical `review/stage-N/release-check.json` receipts (separate from `craft-review.md`'s 1-5 polish-item cap). `FREEZE.md` hash for `mandates/craft-reviewer.md` updated (`24/24` valid).

## 6. Rehearsal Amendment (2026-12-12): `c17a-ow` Core-Builder Swap to P3 (`kimi-k3.1-pro`)

Live Toy Rehearsals 1 and 2 on `f400247` exposed a disqualifying multi-turn agentic failure in `xiaomi/mimo-v2.6-pro` as `core-builder` despite clean single-turn Spike Tier B results:
- **Rehearsal 1 (`df-rehearsal-toy`):** 118 calls (`$0.2129`), 151 shell calls vs 2 native `read` calls, 5-minute stall on `WO-01` step 3 (11,787 reasoning tokens), and two `NO_PROGRESS: 20 calls` failures (`WO-04`, `WO-04.r2a`).
- **Rehearsal 2 (`df-rehearsal-toy2`, even with explicit native `read` guidance):** `WO-01` (29 steps, 331s) and `WO-01.r1a` (18 steps, 409s) both wrote **0 files** into `stage-1/`, snooped factory docs/tests via shell, and entered a degenerate hallucination loop (`bin/run zz/stop/last/really-stop -c 'true'`).
- **Resolution (P3):** Replaced `core-builder` in `c17a-ow` with live-proven `moonshotai/kimi-k3.1-pro` (`["Fireworks", "DeepInfra"]`), retaining 100% open-weight API execution and cross-family builder/verifier separation (`kimi-k3.1-pro` vs `deepseek-v4.1-flash-1017`), and blocked factory internal docs/reference tree/self-tests in `bin/run` `DENY_ALL` without affecting `stage-N/tests/`.
