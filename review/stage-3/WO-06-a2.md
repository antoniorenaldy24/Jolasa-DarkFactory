---
stage: 3
work_order: WO-06
attempt: 2
commit_sha: 0f834129ec9f7e528054cd2b7dbdc638a28bca56
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: cdebd1e860f5b64897614b24135b399646e12d860732dc193d9c22c5091dfbe6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.147, "diff_audit": 0.153, "docker_build": 0.247, "isolated_suite": 34.214, "static_scan": 0.064}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 185, "tests_failed": 1, "tests_total": 77}
receipt: review/stage-3/receipts/WO-06-a2.json
---

## DEFECTS

1. REQ-45 — Service does not beat the stage-3 starting policy on a varied multi-day cascading-dependency workload.
   - Repro (black-box HTTP): reset with d1 (criticality 4) running app 1.0.0 + lib 1.0.0 and d2 (criticality 2) running tool 1.0.0 + base 1.0.0, windows [0..6]; publish releases lib [1.0.0,2.0.0], app [1.0.0,1.1.0,1.2.0], base [1.0.0,2.0.0], tool [1.0.0,1.1.0,1.2.0]; requirements app 1.0.0/1.1.0 -> lib [1.0.0,2.0.0), app 1.2.0 -> lib [2.0.0,3.0.0), tool 1.0.0/1.1.0 -> base [1.0.0,2.0.0), tool 1.2.0 -> base [2.0.0,3.0.0); advisories APP1 app [1.0.0,1.1.0) sev 80, APP2 app [1.0.0,1.2.0) sev 40, TOOL1 tool [1.0.0,1.1.0) sev 70, TOOL2 tool [1.0.0,1.2.0) sev 30, LIB1 lib [1.0.0,2.0.0) sev 20, BASE1 base [1.0.0,2.0.0) sev 10; scan day 1; request plans for days 1-3 with slots=4, apply upgrades, compare total loss with the starting policy on identical input.
   - Expected: service total loss strictly lower than starting-policy loss 320 (e.g., 0 using same-deployment sets {app 1.2.0, lib 2.0.0} and {tool 1.2.0, base 2.0.0}).
   - Actual: service total loss 320, equal to starting policy (both pick oldest closing app 1.1.0 and tool 1.1.0, leaving APP2/TOOL2 open on day 1 and LIB1/BASE1 open on day 2).
   - Output: `assert 320 < 320` (`verification.stage-3.test_wo06::test_req45_benchmark_cascading_dependency_workload`).
