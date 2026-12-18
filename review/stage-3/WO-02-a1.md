---
stage: 3
work_order: WO-02
attempt: 1
commit_sha: 05fd76c9501e650a6d950502e2bfb11cb22bf7b8
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 6eac6ea1a37de5efcccb6c676ab2d273684a03c58ad7e6b3f1a33659c0f821ca
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.892, "diff_audit": 0.105, "docker_build": 1.838, "isolated_suite": 29.203, "static_scan": 0.054}, "failing_reqs": ["REQ-33"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 26, "tests_failed": 1, "tests_total": 61}
receipt: review/stage-3/receipts/WO-02-a1.json
---

## DEFECTS

1. REQ-33 — stale `fix_by` expectation in the REQ-33 exposure test (not a service defect). Repro: reset, publish advisory `A-LIBZ` for `wren/libz` with `severity=50`, `day=0`, scan deployment `d1` on day 1 with `wren/libz 1.0.0`, then `GET /exposures` as ops. Expected per ledger REQ-47: `fix_by == 91` (severity 50 uses the +90-day offset from opened day 1). Actual service: `fix_by == 91`. The REQ-33 test asserts `fix_by == 31` (first failure; same stale 31 appears in three places in the REQ-33 test). Required repair: update the test's `fix_by` expectations from 31 to 91; service behavior is correct.
```
E   assert 91 == 31
AssertionError
```
