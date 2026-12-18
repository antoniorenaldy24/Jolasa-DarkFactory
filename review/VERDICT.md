---
stage: 1
work_order: WO-SCORE-1
attempt: 1
commit_sha: d5daea681b9123a02366979fce3662476b113b5c
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 6dd0afc5b57129c5c566aa6429e289ad8f57fa3617cafd2730bcf380af70017e
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.148, "diff_audit": 0.202, "docker_build": 16.84, "isolated_suite": 31.906, "static_scan": 0.034}, "failing_reqs": ["REQ-05", "REQ-37"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 5319, "tests_failed": 2, "tests_total": 46}
receipt: review/stage-1/receipts/WO-SCORE-1-a1.json
---

## DEFECTS

1. REQ-05 — Plan adds upgrades that close no exposure when slots remain.
   Repro: reset d1–d5 scanned libz 1.0.0 (advisory A1 [1.0.0,2.0.0)), d6 scanned harmless 1.0.0; POST /plans {"day":21,"slots":9}.
   Expected: 5 upgrades, all libz on d1–d5.
   Actual: 6 upgrades, including {"deployment_id":"d6","package":"harmless","version":"2.0.0"}.
   Output: `AssertionError: assert 6 == 5` (suite test_wo04, line 254)

2. REQ-37 — Plan selects version 3.0.0 instead of 2.0.0 to close an exposure.
   Repro: releases libz 1.0.0/1.5.0/2.0.0/3.0.0; advisory A1 range [1.0.0,2.0.0); scan d1 libz 1.0.0 day 1; POST /plans {"day":2,"slots":1}.
   Expected: upgrade {"deployment_id":"d1","package":"libz","version":"2.0.0"} (lowest released version outside range).
   Actual: upgrade version "3.0.0".
   Output: `AssertionError: assert '3.0.0' == '2.0.0'` (suite test_wo04, line 294)
