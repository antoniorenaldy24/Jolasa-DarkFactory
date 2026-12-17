---
stage: 1
work_order: WO-05
attempt: 1
commit_sha: 2ed35ef70c0ddb73371a24e1b7dd57b1628577d3
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 92e59de9f2308bef06f1922fdd5ebca08f8435c100cc5947795054a0e3e95a4e
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.811, "diff_audit": 0.164, "docker_build": 0.263, "isolated_suite": 10.868, "static_scan": 0.021}, "failing_reqs": ["REQ-39", "REQ-40"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 83, "tests_failed": 2, "tests_total": 40}
receipt: review/stage-1/receipts/WO-05-a1.json
---

## DEFECTS

1. REQ-39 — `GET /summary` reports the wrong `overdue` count at day 91. Repro: reset with d1(t1,crit2), d2(t2,crit5), d3(t2,crit1); release libz 1.0.0/2.0.0 day 0; advisory A1 sev100 and A2 sev50 range [1.0.0,2.0.0) day 0; scan d1,d2 libz 1.0.0 day 1; flag A1 exploited day 2; scan d1 days 8, 9, 91; `GET /summary` as ops. Expected `overdue == 4`, actual `overdue == 2`. Output: `test_wo05.py:189: assert 2 == 4`

2. REQ-40 — `POST /plans` for day 0 returns `409` after an exploited flag advances time to day 2. Repro: reset d1(crit1, windows [0]); release libz 1.0.0/2.0.0 day 0; advisory A1 sev100 day 0; scan d1 libz 1.0.0 day 0; flag A1 exploited day 2; then `POST /plans` ops `{"day": 0, "slots": 0}`. Expected `201` with `{"upgrades": []}`, actual `409`. Output: `test_wo05.py:254 -> test_wo05.py:68: assert 409 == 201`
