# ADR-007: JOLASA Dark Factory V1.3 — Topology D (4-Seat Dual-Gate) & Unconditional Win Bar

**Status:** ACCEPTED & IMPLEMENTED (8 Desember 2026)  
**Target Event:** Starfield Labs & BAND Dark Factory Hackathon (14–21 Desember 2026)  
**Prize Objective:** Double-Win — **Starfield Labs Small-Model Awards (`$2,000`) + BAND Overall Awards (`$1,500`)**  
**Model Strategy:** Primary anchor **`qwen/qwen3.8-27b`** (`27B Dense`, Apache 2.0, `<=32B` compliant under both total-weight and active-parameter interpretations). Once Option B (`27B` 4-seat) reaches **100% pass across 4-stage stress rehearsals**, explore Option A (`9B` ultra-small stretch).

---

## 1. Strategic Context & Quality Manifesto (Read This First in Any Future Session / Account)

> **User Mandate:** Do NOT settle for "passes tests" or "bare-minimum compliance." Assume the top 5–10 hackathon teams ALL pass 100% of stages using the exact same small model (`qwen/qwen3.8-27b`). JOLASA must win the **tie-break decisively across ALL THREE official rubric pillars**:
> 1. **Stages passed:** 100% pass across Stage 1–4 complex apps under offline clean containers (`--network none`), zero human steering, zero regressions.
> 2. **App quality:** Ship genuinely usable, interactive, responsive, defensive, modular applications — NEVER dead read-only HTML toys that merely scrape past unit assertions.
> 3. **Agent collaboration:** Make the factory's separation of concerns, verification rigor, and mutual cross-checking *visibly unmistakable* inside the BAND room export (`room.json`) and <=5-minute demo video.

### Why V1.2.2 (3-Seat Serial) Alone Was Insufficient for Rank #1
An isolated clean-slate audit of V1.2.2 + the live `stage-2/app.py` produced on `qwen/qwen3.8-27b` (`CP-6.2`: 30/30 tests passed, 0 repairs, `$0.3098`) exposed three tie-break vulnerabilities:
1. **Dead UI & Defensive Gaps (`App quality`):** Because no seat reviewed code/UX quality, the builder produced a static read-only `<ul><li>` HTML page with no interactive controls, whitespace-only titles accepted, unbounded request body reads, missing `SIGTERM` shutdown, and monolithic single-file layout.
2. **Invisible Engineering in BAND (`Agent collaboration`):** Clean runs posted 1-line boilerplate headers (`"Gate ACCEPT -> ACCEPTED"`) while hiding `30/30 tests`, `M1/M2/M3 mutants killed`, Playwright zero-CDN checks, assumptions, and diffs.
3. **Six Hidden Stage 3–4 Harness Landmines:** Unbootable `postgres`/`redis` entries in `base-images.txt`; `static_scan` false-failing on `example.com` and Python docstrings; `df-faultproxy` HTML M2/M3 mutating `<meta>`/`</html>` and blocking SSE/WebSocket; narrow `DISPATCH_INLINE_MAX` (`2200`) & `DF_MAX_STEPS_PER_TURN` (`22`); slow `--no-cache` double builds in `preflight`; and Alpine musl `--only-binary=:all:` failures in `bin/vendor-fetch`.

---

## 2. Architectural Decision: Topology D (4-Seat Dual-Gate)

We upgrade the runtime from 3 seats to **4 seats** while keeping the 23 frozen V1.2.2 baseline files in `FREEZE.md` (`mandates/{lead-architect,core-builder,gate-verifier}.md`, `STAGE2-INFRASTRUCTURE-CONTRACT.md`, `ref/**`) **100% untouched**:

```mermaid
flowchart LR
    H["Human Dispatch"] -->|"DISPATCH"| LA["@lead-architect"]
    LA -->|"WRITE_TESTS"| GV["@gate-verifier"]
    GV -->|"TESTS_READY"| LA1["@lead-architect (AUTO)"]
    LA1 -->|"BUILD WO-01..W"| CB["@core-builder"]
    CB -->|"VERIFY"| GV2["@gate-verifier (gate.sh + UI Audit)"]
    GV2 -->|"REPAIR (if fail)"| CB
    GV2 -->|"ACCEPTED (final WO)"| LA2["@lead-architect (AUTO -> CRAFT_REVIEW)"]
    LA2 -->|"CRAFT_REVIEW (1x/stage)"| CR["@craft-reviewer (4th Seat)"]
    CR -->|"CRAFT_APPROVED"| DONE["@lead-architect (AUTO -> STAGE_DONE + freeze)"]
    CR -->|"CRAFT_POLISH (max 1x/stage)"| LA3["@lead-architect (AUTO -> BUILD WO-POLISH)"]
    LA3 -->|"BUILD WO-POLISH"| CB
    CB -->|"VERIFY WO-POLISH"| GV2
    GV2 -->|"ACCEPTED (WO-POLISH)"| DONE
```

