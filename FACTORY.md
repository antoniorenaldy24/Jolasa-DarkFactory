# JOLASA Dark Factory — V1.3.4 (Topology D: 4-Seat Dual-Gate)

JOLASA Dark Factory is a deterministic, host-enforced, multi-agent software factory running over **BAND** with headless **OpenCode** workers driven by switchable multi-model profiles under `host/opencode/profiles/` (active default **`c17a-ow`**, 100% open-weight API: `moonshotai/kimi-k3.1-pro` on lead, builder & craft, `deepseek/deepseek-v4.1-flash-1017` on verifier; secondary profiles `c17b-hybrid` and `c15-apex`). Every seat pins `small_model` to its own model. V1.3.4 changes are recorded in `ADR-008-PARADIGM-S.md` and `ADR-009-MULTI-MODEL-PROFILES.md`.

It solves the core dark-factory failure modes simultaneously:
1. **Closed Black-Box Separation:** Spec-to-test derivation (`@gate-verifier`) executes strictly before implementation (`@core-builder`), preventing white-box coupling or test overfitting to held-back organizer traps.
2. **Zero-Drop Baton Protocol:** All state transitions, commit-provenance checks, private-index commits, outbox confirmation, and deterministic AUTO routing execute inside host Python (`bin/preturn-hook`, `bin/run`, `bin/turn`, `bin/outbox-hook`, `.githooks/*`) rather than model-side memory.
3. **Dual-Gate Quality Assurance:** Every work order passes an offline Functional Gate (`verification/gate.sh`) before a bounded independent Craft Gate (`@craft-reviewer` + optional 1-cycle `WO-POLISH` with automatic rollback to the last verified SHA if polish fails or stalls).

---

## Seat Topology (4 Autonomous Seats + Deterministic Host Orchestrator)

| Seat | Port | Ownership (Write) | Strict Blindness (Read Denied) | Primary Responsibility |
| :--- | :---: | :--- | :--- | :--- |
| **`@lead-architect`** | `4096` | `plan/stage-<n>/{ledger.md,wo.md}` | `verification/**`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Parse human dispatches (materialized as `plan/stage-<n>/dispatch.md`), pin `REQ-*` + `ASSUMPTION-UI-*` observables verbatim, slice WOs (`<=3 REQs/WO`), resolve escalations. Host handles AUTO transitions deterministically. |
| **`@core-builder`** | `4097` | `stage-<n>/**` | `verification/**`, `review/stage-*/receipts/**`, `review/stage-*/state.json`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Implement modular (`<300 LOC`) services under `stage-<n>/`, vendor dependencies via `bin/vendor-fetch`, verify locally via `bin/preflight` (`--network none`), pass SQLite concurrency & `SIGKILL` durability, submit `VERIFY`. |
| **`@gate-verifier`** | `4098` | `verification/stage-<n>/**`, `review/VERDICT.md` (`## DEFECTS` only) | `stage-*/**`, `verification/lib/**`, `verification/gate.sh`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Author cumulative `@pytest.mark.req` black-box tests (`base_url`, `http`, `page`, `run_cli`) strictly from `ledger.md`, execute `verification/gate.sh run`, report objective defects. |
| **`@craft-reviewer`** | `4099` | `review/stage-<n>/craft-review.md` (+ `bin/turn`-verified `release-check.json`) | `verification/**`, `host/**`, `/opt/darkfactory/**`, `/var/factory/**`, `../**`, `*.env*` | Release Reviewer: run `bin/run rel -- bin/release-check <N>` (isolated official harness, zero leakage, overshoot check), audit code/security/VLM JPEG previews (`review/stage-<n>/ui-preview*`) + `ui-audit.json`, approve or request 1 bounded `WO-POLISH` cycle. |

