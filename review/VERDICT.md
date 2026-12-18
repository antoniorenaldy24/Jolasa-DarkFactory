---
stage: 2
work_order: WO-01.r3a
attempt: 1
commit_sha: 2668d2aa4f34579dff9323e6f7e4e79064708c9d
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 1ec620078d2973334349cba80c240ea1e4781c7257d7aeb4dc8a35aae2dbdcd5
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.244, "diff_audit": 0.191, "docker_build": 0.286, "isolated_suite": 23.363, "mutation_smoke": 7.218, "static_scan": 0.044}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.216, "rc": 1, "status": "killed"}, "M2": {"duration_s": 7.072, "rc": 1, "status": "killed"}, "M3": {"duration_s": 6.892, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 601, "tests_failed": 0, "tests_total": 51, "ui_audit": {"console_errors": 1, "external_requests": 0, "has_csp": false, "has_nosniff": true, "interactive_controls": 0, "is_html": false, "mobile_overflow_px": 0, "page_errors": 0, "status": 401, "unlabeled_inputs": 0}}
receipt: review/stage-2/receipts/WO-01.r3a-a1.json
---

## DEFECTS

none