### Non-Negotiable Safety & Liveness Invariants
1. **Monotonic Functional Safety:** `@craft-reviewer` runs **only after** 100% of functional stage WOs pass `verification/gate.sh run` (with `M1/M2/M3` mutation smoke and `ORGANIZER_CHECK` green).
2. **Strict 1-Cycle Polish Cap:** At most **one** `WO-POLISH` cycle per stage (`craft_review` state machine: `PENDING -> IN_REVIEW -> POLISH_IN_PROGRESS -> APPROVED`). Any polish edit by `@core-builder` MUST pass `bin/preflight` and full `verification/gate.sh run` (zero-regression guarantee).
3. **Zero-Deadlock Emergency Fallback:** If `@craft-reviewer` abandons a turn past its reinject cap, `bin/turn emergency` emits `CRAFT_APPROVED (REASON: NO_PROGRESS)` so a reviewer glitch can **never** block a stage that already passed all functional gates.
4. **Hook-Enforced Read-Only Review:** `.githooks/pre-commit` restricts `craft-reviewer` strictly to writing `review/stage-<n>/craft-review.md` (cannot edit service code, tests, plan, receipts, or verdicts).
5. **Backward Compatibility:** Controlled by `/opt/darkfactory/config.json` (`"craft_review_enabled": true`) or `DF_CRAFT_REVIEW=1|0`. All V1.2.2 3-seat unit/conformance tests stay 100% green untouched.

---

## 3. Core Upgrades Bundled in V1.3

1. **4th Seat `@craft-reviewer`** (`mandates/craft-reviewer.md`, `paths.py`, `hookcheck.py`, `procs.py`, `bin/run`, `protocol.py`, `engine.py`, `factory-ctl`, `opencode-craft-reviewer.json`).
2. **Automated Playwright UI Audit & Screenshot (`verification/lib/gate_core.py`):** Piggybacks on the live Phase B container (zero extra boot) to save `review/stage-<n>/ui-preview.png` (1280×800 desktop capture) and `review/stage-<n>/ui-audit.json` (interactive controls count, mobile 390px overflow, security headers, console/page/external errors, a11y checks).
3. **Rich Evidence-Backed BAND Handoffs (`protocol.py`, `engine.py`):** Preserves the exact 7-line deterministic protocol header while expanding human-readable summary lines (up to 12 lines) with real engineering evidence: WO breakdown & `ASSUMPTION` contracts, test counts, `git diff --stat`, full gate metrics (`tests`, `mutants`, `durations`, `ui-audit`), concise top defects on `REJECT`, and craft review findings.
4. **Production Craft & Interactive UX Injection (`engine.py`):** Guides `DISPATCH` (explicit observable API/UI contract assumptions), `BUILD` (interactive self-contained UI + defensive HTTP/input/lifecycle hygiene + modularity), and `WRITE_TESTS` (XSS, whitespace, malformed input, and Playwright UI coverage).
5. **Stage 3–4 Harness Hardening:**
   - Removed unbootable multi-container `postgres`/`redis` entries from `/opt/darkfactory/base-images.txt`.
   - `guards.py`: exempted RFC 2606 example hosts (`example.com/org/net`) and stripped Python docstrings in `static_scan`.
   - `faultproxy/proxy.py`: targeted HTML `<body>` text/content for M2/M3 (fixing `<meta>`/`</html>` false survivals) + streaming SSE and WebSocket `Upgrade` tunneling; rebuilt `df-faultproxy:v1`.
   - `bin/vendor-fetch`: added sdist fallback when `--only-binary=:all:` fails on Alpine musl.
   - `airgap.sh` + `bin/preflight`: cached offline builds in `preflight` (while `gate.sh` retains `--no-cache`); raised `docker_build` timeout to `300s`, `isolated_suite` to `200s`, `gate.sh` job timeout to `600s`, `DISPATCH_INLINE_MAX` to `8000`, `DF_MAX_STEPS_PER_TURN` to `40`, `core-builder` reasoning effort to `medium`, and sticky OpenRouter provider order (`DeepInfra`, `Near AI`, `Chutes`).

---

## 4. Explicit Non-Goals (Do Not Waste Pre-Kickoff Time)
- **No parallel builders** (merge conflict & regression trap on 27B models).
- **No wall-clock speed golfing** at the expense of reasoning quality or craft review.
- **No Tier-2 4-UID Linux / sudo / HMAC migration** before kickoff unless all M6–M8 milestones finish early.
- **Never edit the 23 frozen files in `FREEZE.md`.**
