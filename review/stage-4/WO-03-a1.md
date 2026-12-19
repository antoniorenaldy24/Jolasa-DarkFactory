---
stage: 4
work_order: WO-03
attempt: 1
commit_sha: 455caddac15e9ea84941d33a1ebb1799c4325d4f
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: c8480fb5375d18b7f45c39df103f3908545786d473bb3872e10b6809b6234424
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.977, "diff_audit": 0.165, "docker_build": 3.339, "isolated_suite": 37.396, "static_scan": 0.075}, "failing_reqs": ["REQ-35", "REQ-38", "REQ-39", "REQ-69"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 78, "tests_failed": 4, "tests_total": 74}
receipt: review/stage-4/receipts/WO-03-a1.json
---

## DEFECTS

1. REQ-35 — `GET /exposures?as_of=4&known=2` (ops token; history seeded with scans day 1/3/5, exploit day 2, acceptances day 2/6, amendment day 5, withdrawal day 6, change day 8) returns `422 validation_failed`; expected `200` with day-4 exposures known at end of day 2 (`d1/A1`, `d1/A2`, `d2/A1`, `d2/A2`).
   Gate: `test_req35_exposures_known_cutoff_validation_filters_and_pagination: assert 422 == 200`
2. REQ-38 — `GET /summary?as_of=5` (ops token; scans day 1, acceptance day 2 until 5, exploit day 3) returns `422 validation_failed`; expected `200` with `{"day":5,"open_exposures":4,"overdue":0,"exploited_open":2,"risk":1400}`.
   Gate: `test_req38_accepted_day_weight_zero_and_overdue_rules_with_amendments: assert 422 == 200`
3. REQ-39 — `GET /summary?as_of=4&known=2` (ops token; same seeded history) returns `422 validation_failed`; expected `200` with `{"day":4,"open_exposures":4,"overdue":0,"exploited_open":2,"risk":1400}`.
   Gate: `test_req39_summary_known_cutoff_counts_risk_and_validation_order: assert 422 == 200`
4. REQ-69 — `GET /summary?as_of=day` (ops token; acceptances day 2 until 5, day 4 until 8, day 6 until 6) returns `422 validation_failed` for a day in `2..8` instead of `200` with `open_exposures=2`, `overdue=0`, `risk=180`, and the covering `accepted_until`.
   Gate: `test_req69_accepted_intervals_accepted_until_overdue_and_restart: assert 422 == 200`
