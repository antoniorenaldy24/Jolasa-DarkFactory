# JOLASA Dark Factory — Exposure Track Submission (Stages 1–4)

**Team:** Jolasa  
**Track:** `exposure` (Starfield Buildathon / Dark Factory Hackathon 2026)  
**Factory Release:** V1.3.7 (`Topology D: 4-Seat Dual-Gate`, 100% open-weight profile `c17c-ow`)  
**Result:** **4/4 stages completed autonomously** from a single human `SPEC_FILE` dispatch in BAND (`room.json`, 15,840 events, 1 human message) — all four folders (`stage-1/`..`stage-4/`) pass `harness check` (`rc=0`) and `harness run --track exposure --all --mode isolated` (`share=1.0`, `overshoot=null`).

---

## How to Read & Verify This Repository

| Path | Description |
| :--- | :--- |
| [`FACTORY.md`](FACTORY.md) | Complete factory blueprint: 4-seat ownership, host control plane, Dual-Gate verification, measured time/spend, bad results caught, and stand-up guide |
| [`mandates/`](mandates/) | Generic, task-agnostic seat mandates (`lead-architect.md`, `core-builder.md`, `gate-verifier.md`, `craft-reviewer.md`) with `Harness:` and `Model:` headers |
| [`room.json`](room.json) | Unmodified full BAND session export (`Final`, 15,840 events: 1 human dispatch, 15,835 agent events across all 4 seats) |
| [`usage.json`](usage.json) | Read-only OpenCode SQLite token & spend telemetry (`tools/export_usage.py`) across 269 sessions (4,963 LLM turns, `$41.69` total open-weight spend) |
| `stage-1/` .. `stage-4/` | Cumulative, self-contained buildable Exposure services (each with `Dockerfile`, `RUN.md`, modular source `<300 LOC/file`, unit tests, and `bench/`) |
| `plan/` & `review/` | Host-recorded stage plans, work-order ledgers, official `release-check.json` receipts, craft reviews, and desktop/mobile UI previews |
| `bin/`, `host/`, `verification/`, `.githooks/` | Deterministic host control plane, offline Docker/SLA/mutation/UI gate, and seat isolation scripts |

### Quick Offline & Isolated Verification

Run from the official `starfield-buildathon-2026` kickoff checkout against a fresh clone of this repository:

```sh
# 1. Offline eligibility & hygiene gates (Gates 1, 2, and mandate/credential Gate 4)
python -m harness check /path/to/Jolasa-DarkFactory --track exposure

# 2. Full judge-mode isolated build, upgrade-transfer, functional, and overshoot check (Stages 1-4)
python -m harness run --track exposure --repo /path/to/Jolasa-DarkFactory --all --mode isolated
```

---

## Verified 4-Stage Summary

| Stage | Official `--mode isolated` | `claimed_stage` / `share` | Overshoot | Full-Scale 90d×200-Dep Score* | Craft Review |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | `PASS` (`8/8`) | `1` / `1.0` | `null` (S2 fail) | **42.1 / 100** (`0` broken, `0` late, `≤0.15s`) | `APPROVED` (post-polish) |
| **2** | `PASS` (`8/8`, `12/12`) | `2` / `1.0` | `null` (S3 fail) | **57.0 / 100** (`0` broken, `0` late, `≤0.15s`) | `APPROVED` |
| **3** | `PASS` (`8/8`, `12/12`, `6/6`) | `3` / `1.0` | `null` (S4 fail) | `0.0 / 100` (`POST /plans > 1s` on 200-dep peak day) | `APPROVED` |
| **4** | `PASS` (`8/8`, `12/12`, `6/6`, `6/6`) | `4` / `1.0` | `null` | `0.0 / 100` (`POST /plans > 1s` on 200-dep peak day) | `APPROVED` (post-polish) |

*Full-scale unseen-seed evaluation (`world_1..4`, 90 days × 200 deployments across all official profiles) — see [`FACTORY.md`](FACTORY.md#v137-production-run-exposure-track-stages-14) for full measurements, cost breakdown (`$41.69` across 100% open-weight models), bad results caught autonomously by the factory, and the post-run Stage 3–4 optimizer time-budget post-mortem.*

---

## Seat Roster & Open-Weight Profile (`c17c-ow`)

| Seat | Harness | Model (OpenRouter Open-Weight API) | Ownership |
| :--- | :--- | :--- | :--- |
| `@lead-architect` | OpenCode | `moonshotai/kimi-k3.1-pro` | Requirements ledger, micro-sliced WOs, escalation arbitration |
| `@gate-verifier` | OpenCode | `deepseek/deepseek-v4.1-flash-1214` | Black-box tests before code (`verification/stage-N/`), independent verdicts |
| `@core-builder` | OpenCode | `moonshotai/kimi-k3.1-pro` | Implementation, `Dockerfile`, `RUN.md`, score optimization (`stage-N/`) |
| `@craft-reviewer` | OpenCode | `moonshotai/kimi-k3.1-pro` | White-box security/UX/code audit, official `bin/release-check`, optional polish |
