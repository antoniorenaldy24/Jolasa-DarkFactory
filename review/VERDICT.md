---
stage: 1
work_order: WO-04.r1a
attempt: 1
commit_sha: 18fffff10a3b8d5be94d6072dfe2508a904989ba
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 991c3a7e70dc6666ff74a736d96317a778e31cc128016e39b1fd133e7307e482
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.006, "diff_audit": 0.158, "docker_build": 0.26, "isolated_suite": 12.211, "static_scan": 0.02}, "failing_reqs": ["REQ-04"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 74, "tests_failed": 1, "tests_total": 37}
receipt: review/stage-1/receipts/WO-04.r1a-a1.json
---

## DEFECTS

1. **REQ-04** — Plan omits eligible same-day-window upgrade for `d3`/`libd`.
   - Repro: `POST /_test/reset` with teams t1/t2, ops `ops-1`, deployments `d1` windows `[0]`, `d2` windows `[1]`, `d3` windows `[0,2]` (team t1, criticality 3); release `liba` 0.9.0/1.0.0/1.5.0/2.0.0/2.5.0 and `libd` 1.0.0/1.1.0 on day 0; advisories `A1` liba `[1.0.0,2.0.0)` and `A2` libd `[1.0.0,2.0.0)` severity 50 day 0; scans day 1: `d1=[liba 1.0.0]`, `d2=[liba 1.0.0,libd 1.0.0]`, `d3=[libd 1.0.0]`; then `POST /plans` `{"day":7,"slots":10}` as ops (`7 mod 7 = 0`, so `d3` is in window and `libd` 1.1.0 is a released newer version).
   - Expected: plan includes `{"deployment_id":"d3","package":"libd","version":"1.1.0"}` alongside `d1/liba`.
   - Actual: plan upgrades contain only `[("d1","liba")]`; `("d3","libd")` is absent.
   - Output:
     ```
     test_req04_plan_eligibility_constraints: AssertionError: assert ('d3', 'libd') in [('d1', 'liba')]
     ```