Ports are the `opencode serve` ports that `factory-ctl` assigns (`127.0.0.1` only). Each seat's mandate opens with `Harness: OpenCode`, `Model: <active profile seat model>` and `Effort: default` (kept in sync by `tools/profile_switch.py`).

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
   - Private index commits (`dfref.gitops`) with flock locking (`$DF_STATE/git.lock`), enforced by `.githooks/pre-commit` and `.githooks/commit-msg` (ownership, frozen prior stages, credential & build-dir bans, receipt digest checks, non-bypassable verdict frontmatter).
   - Receipts are SHA-256 digests, not signatures: the gate writes a master receipt to `$DF_STATE/receipts/` and a copy into `review/stage-<n>/receipts/`; the pre-commit hook accepts the copy only when it is byte-identical to the master. The receipt field `hmac` is reserved and always `null` (no key exists to leak).
   - Every `bin/turn commit` and `verification/gate.sh run` verifies SHA-256 parity across `bin/`, `.githooks/`, `mandates/`, `verification/gate.sh`, `verification/lib/`, and `FACTORY.md` against `/opt/darkfactory/manifest.sha256`.
3. **Cross-Stage Evolution (`Stage 1 -> Stage 4`) Without Regressions or Overshoot:**
   - Stage `N > 1` opens by deterministically copying `HEAD:stage-(N-1)/` via `factory-bot` (`stage-init`) and freezing `stage-(N-1)/` in `plan/frozen`.
   - Cumulative `CHANGED` REQ superseding (`_cumulative_changed_specs` + `df_req.py` `REQ-xx:stage`) automatically deselects superseded prior-stage tests while keeping `BASELINE` tests active across Stages 1–4.
   - `ORGANIZER_CHECK` Parity: HTTP checks run in the `df-proxy` network namespace (`http://127.0.0.1:8080` & `localhost:8080` inside `df-runner:v1` with `curl`, `wget`, `jq`); CLI checks work on both shell-equipped and `FROM scratch` static images via rootfs projection into `--network none` `df-runner:v1`.
   - Mutation Smoke catches tautological or vacuous tests before code ships. Through `df-faultproxy` (HTTP) or `df-execd` (CLI): `M1` flips the outcome (2xx becomes 500, any other status 200; CLI exit 0 becomes 1 and back), `M2` perturbs one response value (one JSON scalar, one visible HTML text node, or one character of the first CLI output line), `M3` drops data (one JSON key, the last list element, the HTML body, or the last output line).
4. **Adapter Cost & Reliability Controls (`bin/lib/dfturn/adapter.py`):**
   - `DF_MAX_STEPS_PER_TURN = 60` and cumulative `DF_MAX_SESSION_STEPS = 90` trigger clean session rotation with live `git status --short` worktree handoff, eliminating quadratic `O(N^2)` prompt-cache cost growth.
   - `bin/outbox-hook` + `startup_sweep` + exponential backoff (`1s, 2s, 4s`) on transient BAND HTTP 5xx responses ensure zero lost batons.
5. **Reproducible Host Operations (`host/` → `/opt/darkfactory`, `tools/export_evidence.py`):**
   - `host/` holds the reviewed templates; `host/install.sh` installs them (backup first, manifest from `HEAD`, never touching `seats.env`).
   - `/opt/darkfactory/factory-ctl doctor --skip-seats` validates freeze checksums, manifest checksums, `lint12` invariants and mandate headers, the ADR-009 multi-model profile rules (`profile.json` + per-seat `opencode-*.json`, pinned `small_model`, no `:exacto`, F3/F4 isolation), drift against `host/`, pre-pulled base images & digests, and Docker sidecars, without opening `seats.env`.
   - `python3 tools/export_evidence.py --repo .` generates `EVIDENCE-SCORECARD.md` from committed plans, receipts, mutation smoke results, `375px` UI audits, and optional `room.json` telemetry.
   - `python3 tools/submission_check.py <repo> --check <package> <track>` runs the organizers' own `harness check` on the repo plus our stricter offline scans before a submission.
   - `python3 tools/export_usage.py <workspace> --out <repo>/usage.json` exports read-only OpenCode SQLite token telemetry into the official `usage.json` schema.
