---
stage: 3
work_order: WO-06.r1c
attempt: 1
commit_sha: 9989b7eac13a1d2ccec27cf1aabfcd0ca71e14aa
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: cdebd1e860f5b64897614b24135b399646e12d860732dc193d9c22c5091dfbe6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.913, "diff_audit": 0.147, "docker_build": 21.738, "isolated_suite": 31.691, "static_scan": 0.067}, "failing_reqs": ["REQ-05"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 183, "tests_failed": 2, "tests_total": 77}
receipt: review/stage-3/receipts/WO-06.r1c-a1.json
---

## DEFECTS

1. REQ-05 — Grouped same-deployment set exceeds a 0-slot budget.
   Repro (black-box): `POST /_test/reset` with d1; `POST /releases` for plain `libz` 1.0.0/1.5.0/2.0.0, `app` 1.0.0 requiring libz [1.0.0,2.0.0), `app` 2.0.0 requiring libz [1.5.0,2.0.0), `util` 1.0.0/2.0.0; `POST /advisories` A1 app [1.0.0,2.0.0) and A2 util [1.0.0,2.0.0); `POST /deployments/d1/scans` day 1 with app 1.0.0, libz 1.0.0, util 1.0.0; `POST /plans` day 7 slots 0.
   Expected: `plan.upgrades == []` (no slots available).
   Actual: 3 upgrades returned.
   Output: `assert [{'deployment_id': 'd1', 'ecosystem': 'plain', 'package': 'app', 'version': '2.0.0'}, ...] == []  Left contains 3 more items`.

2. REQ-05 — Grouped set of 2 upgrades is not permitted by a 1-slot budget, yet a non-closing upgrade is emitted.
   Repro (black-box): `POST /_test/reset` with d1; `POST /releases` for wren `libz` 1.0.0/1.5.0/2.0.0, `app` 1.0.0, `app` 2.0.0 requiring libz [1.5.0,2.0.0); `POST /advisories` A1 app [1.0.0,2.0.0); `POST /deployments/d1/scans` day 1 with wren app 1.0.0, libz 1.0.0; `POST /plans` day 7 slots 1.
   Expected: `plan.upgrades == []` (only set closing the exposure needs 2 slots).
   Actual: 1 upgrade emitted.
   Output: `assert [{'deployment_id': 'd1', 'ecosystem': 'wren', 'package': 'libz', 'version': '2.0.0'}] == []  Left contains one more item`.
