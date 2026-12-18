---
stage: 3
work_order: WO-06.r1a
attempt: 1
commit_sha: 424eb398b11d6ee6f33d570259b9a7e8eb92c4d0
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: cdebd1e860f5b64897614b24135b399646e12d860732dc193d9c22c5091dfbe6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.121, "diff_audit": 0.18, "docker_build": 0.252, "isolated_suite": 34.265, "static_scan": 0.062}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 175, "tests_failed": 2, "tests_total": 77}
receipt: review/stage-3/receipts/WO-06.r1a-a1.json
---

## DEFECTS

1. REQ-45 — Benchmark policy does not beat the stage-3 starting policy on a basic dependency workload.
   Repro: import spec with d1 running app 1.0.0 / lib 1.0.0 and d2 running web 1.0.0 / kit 1.0.0, advisories A1/A2 on app and B1/B2 on web, lib/kit upgradeable to 2.0.0, all app/web releases requiring lib/kit >=2.0.0; run the 3-day seeded benchmark (seed 2) against the service and the starting policy.
   Expected: service total loss strictly less than starting-policy loss (`pol_a > 0`, `svc_a < pol_a`).
   Actual: both totals equal 360, so `svc_a < pol_a` fails.
   Output: `test_req45_benchmarks_beat_starting_policy: assert 360 < 360`

2. REQ-45 — Cascading dependency benchmark produces no loss improvement.
   Repro: import spec with d1 running app 1.0.0 / lib 1.0.0 (app 1.2.0 requires lib >=2.0.0) and d2 running tool 1.0.0 / base 1.0.0 (tool 1.2.0 requires base >=2.0.0), advisories APP1/APP2, TOOL1/TOOL2, LIB1, BASE1; run the 3-day seeded benchmark (seed 4).
   Expected: service total loss strictly less than starting-policy loss (`svc < pol`).
   Actual: both totals equal 320, so `svc < pol` fails.
   Output: `test_req45_benchmark_cascading_dependency_workload: assert 320 < 320`

Gate summary: isolated_suite FAIL(1), failing_reqs ["REQ-45"], 2/77 tests failed.