6. **Eligibility Firewall (V1.3.4, ADR-008):**
   - Credential scan: seat commits are refused when a staged text file matches the organizers' credential patterns (strictest of the published variants); `bin/turn` and the gate write only redacted text and JSON with `=` escaped; `bin/run` redacts command output, because the room log carries every tool result.
   - No `plan/stage-<n>/gate.env`: the gate and `bin/preflight` read `INTERFACE`, `HEALTH` and `ORGANIZER_CHECK` from the ledger.
   - `bin/run` denies `/opt/darkfactory`, `seats.env`, OpenCode's auth store, `/proc/*/environ`, configured `kickoff_roots`, cross-seat `/tmp/df-*`, and the seat OpenCode ports to every seat, isolates each seat's `TMPDIR` to `/tmp/df-<seat>`, denies `core-builder` access to `review/` receipts and `review/stage-*/state.json` (while `review/VERDICT.md` frontmatter strips `failing_ids` and `failing_tests_by_req`), and hands commands an allowlisted environment without `BAND_*`, `OPENCODE_*` or credential-named variables. The BAND adapter marks itself non-dumpable. The gate-verifier cannot read the gate's own code (`verification/lib/`, `verification/gate.sh`).
7. **Spec to Ledger at Scale (V1.3.4, ADR-008):**
   - Dispatch: the human posts the spec, or the single line `SPEC_FILE: <absolute path>` for specs over the BAND paste limit (5,000 characters). bin/turn reads the file from `kickoff_roots` (`/opt/darkfactory/config.json`) and writes it byte for byte to `plan/stage-<n>/dispatch.md`; a refused path opens no stage. `tools/spec_file_check.py <path>` runs the same check before posting.
   - The DISPATCH task inlines a spec only when all of it fits; otherwise it gives a read plan of line ranges (≤140 lines, starting at headings) that covers every line.
   - Ledger lineage: `CHANGED`, `REMOVED` and `BASELINE` rows reuse a prior-stage REQ id, `NEW` rows take an unused one, and prior REQs the dispatch does not mention are appended as `BASELINE` by bin/turn. A `REMOVED` REQ leaves the regression scope (its earlier tests are deselected like a `CHANGED` one's).
   - Recovery: receipts record which REQs' tests failed and from which stage; the lead's ESCALATE task shows that map with the usual fix; a child WO that fails exactly like its parent escalates at once; `--retest` is refused for tests that did not fail or that sit in an earlier stage; a Clarify that turns a prior REQ `CHANGED` attaches it to the child WO.
   - WRITE_TESTS states the exact runner fixtures; tests with `wait_for_function` or undefined names are refused at commit.
   - UI previews are viewport JPEGs (`ui-preview.jpg` 1280×800, `ui-preview-mobile.jpg` 375×812, ≤1 MiB each).


## V1.3.4 Batch 2 Upgrades (A9 Complete Handoffs & A6 Release Reviewer)

- **Complete WO-Scoped Handoffs (`bin/lib/dfturn/handoff.py` + `adapter.py`):** Every protocol baton (`WRITE_TESTS`, `BUILD`, `REPAIR`, `VERIFY`, `ESCALATE`, `CRAFT_REVIEW`, `CRAFT_POLISH`, `CRAFT_APPROVED`, `STAGE_DONE`) carries a deterministic `== HANDOFF ... ==` section built strictly from the git commit tree (identical across live commits and `REPLAY`), sanitized via `secretscan.redact(..., config=True)`, `@`→`＠`, header-key escaping, and a 24,000-char cap. `ToolCallRecorder` substitutes verbatim `slot["message"]` from the outbox after header/mention verification so `bin/run`'s 3,900-char stdout cap never truncates BAND handoffs.
- **Seat #4 Release Reviewer (`bin/release-check` + `hookcheck.py` + `mandates/craft-reviewer.md`):** `@craft-reviewer` executes `bin/run rel -- bin/release-check <N>` (official `harness run --mode isolated` when kickoff package, Python 3.12+ with `httpx`, and `df-harness-runner` are present; graceful `UNAVAILABLE` otherwise). Stage `N+1` probe artifacts are deleted immediately, raw harness output is never echoed, orphaned `df-svc-*`/`df-run-*`/`df-harness/*` Docker resources are cleaned on exit/SIGINT/SIGTERM, and byte-identical receipts are persisted at `$DF_STATE/receipts/<N>-release-check.json` and `review/stage-<N>/release-check.json`.
