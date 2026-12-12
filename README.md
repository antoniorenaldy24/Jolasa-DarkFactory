# JOLASA Dark Factory — V1.3.4

Autonomous 4-seat Dark Factory (**Topology D: Dual-Gate**, multi-model open-weight profile **`c17a-ow`**: Kimi K3.1 Pro + MiMo-v2.6-Pro + DeepSeek V4.1 Flash) engineered for deterministic black-box verification, multi-stage software evolution (`Stage 1 -> Stage 4`), and auditable engineering craft.

See [FACTORY.md](FACTORY.md) for the full architecture blueprint, seat ownership matrix, security isolation model, and Dual-Gate workflow. [ADR-008](ADR-008-PARADIGM-S.md) and [ADR-009](ADR-009-MULTI-MODEL-PROFILES.md) record the V1.3.4 changes (Paradigm S L0/L1, multi-model profiles, and Batch 1 security/correctness hardening).

## V1.3.4 (ADR-008)

- **Eligibility firewall (L0):** every mandate opens with `Harness:` / `Model:` / `Effort:` lines and names no endpoint-shaped token, so the organizers' `harness check` reports no gate 1 or gate 4 problem; one FREEZE reopen (24 hashes).
- **Multi-model profiles, complete handoffs & Release Reviewer (ADR-009 / A9 / A6):** switchable seat profiles under `host/opencode/profiles/` (`c17a-ow` active default, `c17b-hybrid`, `c15-apex`); deterministic commit-tree `== HANDOFF ==` sections delivered verbatim to BAND (`handoff.py` + `ToolCallRecorder`); craft-only `bin/release-check` running the official isolated harness with overshoot hygiene and separate byte-identical `release-check.json` receipts.
- **Spec to ledger at scale (L1):** a dispatch may be the single line `SPEC_FILE: <path>` (bin/turn copies the file from `kickoff_roots` byte for byte to `plan/stage-<n>/dispatch.md`; check it first with `tools/spec_file_check.py <path>`); long specs get a read plan instead of a truncated inline copy; REQ ids keep their lineage across stages (`NEW`/`CHANGED`/`REMOVED`/`BASELINE`, omitted prior REQs carried forward by bin/turn); receipts and ESCALATE tasks carry a failing-tests map per REQ; previews are viewport JPEGs. Details in ADR-008 §4.

## Key Capabilities (V1.3.3)

- **Topology D 4-Seat Dual-Gate Orchestration:** `@lead-architect`, `@gate-verifier`, `@core-builder`, and `@craft-reviewer` coordinated by deterministic host hooks (`bin/preturn-hook`, `bin/turn`, `bin/outbox-hook`, `bin/run`, `.githooks/*`) with zero-drop baton accounting.
- **Offline Multi-Layer Gate (`verification/gate.sh`):** Diff audit + anti-gaming/repro-hardcoding guards -> static external-URL scan -> offline (`--network none`) Docker build & Phase A readiness -> isolated (`--internal`) cumulative pytest suite (`df_req`) + verbatim `ORGANIZER_CHECK` (`curl`/`wget`/`jq` HTTP `localhost` + `FROM scratch` CLI) -> parallel `M1`/`M2`/`M3` mutation smoke -> Playwright `375px` UI/CSP/nosniff audit.
- **Multi-Stage `CHANGED` & Craft Safety:** Cumulative `REQ-xx:stage` superseding across Stages 1–4, `clarified_reqs` separation on `--retest`/`WEAK_TESTS`, `32 KB` dispatch materialization (`plan/stage-<n>/dispatch.md`), `ASSUMPTION-UI` observable pinning, and automatic `last_accepted_sha` git rollback if optional `WO-POLISH` fails or stalls.
- **Strict Read/Tool Isolation & Real-Track Scale Control (V1.3.5):** Closed `external_directory`, disabled `glob`/`grep` path-bypass vectors, `PYTHONDONTWRITEBYTECODE=1`, `ThreadingHTTPServer.request_queue_size = 128`, active `c17a-ow` P3 routing (`Fireworks`/`DeepInfra`/`Cohere`), build-time network parity (`DF_ALLOW_BUILD_NET=1` with airgapped runtime), `df_restart()` SIGKILL durability gate, `<=6 REQs/WO`, raised step budgets (`60`/`90`), and read-only OpenCode `usage.json` export (`tools/export_usage.py`).

## Repository Layout

| Path | Contents |
| :--- | :--- |
| `FACTORY.md` | Authoritative Topology D 4-seat architecture, invariants, and gate specification |
| `mandates/` | Frozen seat mandates (`lead-architect.md`, `core-builder.md`, `gate-verifier.md`, `craft-reviewer.md`; V1.3.4 text under ADR-008/ADR-009) |
| `bin/` | Host control plane (`run`, `turn`, `preturn-hook`, `outbox-hook`, `preflight`, `vendor-fetch`, `release-check`, `lib/dfturn/`, `lib/dfref/`, `lib/airgap.sh`) |
| `verification/` | Gate harness (`gate.sh`, `lib/gate_core.py`, `lib/df_req.py`, `lib/faultproxy/`, `lib/execd/`, `lib/runner/`) |
| `.githooks/` | Mandatory `pre-commit` and `commit-msg` hooks enforcing seat ownership, frozen stages, and protocol headers |
| `tools/` | `lint12.py` (mandate invariants), `mandate_vocab.py` (offline gate-4 vocabulary scan), `profile_lib.py` / `profile_switch.py` (ADR-009 multi-model profiles), `gen_manifest.py` (host manifest from git), `export_evidence.py` (audit scorecard generator) |
| `host/` | Templates for `/opt/darkfactory` (OpenCode seat configs, `factory-ctl`, `config.json`, `seats.env.example`) and `install.sh`; see [host/README.md](host/README.md) |
| `tests/` & `ref/tests/` | Conformance (99 frozen tests) + orchestration, security, Docker gate, and Topology D regression suites |
| `FREEZE.md`, `STAGE2-INFRASTRUCTURE-CONTRACT.md`, `ref/` | Frozen V1.2.2 baseline specification & conformance kit, reopened once by ADR-008 (`24/24` SHA-256 verified) |

## Local Verification & Evidence Export

```bash
# 1. Verify frozen conformance artifacts (24/24 OK)
sed -n '/^```$/,/^```$/p' FREEZE.md | grep -v '```' | sha256sum -c

# 2. Verify mandate structural invariants (PASS x4) and the offline gate-4 scan (0 findings)
python3 tools/lint12.py mandates/
python3 tools/mandate_vocab.py --kickoff <kickoff package>

# 3. Verify offline host readiness & manifest integrity (--skip-seats: seats.env is not opened)
/opt/darkfactory/factory-ctl doctor --skip-seats .

# 4. Run full test suite (unit + conformance + live Docker gate)
pytest -q ref/tests tests/ --ignore=tests/test_gate_docker.py
pytest -q tests/test_gate_docker.py

# 5. Generate evidence scorecard from completed stages (and optional room.json)
python3 tools/export_evidence.py --repo . --output EVIDENCE-SCORECARD.md
```
