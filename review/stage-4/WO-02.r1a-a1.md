---
stage: 4
work_order: WO-02.r1a
attempt: 1
commit_sha: bf3467a43890a7556cdc6a871c5cbe2a59023b96
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 3c78d9e675335d63edcc7d0c74be3cd412264c4459cc22348ddc451b0eea101c
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.926, "diff_audit": 0.147, "docker_build": 0.228, "isolated_suite": 35.521, "static_scan": 0.068}, "failing_reqs": ["REQ-02", "REQ-06", "REQ-29", "REQ-32", "REQ-67"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 158, "tests_failed": 5, "tests_total": 67}
receipt: review/stage-4/receipts/WO-02.r1a-a1.json
---

## DEFECTS

1. **REQ-02** — Historical `opened_day` moves on a later same-day scan.
   Repro: seed releases libz 1.0.0/2.0.0/3.0.0 (plain); advisory A-plain range [1.0.0,2.5.0) day 0; scans d1: day19 wren/heron, day10 plain libz3.0.0, day15 plain libz2.0.0, day5 plain libz2.0.0, day10 plain libz2.0.0, day15 plain libz3.0.0. Then `GET /exposures?as_of=14` (ops-1).
   Expected: row d1/A-plain `opened_day == 5`. Actual: `opened_day == 10`.
   ```
   assert 10 == 5
   ```

2. **REQ-06** — `known` historical read loses an exposure.
   Repro: advisory A90 severity 90 day 0; scan d1 day10 plain libz1.0.0; amend A90 day12 severity 69; amend A89 day14; scan d1 day11 plain libz2.0.0 accepted later; `GET /exposures?as_of=11&known=13` (ops-1).
   Expected: row d1/A90 present with `fix_by == 17`, `opened_day == 10`. Actual: row absent (`KeyError: ('d1', 'A90')`).
   ```
   KeyError: ('d1', 'A90')
   ```

3. **REQ-29** — Invalid negative `as_of` accepted.
   Repro: `GET /deployments/d1?as_of=-1` with ops-1 token.
   Expected: HTTP 422 with error code `validation_failed`. Actual: HTTP 200.
   ```
   assert 200 == 422
   ```

4. **REQ-32** — Backdated scan accepted after withdrawal does not bound historical exposure.
   Repro: A3 advisory day15 on libz; scans d1 day15 1.0.0, day15 2.0.0, day15 1.0.0; withdraw A3 day17; then late scan d1 day10 plain libz2.0.0 accepted; `GET /exposures?as_of=16` (ops-1).
   Expected: row d1/A3 absent (2.0.0 not vulnerable, scan applies from day 10). Actual: row d1/A3 still present.
   ```
   assert ('d1', 'A3') not in {('d1', 'A3'): {...}}
   ```

5. **REQ-67** — Exposure response omits `accepted_until`.
   Repro: scan d1 day5 plain libz1.0.0; accept d1/A1 until 9 at day 5; `GET /exposures?as_of=5` (ops-1).
   Expected: row d1/A1 includes `accepted_until == 9`. Actual: field missing (`KeyError: 'accepted_until'`).
   ```
   KeyError: 'accepted_until'
   ```
