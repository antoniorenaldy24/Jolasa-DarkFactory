# JOLASA Dark Factory — V1.3.3

Autonomous 4-seat Dark Factory (**Topology D: Dual-Gate**, open-weight `<= 32B` `qwen/qwen3.8-27b`) engineered for deterministic black-box verification, multi-stage software evolution (`Stage 1 -> Stage 4`), and auditable engineering craft.

See [FACTORY.md](FACTORY.md) for the full architecture blueprint, seat ownership matrix, security isolation model, and Dual-Gate workflow.

## Key Capabilities (V1.3.3)

- **Topology D 4-Seat Dual-Gate Orchestration:** `@lead-architect`, `@gate-verifier`, `@core-builder`, and `@craft-reviewer` coordinated by deterministic host hooks (`bin/preturn-hook`, `bin/turn`, `bin/outbox-hook`, `bin/run`, `.githooks/*`) with zero-drop baton accounting.
- **Offline Multi-Layer Gate (`verification/gate.sh`):** Diff audit + anti-gaming/repro-hardcoding guards -> static external-URL scan -> offline (`--network none`) Docker build & Phase A readiness -> isolated (`--internal`) cumulative pytest suite (`df_req`) + verbatim `ORGANIZER_CHECK` (`curl`/`wget`/`jq` HTTP `localhost` + `FROM scratch` CLI) -> parallel `M1`/`M2`/`M3` mutation smoke -> Playwright `375px` UI/CSP/nosniff audit.
- **Multi-Stage `CHANGED` & Craft Safety:** Cumulative `REQ-xx:stage` superseding across Stages 1–4, `clarified_reqs` separation on `--retest`/`WEAK_TESTS`, `32 KB` dispatch materialization (`plan/stage-<n>/dispatch.md`), `ASSUMPTION-UI` observable pinning, and automatic `last_accepted_sha` git rollback if optional `WO-POLISH` fails or stalls.
- **Strict Read/Tool Isolation & Low-Cost Session Control:** Closed `external_directory`, disabled `glob`/`grep` path-bypass vectors, `PYTHONDONTWRITEBYTECODE=1`, `ThreadingHTTPServer.request_queue_size = 128`, `Near AI` -> `Chutes` FP8 routing, per-seat output caps, and cumulative session rotation (`DF_MAX_SESSION_STEPS=42`).

## Repository Layout

| Path | Contents |
| :--- | :--- |
| `FACTORY.md` | Authoritative Topology D 4-seat architecture, invariants, and gate specification |
| `mandates/` | Frozen seat mandates (`lead-architect.md`, `core-builder.md`, `gate-verifier.md`) + `craft-reviewer.md` |
| `bin/` | Host control plane (`run`, `turn`, `preturn-hook`, `outbox-hook`, `preflight`, `vendor-fetch`, `lib/dfturn/`, `lib/dfref/`, `lib/airgap.sh`) |
| `verification/` | Gate harness (`gate.sh`, `lib/gate_core.py`, `lib/df_req.py`, `lib/faultproxy/`, `lib/execd/`, `lib/runner/`) |
| `.githooks/` | Mandatory `pre-commit` and `commit-msg` hooks enforcing seat ownership, frozen stages, and protocol headers |
| `tools/` | `lint12.py` (mandate invariants), `export_evidence.py` (audit scorecard generator) |
| `tests/` & `ref/tests/` | Conformance (99 frozen tests) + orchestration, security, Docker gate, and Topology D regression suites |
| `FREEZE.md`, `STAGE2-INFRASTRUCTURE-CONTRACT.md`, `ref/` | Frozen V1.2.2 baseline specification & conformance kit (`23/23` SHA-256 verified) |

## Local Verification & Evidence Export

```bash
# 1. Verify frozen V1.2.2 conformance artifacts (23/23 OK)
sed -n '/^```$/,/^```$/p' FREEZE.md | grep -v '```' | sha256sum -c

# 2. Verify mandate structural invariants (PASS x3)
python3 tools/lint12.py mandates/

# 3. Verify offline host readiness & manifest integrity
/opt/darkfactory/factory-ctl doctor .

# 4. Run full test suite (unit + conformance + live Docker gate)
pytest -q ref/tests tests/ --ignore=tests/test_gate_docker.py
pytest -q tests/test_gate_docker.py

# 5. Generate evidence scorecard from completed stages (and optional room.json)
python3 tools/export_evidence.py --repo . --output EVIDENCE-SCORECARD.md
```
