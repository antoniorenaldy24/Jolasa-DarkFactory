---
stage: 2
work_order: WO-03.r1a
attempt: 1
commit_sha: c3cb1671cf80fa54a5d372cfcfa5c6073e26d285
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 0297f6d3cf9381b651efd759dc48ee0443716b02fc89f69269f999712f7be4b0
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.207, "diff_audit": 0.161, "docker_build": 1.555, "isolated_suite": 24.832, "mutation_smoke": 8.504, "static_scan": 0.044}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.235, "rc": 1, "status": "killed"}, "M2": {"duration_s": 8.501, "rc": 1, "status": "killed"}, "M3": {"duration_s": 7.505, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 177, "tests_failed": 0, "tests_total": 62, "ui_audit": {"console_errors": 1, "external_requests": 0, "has_csp": false, "has_nosniff": true, "interactive_controls": 0, "is_html": false, "mobile_overflow_px": 0, "page_errors": 0, "status": 401, "unlabeled_inputs": 0}}
receipt: review/stage-2/receipts/WO-03.r1a-a1.json
---

## DEFECTS

none
