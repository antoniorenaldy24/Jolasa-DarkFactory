---
stage: 1
work_order: WO-02
attempt: 1
commit_sha: 5a4b2dbe31089fa54b146d8c893230f34a0e7b96
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 23b89b6e2de3aff72960b26cdd6ed5eb8290d5e02f404ebda06b8d56d859d871
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.301, "diff_audit": 0.163, "docker_build": 0.875, "isolated_suite": 11.576, "static_scan": 0.023}, "failing_reqs": ["REQ-02", "REQ-03", "REQ-08", "REQ-12", "REQ-13", "REQ-16", "REQ-36"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 263, "tests_failed": 7, "tests_total": 24}
receipt: review/stage-1/receipts/WO-02-a1.json
---

## DEFECTS

1. REQ-02, REQ-03, REQ-08, REQ-12, REQ-13 — `GET /exposures` returns 404 for an authenticated ops caller.
   Repro: reset(base_reset); POST /releases libz 1.0.0 day 0; POST /advisories ADV libz [1.0.0,1.1.0) day 0; POST /deployments/d1/scans day 1 [libz 1.0.0] -> 200; GET /exposures Bearer ops-1.
   Expected: 200 `{"exposures":[...]}`.
   Actual: 404.
   Output: `test_wo02.py:78: assert r.status_code == 200` / `assert 404 == 200` (test_req02, test_req03, test_req08, test_req12, test_req13 all fail at open_exposures).

2. REQ-36 — Repeat plan for a day older than the highest accepted day returns stale_time where the test expects already_planned.
   Repro: reset; POST /plans day 7 slots 12 -> 201; day 8 slots 0 -> 201; day 9 slots 1000 -> 201; POST /plans day 7 slots 3.
   Expected: 409 already_planned (test_req36).
   Actual: 409 stale_time.
   Output: `assert err_code(repeat) == "already_planned"` / `- already_planned` / `+ stale_time`

3. REQ-16 — Repeat plan for the highest accepted day returns already_planned where the test expects stale_time.
   Repro: reset; POST /releases libz 1.0.0 day 0; POST /advisories A1 day 0; POST /releases tick 1.0.0 day 10 -> 201; POST /plans day 10 slots 0 -> 201; POST /plans day 10 slots 1.
   Expected: 409 stale_time (test_req16).
   Actual: 409 already_planned.
   Output: `test_wo02.py:581: assert err_code(plan_stale_vs_dup) == "stale_time"` / `- stale_time` / `+ already_planned`

Note: defects 2 and 3 are mutually exclusive under REQ-09/REQ-16 (stale_time is lower-than-high-water; already_planned is state); the two test expectations appear inverted.
