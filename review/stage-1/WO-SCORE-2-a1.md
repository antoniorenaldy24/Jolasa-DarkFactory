---
stage: 1
work_order: WO-SCORE-2
attempt: 1
commit_sha: 39d0c5555ffb1b2503f821abfa32044f72bbdddf
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 6dd0afc5b57129c5c566aa6429e289ad8f57fa3617cafd2730bcf380af70017e
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.103, "diff_audit": 0.225, "docker_build": 17.28, "isolated_suite": 31.674, "static_scan": 0.029}, "failing_reqs": ["REQ-37"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 5330, "tests_failed": 1, "tests_total": 46}
receipt: review/stage-1/receipts/WO-SCORE-2-a1.json
---

## DEFECTS

1. REQ-37 — Plan upgrade target version.
   Repro: reset with d1 (team t1, criticality 3, windows [0]); publish releases libz 1.0.0, 1.5.0, 2.0.0, 3.0.0 (day 0); publish advisory A1 libz range [{introduced:"1.0.0",fixed:"2.0.0"}] severity 50 (day 0); scan d1 day 1 with libz 1.0.0; then POST /plans {"day":2,"slots":1} with Idempotency-Key.
   Expected: upgrades[0].version == "2.0.0" (closes A1's range).
   Actual: upgrades[0].version == "3.0.0".
   Output:
   ```
   AssertionError
   assert '3.0.0' == '2.0.0'
     - 2.0.0
     + 3.0.0
   ```
