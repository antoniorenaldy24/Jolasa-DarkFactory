---
stage: 3
work_order: WO-06
attempt: 1
commit_sha: 5decd0dcf0e5cec9efd04ffb82e21949ac597e5c
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 903f419d09ef30eb46a9717292060653a59ebdea7acb36216ae11c85f778e535
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.009, "diff_audit": 0.14, "docker_build": 22.063, "isolated_suite": 35.049, "static_scan": 0.062}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 88, "tests_failed": 1, "tests_total": 73}
receipt: review/stage-3/receipts/WO-06-a1.json
---

## DEFECTS

1. REQ-45 — Benchmark workload B does not beat the stage-3 starting policy.
   - Repro (black box): reset with team `t1`, deployment `d1` (criticality 5, windows `[0,1,2,3,4,5,6]`), tokens `feed-1`/`scan-1`/`ops-1`; release `lib` versions `1.0.0,2.0.0,2.1.0` and `app` versions `1.0.0,1.1.0` where `app 1.0.0` requires `lib [1.0.0,2.0.0)` and `app 1.1.0` requires `lib [2.0.0,3.0.0)`; publish `ADV-APP` (`app [1.0.0,1.1.0)`, severity 90) and `ADV-LIB` (`lib [1.0.0,2.1.0)`, severity 80); scan `d1` at day 1 with `app 1.0.0`/`lib 1.0.0`; for days 1..2 POST `/plans` with `slots: 2`, apply returned upgrades, and sum daily weighted exposure loss. Compare against the starting policy executed on the identical seeded workload.
   - Expected: service total loss strictly lower than the starting policy's 400 (e.g. 0 by choosing `lib 2.1.0` alongside `app 1.1.0` on day 1).
   - Actual: service total loss is 400, equal to the starting policy's 400; no improvement.
   - Gate: `[failure] test_req45_benchmarks_beat_starting_policy: assert 400 < 400` (isolated_suite FAIL, tests_failed=1, failing_reqs=["REQ-45"])
