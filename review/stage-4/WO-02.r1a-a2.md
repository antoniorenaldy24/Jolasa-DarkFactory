---
stage: 4
work_order: WO-02.r1a
attempt: 2
commit_sha: 268205b1f017159882e094951a0e46cb83de56bb
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 3c78d9e675335d63edcc7d0c74be3cd412264c4459cc22348ddc451b0eea101c
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.935, "diff_audit": 0.18, "docker_build": 3.19, "isolated_suite": 37.33, "static_scan": 0.077}, "failing_reqs": ["REQ-29", "REQ-32", "REQ-33"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 177, "tests_failed": 3, "tests_total": 67}
receipt: review/stage-4/receipts/WO-02.r1a-a2.json
---

## DEFECTS

1. **REQ-33** — `/exposures` rows carry an extra `accepted_until` key, failing the stage-3 exact-field assertion.
   Repro: base reset; publish advisories; scan d1; `GET /exposures` as `ops-1`.
   Expected (stage-3 contract): row keys exactly `{deployment_id, advisory_id, ecosystem, package, version, via, opened_day, fix_by, exploited, overdue}`.
   Actual: keys also include `accepted_until`.
   Note: REQ-69 requires every exposure record to carry `accepted_until`; the stage-3 exact-set assertion conflicts with REQ-69 (test defect, not a service defect).
   ```
   AssertionError: Extra items in the left set: 'accepted_until'
   ```

2. **REQ-29** — `as_of` validation fails on the string `"20"` element.
   Repro: `GET /deployments/d1?as_of=20` with `ops-1` (same test earlier asserts 200 for integer `20`).
   Expected by loop: 422 `validation_failed` for `as_of` sent as string `"20"`.
   Actual: 200, since HTTP serializes `"20"` and `20` identically as `?as_of=20`.
   Note: assertion is unsatisfiable as written; confirm `as_of=-1` still returns 422.
   ```
   assert 200 == 422
   ```

3. **REQ-32** — Late day-10 scan wrongly removes the day-15 exposure at `as_of=15`.
   Repro: A1 day0; scans d1 day2 libz1.0.0, day5 libz2.0.0, day8 libz1.0.0; withdraw A1 day12; A3 day15; scans d1 day15 libz1.0.0, day15 libz2.0.0, day15 libz1.0.0; withdraw A3 day17; then late scan d1 day10 libz2.0.0; `GET /exposures?as_of=15` as `ops-1`.
   Expected: row `d1/A3` present (day-15 scan libz1.0.0 governs at day 15).
   Actual: `{}` — row absent; the late lower-day scan overrode the day-15 scan.
   ```
   assert ('d1', 'A3') in {}
   ```
   Note: the same test expects `d1/A3` absent at `as_of=16`, which conflicts with its `as_of=15` expectation because no event occurs on day 16.
