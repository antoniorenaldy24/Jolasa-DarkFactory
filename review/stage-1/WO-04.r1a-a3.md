---
stage: 1
work_order: WO-04.r1a
attempt: 3
commit_sha: 86634c11453ec0ec458163a459bc5a9d20bd5ff1
verdict: REJECT
route: ESCALATE
reason: ATTEMPTS
tests_sha256: 991c3a7e70dc6666ff74a736d96317a778e31cc128016e39b1fd133e7307e482
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.968, "diff_audit": 0.176, "docker_build": 0.85, "isolated_suite": 11.922, "static_scan": 0.019}, "failing_reqs": ["REQ-04"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 74, "tests_failed": 1, "tests_total": 37}
receipt: review/stage-1/receipts/WO-04.r1a-a3.json
---

## DEFECTS

1. **REQ-04** — Plan omits an eligible deployment/package upgrade.
   - Repro (black box): reset with d1(windows [0]), d2(windows [1]), d3(windows [0,2]); releases liba 0.9.0/1.0.0/1.5.0/2.0.0/2.5.0, libb 1.0.0, libc 1.0.0/3.0.0, libd 1.0.0/1.1.0, unused 1.0.0/2.0.0; advisories A1 liba [1.0.0,2.0.0), A2 libd [1.0.0,2.0.0), A3 liba [2.0.0,3.0.0), AU unused; scans on day 1: d1=[liba 1.0.0,libb 1.0.0,libc 3.0.0], d2=[liba 1.0.0,libd 1.0.0], d3=[libd 1.0.0]. Then `POST /plans {"day":7,"slots":10}` as ops.
   - Expected: day 7 matches window 0, so d3 is eligible and the plan contains `("d3","libd")` upgraded to released newer version 1.1.0 (along with d1's liba upgrade).
   - Actual: plan contains only `[("d1","liba")]`; d3/libd is missing.
   - Gate output: `test_wo04::test_req04_plan_eligibility_constraints (line 113): AssertionError: assert ('d3', 'libd') in [('d1', 'liba')]`
