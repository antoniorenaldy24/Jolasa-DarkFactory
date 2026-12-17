---
stage: 1
work_order: WO-05
attempt: 3
commit_sha: e7504ebddd2e317540842b881157251476f1842c
verdict: REJECT
route: ESCALATE
reason: ATTEMPTS
tests_sha256: 92e59de9f2308bef06f1922fdd5ebca08f8435c100cc5947795054a0e3e95a4e
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.946, "diff_audit": 0.17, "docker_build": 0.254, "isolated_suite": 13.037, "static_scan": 0.021}, "failing_reqs": ["REQ-39", "REQ-40"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 83, "tests_failed": 2, "tests_total": 40}
receipt: review/stage-1/receipts/WO-05-a3.json
---

## DEFECTS

1. REQ-39 — summary overdue/risk boundary at day 91
   Repro: reset with d1 crit=2, d2 crit=5, d3 crit=1; releases libz 1.0.0/2.0.0 day 0; advisories A1 sev=100 and A2 sev=50 both fixed by 2.0.0; scans d1/d2 on 1.0.0 day 1; flag A1 exploited day 2; scan d1 day 9 then day 91; `GET /summary` as ops.
   Expected (spec §9/§11): at day 91 overdue=2 (A1 fix_by=1+7=8 is overdue; A2 fix_by=1+90=91, and overdue requires highest day > fix_by), risk=13100. The test asserts overdue==4 and adds the overdue ×5 factor to A2's risk, contradicting the spec boundary.
   Actual: service returned overdue=2 and failed the test assertion.
   Output:
   ```
   [failure] test_req39_summary_counts_and_risk_at_highest_day
   assert 2 == 4
   ```

2. REQ-40 — plan for stale day 0 after day 2 accepted
   Repro: reset; d1 only; release libz 1.0.0/2.0.0 day 0; advisory A1 sev=100 fixed 2.0.0; scan d1 day 0; `POST /advisories/A1/exploited` with `{"day": 2}` (200, raises highest accepted day to 2); then `POST /plans` with `{"day": 0, "slots": 0}`.
   Expected (spec §3): day 0 < highest accepted day 2 → `409 stale_time`; the test asserts 201.
   Actual: service returned 409, matching spec, but test failed.
   Output:
   ```
   [failure] test_req40_quarter_loss_sums_post_plan_daily_weights
   assert 409 == 201  + where 409 = <Response [409]>.status_code
   ```

Both failures are test-expectation defects in the committed verification suite (assertions contradict spec §3/§9/§11), not service behaviour defects; tests were not edited during VERIFY per protocol.
