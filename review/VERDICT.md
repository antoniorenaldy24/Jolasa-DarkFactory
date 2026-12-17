---
stage: 1
work_order: WO-05
attempt: 2
commit_sha: f9b0de44c3cd160a330c986bb5463b182874d680
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 92e59de9f2308bef06f1922fdd5ebca08f8435c100cc5947795054a0e3e95a4e
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.808, "diff_audit": 0.165, "docker_build": 0.245, "isolated_suite": 10.575, "static_scan": 0.021}, "failing_reqs": ["REQ-09", "REQ-36", "REQ-39", "REQ-40"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 80, "tests_failed": 4, "tests_total": 40}
receipt: review/stage-1/receipts/WO-05-a2.json
---

## DEFECTS

1. **REQ-09** — Stale-day state change accepted.
   Repro: accept a state-changing request at a higher `day`, then send a state-changing request with a lower `day`.
   Expected: `409 stale_time`, state and high-water mark unchanged.
   Actual: `201` (request accepted).
   ```
   assert 201 == 409
    where 201 = <Response [201]>.status_code
   ```

2. **REQ-36** — Duplicate plan for an already-planned day accepted.
   Repro: `POST /plans` for day 7 (201), then repeat `POST /plans` for day 7.
   Expected: `409 already_planned`, no second plan.
   Actual: `201` (repeat accepted).
   ```
   assert 201 == 409
    where 201 = <Response [201]>.status_code
   ```

3. **REQ-39** — `GET /summary` count incorrect at highest accepted day.
   Repro: seed a known fleet, advance to an accepted day, call `GET /summary`.
   Expected: exact `day`, `open_exposures`, `overdue`, `exploited_open`, `risk` with the expected count 0.
   Actual: a summary count returned 2 instead of 0.
   ```
   assert 2 == 0
   ```

4. **REQ-40** — Multi-day post-plan scenario rejected with 409.
   Repro: run a multi-day scenario creating a plan each day and carrying it out; an expected-success request in the scenario returns 409.
   Expected: `200`, allowing post-plan daily weights to be totaled.
   Actual: `409`, aborting the quarter-loss computation.
   ```
   assert 409 == 200
    where 409 = <Response [409]>.status_code
   ```
