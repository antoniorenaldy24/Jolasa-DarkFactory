---
stage: 1
work_order: WO-05.r1a
attempt: 1
commit_sha: c67c88d7effa74df62a220240e168f0ae7e97d96
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 3a373736285cfa44519239c790f2d343421df69c370c25925a4ba74802584e07
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.951, "diff_audit": 0.182, "docker_build": 0.26, "isolated_suite": 15.935, "mutation_smoke": 6.672, "static_scan": 0.021}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 5.915, "rc": 1, "status": "killed"}, "M2": {"duration_s": 6.67, "rc": 1, "status": "killed"}, "M3": {"duration_s": 6.374, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 117, "tests_failed": 0, "tests_total": 40, "ui_audit": {"console_errors": 1, "external_requests": 0, "has_csp": false, "has_nosniff": false, "interactive_controls": 0, "is_html": false, "mobile_overflow_px": 0, "page_errors": 0, "status": 401, "unlabeled_inputs": 0}}
receipt: review/stage-1/receipts/WO-05.r1a-a1.json
---

## DEFECTS

none
