# JOLASA Dark Factory — V1.3.3 (Topology D: 4-Seat Dual-Gate)

JOLASA Dark Factory is a deterministic, host-enforced, multi-agent software factory running over **BAND** with headless **OpenCode** workers powered by a single open-weight `<= 32B` model (`qwen/qwen3.8-27b`, Apache-2.0, routed via `Near AI` / `Chutes` FP8 with per-seat output caps and cumulative session-step rotation).

It solves the core dark-factory failure modes simultaneously:
1. **Closed Black-Box Separation:** Spec-to-test derivation (`@gate-verifier`) executes strictly before implementation (`@core-builder`), preventing white-box coupling or test overfitting to held-back organizer traps.
2. **Zero-Drop Baton Protocol:** All state transitions, commit-provenance checks, private-index commits, outbox confirmation, and deterministic AUTO routing execute inside host Python (`bin/preturn-hook`, `bin/run`, `bin/turn`, `bin/outbox-hook`, `.githooks/*`) rather than model-side memory.
3. **Dual-Gate Quality Assurance:** Every work order passes an offline Functional Gate (`verification/gate.sh`) before a bounded independent Craft Gate (`@craft-reviewer` + optional 1-cycle `WO-POLISH` with automatic rollback to the last verified SHA if polish fails or stalls).

---

## Seat Topology (4 Autonomous Seats + Deterministic Host Orchestrator)

