# JOLASA Dark Factory — V1.2.2

Autonomous 3-seat coding factory running on BAND with headless OpenCode workers and deterministic host enforcement (`STAGE2-INFRASTRUCTURE-CONTRACT.md`, frozen V1.2.2).

## Seats
- `@lead-architect`: parses human dispatches, maintains `plan/stage-<n>/{ledger.md,wo.md}`, and handles escalated/blocked plan fixes.
- `@core-builder`: implements services under `stage-<n>/`, runs `bin/vendor-fetch` and `bin/preflight`, and submits verified candidates.
- `@gate-verifier`: authors black-box tests under `verification/stage-<n>/`, runs `verification/gate.sh run`, and records `review/VERDICT.md` defects.

## Enforcement Invariants
- All state transitions, baton parsing, private-index commits, and AUTO transitions flow through `bin/run` -> `bin/turn`.
- `.githooks/pre-commit` and `.githooks/commit-msg` enforce per-seat path ownership, frozen stages, credential/build-output bans, verdict frontmatter fidelity, and event commit subjects.
- Out-of-repo state lives in `$DF_STATE` (default `/var/factory`); read-only policy and manifest live in `/opt/darkfactory/`.
- Verification runs offline (`--network none` build + Phase A boot, `--internal` Phase B + fresh-container mutation smoke via `df-faultproxy` / `df-execd`).
