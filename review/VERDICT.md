---
stage: 1
work_order: WO-08
attempt: 1
commit_sha: 29e9c45daceee68a50247a3e63a6674109d84222
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 6dd0afc5b57129c5c566aa6429e289ad8f57fa3617cafd2730bcf380af70017e
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.163, "diff_audit": 0.189, "docker_build": 16.042, "isolated_suite": 30.96, "static_scan": 0.029}, "failing_reqs": ["REQ-37"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 4019, "tests_failed": 1, "tests_total": 46}
receipt: review/stage-1/receipts/WO-08-a1.json
---

## DEFECTS

1. REQ-37 — Plan selects an over-new upgrade target instead of the oldest version that closes the exposure.
   Repro: reset fleet; release `libz` 1.0.0, 1.5.0, 2.0.0, 3.0.0; add advisory A1 `libz` `introduced: 1.0.0, fixed: 2.0.0` severity 50; scan `d1` day 1 with `libz` 1.0.0; `POST /plans` `{"day": 2, "slots": 1}` with valid ops token and Idempotency-Key.
   Expected: plan upgrade `{"deployment_id": "d1", "package": "libz", "version": "2.0.0"}` (oldest released version outside A1's ranges).
   Actual: plan upgrade target version is `3.0.0`.
   Output:
   `verification.stage-1.test_wo04::test_req37_plan_does_not_install_and_reported_upgrade_closes_exposure`
   `AssertionError: assert '3.0.0' == '2.0.0'`
   `  - 2.0.0`
   `  + 3.0.0`