| Seat | Port | Ownership (Write) | Strict Blindness (Read Denied) | Primary Responsibility |
| :--- | :---: | :--- | :--- | :--- |
| **`@lead-architect`** | `4096` | `plan/stage-<n>/{ledger.md,wo.md}` | `verification/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Parse human dispatches (up to 32 KB `plan/stage-<n>/dispatch.md`), pin `REQ-*` + `ASSUMPTION-UI-*` observables verbatim, slice WOs (`<=3 REQs/WO`), resolve escalations. Host handles AUTO transitions deterministically. |
| **`@gate-verifier`** | `4097` | `verification/stage-<n>/**`, `review/VERDICT.md` (`## DEFECTS` only) | `stage-*/**`, `verification/lib/**`, `verification/gate.sh`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Author cumulative `@pytest.mark.req` black-box tests (`base_url`, `http`, `page`, `run_cli`) strictly from `ledger.md`, execute `verification/gate.sh run`, report objective defects. |
| **`@core-builder`** | `4098` | `stage-<n>/**` | `verification/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Implement modular (`<300 LOC`) services under `stage-<n>/`, vendor dependencies via `bin/vendor-fetch`, verify locally via `bin/preflight` (`--network none`), pass SQLite concurrency & `SIGKILL` durability, submit `VERIFY`. |
| **`@craft-reviewer`** | `4099` | `review/stage-<n>/craft-review.md` | `verification/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Audit post-ACCEPT code modularity, security headers, `375px` mobile Playwright screenshot (`review/stage-<n>/ui-preview.png`) + `ui-audit.json`, and approve or request 1 bounded `WO-POLISH` cycle. |

### Execution Flow (Dual-Gate State Machine)

```text
@human Dispatch ─▶ @lead-architect (DISPATCH: ledger.md + wo.md + dispatch.md)
                         │ AUTO [WRITE_TESTS]
                         ▼
                   @gate-verifier (black-box test_*.py; AST + strengthen-only + coverage guards)
                         │ AUTO [TESTS_READY -> BUILD WO-01]
                         ▼
                   @core-builder (stage-<n>/ + bin/vendor-fetch + bin/preflight -> VERIFY)
                         │
                         ▼
                   @gate-verifier (verification/gate.sh: diff_audit ─▶ static_scan ─▶ airgap build/boot ─▶ df-runner pytest + ORGANIZER_CHECK ─▶ M1/M2/M3 mutants ─▶ 375px UI audit)
                      ├── REJECT ─▶ @core-builder (REPAIR, up to 3 attempts; auto ESCALATE on cap/sig)
                      └── ACCEPT ─▶ AUTO next WO ─▶ all WOs ACCEPTED ─▶ @craft-reviewer (CRAFT_REVIEW)
                                                                          ├── CRAFT_APPROVED ─▶ AUTO STAGE_DONE + freeze stage-<n>/
                                                                          └── CRAFT_POLISH (max 1 cycle: WO-POLISH)
                                                                                 ├── gate ACCEPT ─▶ STAGE_DONE
                                                                                 └── any failure/stall ─▶ AUTO git rollback to last_accepted_sha ─▶ STAGE_DONE
```

---

## Deterministic Host Enforcement & Security Invariants

1. **Runtime Bytecode & Tool Sandboxing (`/opt/darkfactory/opencode-*.json` + `bin/run`):**
   - `external_directory` defaults to `"deny"` (with `"/tmp/**": "allow"`), `"glob": "deny"`, `"grep": "deny"`, `"../**": "deny"`, and `"*.env*"` read-denied so no seat can inspect host secrets, sibling worktrees, or `/var/factory/logs/gate/*`.
   - `bin/run` enforces per-seat command filters (`DENY_ALL` & `DENY_SEAT`), prevents `stage-*` reads from `@gate-verifier`, blocks `verification` inspection from `@core-builder` / `@lead-architect` / `@craft-reviewer`, runs with `PYTHONDONTWRITEBYTECODE=1`, and auto-reaps background/timeout process groups via `dfref.procs`.
2. **Git Hooks & Manifest Attestation (`.githooks/` + `/opt/darkfactory/manifest.sha256`):**
   - Private index commits (`dfref.gitops`) with flock locking (`$DF_STATE/git.lock`), enforced by `.githooks/pre-commit` and `.githooks/commit-msg` (ownership, frozen prior stages, credential & build-dir bans, receipt HMAC/digest checks, non-bypassable verdict frontmatter).
   - Every `bin/turn commit` and `verification/gate.sh run` verifies SHA-256 parity across `bin/`, `.githooks/`, `mandates/`, `verification/gate.sh`, `verification/lib/`, and `FACTORY.md` against `/opt/darkfactory/manifest.sha256`.
3. **Cross-Stage Evolution (`Stage 1 -> Stage 4`) Without Regressions or Overshoot:**
   - Stage `N > 1` opens by deterministically copying `HEAD:stage-(N-1)/` via `factory-bot` (`stage-init`) and freezing `stage-(N-1)/` in `plan/frozen`.
   - Cumulative `CHANGED` REQ superseding (`_cumulative_changed_specs` + `df_req.py` `REQ-xx:stage`) automatically deselects superseded prior-stage tests while keeping `BASELINE` tests active across Stages 1–4.
   - `ORGANIZER_CHECK` Parity: HTTP checks run in the `df-proxy` network namespace (`http://127.0.0.1:8080` & `localhost:8080` inside `df-runner:v1` with `curl`, `wget`, `jq`); CLI checks work on both shell-equipped and `FROM scratch` static images via rootfs projection into `--network none` `df-runner:v1`.
   - Mutation Smoke (`M1` status flip, `M2` route break, `M3` empty payload / CLI non-zero or empty stdout) catches tautological or vacuous tests before code ever ships.
4. **Adapter Cost & Reliability Controls (`bin/lib/dfturn/adapter.py`):**
   - `DF_MAX_STEPS_PER_TURN = 28` and cumulative `DF_MAX_SESSION_STEPS = 42` trigger clean session rotation with live `git status --short` worktree handoff, eliminating quadratic `O(N^2)` prompt-cache cost growth.
   - `bin/outbox-hook` + `startup_sweep` + exponential backoff (`1s, 2s, 4s`) on transient BAND HTTP 5xx responses ensure zero lost batons.
5. **Reproducible Host Operations (`/opt/darkfactory/factory-ctl` & `tools/export_evidence.py`):**
   - `/opt/darkfactory/factory-ctl doctor` validates freeze checksums, manifest checksums, `lint12` invariants, pre-pulled base images & digests, Docker sidecars, and per-seat configs.
   - `python3 tools/export_evidence.py --repo .` generates `EVIDENCE-SCORECARD.md` from committed plans, receipts, mutation smoke results, `375px` UI audits, and optional `room.json` telemetry.
