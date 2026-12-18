---
stage: 2
work_order: WO-04.r1a
attempt: 1
commit_sha: 191205f827fd42c8520f241137c46f74e1c2dfae
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: bf8c0ecff75fa1e6480975ea782858b7af117e64e277871a90430ad25b661e33
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.13, "diff_audit": 0.157, "docker_build": 1.532, "isolated_suite": 25.465, "mutation_smoke": 7.213, "static_scan": 0.04}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 6.92, "rc": 1, "status": "killed"}, "M2": {"duration_s": 7.051, "rc": 1, "status": "killed"}, "M3": {"duration_s": 7.211, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 38, "tests_failed": 0, "tests_total": 64, "ui_audit": {"console_errors": 1, "external_requests": 0, "has_csp": false, "has_nosniff": true, "interactive_controls": 0, "is_html": false, "mobile_overflow_px": 0, "page_errors": 0, "status": 401, "unlabeled_inputs": 0}}
receipt: review/stage-2/receipts/WO-04.r1a-a1.json
---

## DEFECTS

none
