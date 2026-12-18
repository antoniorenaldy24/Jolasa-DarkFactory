---
stage: 3
work_order: WO-06.r1a
attempt: 3
commit_sha: 98fbc8e2a4b251b622114623fcbf62fbf2cccb47
verdict: REJECT
route: ESCALATE
reason: ATTEMPTS
tests_sha256: cdebd1e860f5b64897614b24135b399646e12d860732dc193d9c22c5091dfbe6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.953, "diff_audit": 0.173, "docker_build": 0.237, "isolated_suite": 32.266, "static_scan": 0.056}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 185, "tests_failed": 1, "tests_total": 77}
receipt: review/stage-3/receipts/WO-06.r1a-a3.json
---

## DEFECTS

1. **REQ-45** — Service loss does not beat the stage-3 starting policy on a deterministic cascading-dependency benchmark.
   - **Repro (black-box HTTP):** `POST /_test/reset` with 2 deployments: `d1` (criticality 4, windows 0-6, running `app=1.0.0, lib=1.0.0`) and `d2` (criticality 2, windows 0-6, running `tool=1.0.0, base=1.0.0`); releases `lib 1.0.0/2.0.0`, `app 1.0.0/1.1.0/1.2.0` (`1.0.0,1.1.0` require `lib [1.0.0,2.0.0)`, `1.2.0` requires `lib [2.0.0,3.0.0)`), `base 1.0.0/2.0.0`, `tool 1.0.0/1.1.0/1.2.0` (`1.0.0,1.1.0` require `base [1.0.0,2.0.0)`, `1.2.0` requires `base [2.0.0,3.0.0)`); advisories `APP1` app `[1.0.0,1.1.0)` sev 80, `APP2` app `[1.0.0,1.2.0)` sev 40, `TOOL1` tool `[1.0.0,1.1.0)` sev 70, `TOOL2` tool `[1.0.0,1.2.0)` sev 30, `LIB1` lib `[1.0.0,2.0.0)` sev 20, `BASE1` base `[1.0.0,2.0.0)` sev 10. Feed advisories, scan both deployments at day 1, then for days 1-3 call `POST /plan` with 4 slots, apply returned upgrades, and re-scan changed deployments at the next day; sum daily quarter loss.
   - **Expected:** Total service loss strictly less than the stage-3 starting policy's loss on the identical seeded workload (policy adds dependency-aware upgrades, e.g. coordinated `app`/`lib` and `tool`/`base` sets).
   - **Actual:** Total service loss 320 equals policy loss 320, so the strict comparison fails (`assert 320 < 320`). Service achieves no reduction beyond the starting policy on this workload.
   - **Output:**
     ```
     isolated_suite: FAIL(1)
     test_req45_benchmark_cascading_dependency_workload: assert 320 < 320
     failing_reqs: ["REQ-45"]  tests_failed: 1/77
     ```
