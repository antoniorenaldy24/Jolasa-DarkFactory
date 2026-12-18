---
stage: 3
work_order: WO-02.r1a
attempt: 1
commit_sha: d21cb552534204a3634f93d25b58cfe6ffe6c589
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: e67dbde032eb4e76962b91d4c2cdae234a8859711cadf08bb000d474bab541c4
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.896, "diff_audit": 0.155, "docker_build": 0.224, "isolated_suite": 31.026, "mutation_smoke": 7.954, "static_scan": 0.057}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.102, "rc": 1, "status": "killed"}, "M2": {"duration_s": 7.746, "rc": 0, "status": "survived"}, "M3": {"duration_s": 7.947, "rc": 0, "status": "survived"}}, "mutants": {"M1": "killed", "M2": "survived", "M3": "survived"}, "mutation": "weak", "organizer_checks_ok": true, "requests_seen": 61, "tests_failed": 0, "tests_total": 62, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-3/receipts/WO-02.r1a-a1.json
---

## DEFECTS

none
