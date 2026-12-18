---
stage: 3
work_order: WO-06
attempt: 3
commit_sha: 6581047705e184dbfcbd20ab72cbf58516cf394c
verdict: REJECT
route: ESCALATE
reason: ATTEMPTS
tests_sha256: cdebd1e860f5b64897614b24135b399646e12d860732dc193d9c22c5091dfbe6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.066, "diff_audit": 0.153, "docker_build": 22.698, "isolated_suite": 34.87, "static_scan": 0.061}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 167, "tests_failed": 2, "tests_total": 77}
receipt: review/stage-3/receipts/WO-06-a3.json
---

## DEFECTS

1. REQ-45 — Fewest-upgrade closing set not chosen when an earlier version needs more upgrades.
   Repro: Reset with d1 (criticality 3, windows [0..6]) running app 1.0.0, lib 1.0.0, mid 1.0.0; releases lib/mid 1.0.0, 2.0.0 and app 1.0.0, 1.1.0, 1.2.0; requires app 1.0.0 → lib [1.0.0,2.0.0), mid [1.0.0,2.0.0); app 1.1.0 → lib [2.0.0,3.0.0), mid [2.0.0,3.0.0); app 1.2.0 → lib [2.0.0,3.0.0); advisory A-APP on app [1.0.0,1.1.0) severity 50. `POST /plans {"day":1,"slots":3}`.
   Expected: 2 upgrades {app 1.2.0, lib 2.0.0} (fewest-upgrade rule-3-allowed closing set; mid untouched).
   Actual: 3 upgrades {app 1.1.0, lib 2.0.0, mid 2.0.0}.
   Gate output:
   `AssertionError: assert 3 == 2`
   `+ where 3 = len([{'deployment_id': 'd1', ... 'package': 'app', 'version': '1.1.0'}, ... 'lib', '2.0.0'}, ... 'mid', '2.0.0'}])`

2. REQ-45 — Oldest rule-3-allowed closing version not chosen: an older version is upgraded together with its dependency instead of the older individually-allowed closing version.
   Repro: Reset with d1 (criticality 3, windows [0..6]) running app 1.0.0, lib 1.0.0; releases lib 1.0.0, 2.0.0 and app 1.0.0, 1.1.0, 1.2.0; requires app 1.0.0 → lib [1.0.0,2.0.0); app 1.1.0 → lib [2.0.0,3.0.0); app 1.2.0 → lib [1.0.0,2.0.0); advisory A-APP on app [1.0.0,1.1.0) severity 50. `POST /plans {"day":1,"slots":3}`.
   Expected: 1 upgrade {app 1.2.0} (oldest version rule 3 allows alone; app 1.1.0 alone leaves lib 1.0.0 violating its requirement).
   Actual: 2 upgrades {app 1.1.0, lib 2.0.0}.
   Gate output:
   `AssertionError: assert 2 == 1`
   `+ where 2 = len([{'deployment_id': 'd1', ... 'package': 'app', 'version': '1.1.0'}, ... 'lib', '2.0.0'}])`
