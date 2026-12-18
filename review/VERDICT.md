---
stage: 1
work_order: WO-08
attempt: 2
commit_sha: 89d8835115a46560b644b0cd9a4a133b41736308
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 6dd0afc5b57129c5c566aa6429e289ad8f57fa3617cafd2730bcf380af70017e
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.102, "diff_audit": 0.181, "docker_build": 16.291, "isolated_suite": 31.431, "static_scan": 0.028}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 4020, "tests_failed": 1, "tests_total": 46}
receipt: review/stage-1/receipts/WO-08-a2.json
---

## DEFECTS

1. **REQ-45** — Service planner does not beat the §14 starting policy on a multi-day workload where upgrading to the minimal fixing release opens a new exposure.
   - **Repro (black-box):** `POST /_test/reset` with team `t1`/`team-1`, deployment `d1` (team `t1`, criticality 5, windows `[0,1,2,3,4,5,6]`), `feed_token=feed-1`, `scanner_token=scan-1`, `ops_token=ops-1`. Day 0: `POST /releases` for `libz` 1.0.0, 2.0.0, 3.0.0; `POST /advisories` A1 `libz` `[1.0.0,2.0.0)` severity 100, A2 `libz` `[2.0.0,3.0.0)` severity 95; `POST /deployments/d1/scans` with `libz=1.0.0`. For days 0,1,2: `POST /plans` with `{"day": day, "slots": 1}` and apply the returned upgrades, then score each day's open-exposure loss. Run the same workload through the §14 starting policy.
   - **Expected:** Service total quarter loss strictly lower than the starting policy's 475 (an upgrade to 3.0.0 on day 0 closes both A1 and A2 with loss 0).
   - **Actual:** Service total loss 475, identical to the starting policy's 475; daily losses `[475, 0, 0]`, so `service_loss < policy_loss` fails (475 < 475).
   - **Gate output:**
     ```
     isolated_suite: FAIL(1)
     test_req45_planner_beats_starting_policy_on_quarter_loss:
     AssertionError: ('upgrade_opens_exposure', 475, 475, [475, 0, 0]) assert 475 < 475
     ```
