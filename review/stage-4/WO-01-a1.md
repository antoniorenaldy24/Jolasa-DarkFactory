---
stage: 4
work_order: WO-01
attempt: 1
commit_sha: 6a9023d28f41d85075d6181a870343dc74d34cb9
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 547050faf3f493d1625deec0e61f1a88719e7dd23b57b3aff172fb6150841a8b
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.935, "diff_audit": 0.119, "docker_build": 2.883, "isolated_suite": 31.591, "static_scan": 0.072}, "failing_reqs": ["REQ-16", "REQ-41", "REQ-68"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 227, "tests_failed": 3, "tests_total": 61}
receipt: review/stage-4/receipts/WO-01-a1.json
---

## DEFECTS

1. REQ-16 (also REQ-09) — stale-time expectation vs 14-day scan window
   Repro: reset; release libz 1.0.0 day 0; release tick 1.0.0 day 10 (high-water 10); POST /deployments/d1/scans as scan-1 `{"day":5,"packages":[{"package":"libz","version":"9.9.9"}]}`.
   Expected (test): `409 stale_time`. Actual: `409 unknown_release`.
   Ledger: REQ-09 CHANGED allows scans up to 14 below high-water, so day 5 is not stale and `unknown_release` follows REQ-16 order; legacy assertion predates the scan allowance.
   Gate: `verification.stage-1.test_wo02::test_req16_validation_order_first_failure_wins` (`test_wo02.py:592`) `AssertionError: assert 'unknown_release' == 'stale_time'`.

2. REQ-41 — cross-caller idempotency-key reuse expectation
   Repro: reset; `POST /acceptances` as `team-1` with `Idempotency-Key: k3` (201); `POST /advisories/A3/amendments` as `feed-1` with same `Idempotency-Key: k3`, body `{"day":2,"severity":55}`.
   Expected (test): `409 idempotency_key_reuse`. Actual: `200` (key is fresh for caller `feed-1`).
   Ledger: §12 keys are scoped to the caller, not globally to the key string; the test reuses a team caller's key from a feed caller.
   Gate: `verification.stage-4.test_wo01::test_req41_new_mutations_idempotency_keys_replays_rotation_stale_restart` (`test_wo01.py:502`) `assert 200 == 409`.

3. REQ-68 — key reuse vs permission ordering
   Repro: reset; `team-1` `POST /acceptances` with `Idempotency-Key: key` (201); `team-1` `POST /deployments/d1/changes` with same key and `{"day":1,"criticality":4}`.
   Expected (test): `409 idempotency_key_reuse`. Actual: `403 forbidden`.
   Ledger: REQ-16 orders permission before repeated key; `/changes` is ops-only, so `403 forbidden` is the first failure.
   Gate: `verification.stage-4.test_wo01::test_req68_acceptance_creation_roles_validation_idempotency_and_restart` (`test_wo01.py:767`) `assert 403 == 409`.
