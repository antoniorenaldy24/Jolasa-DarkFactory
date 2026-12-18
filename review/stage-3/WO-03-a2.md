---
stage: 3
work_order: WO-03
attempt: 2
commit_sha: a99cb8eb07c6d210c56557100a08bb89e62e9114
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 903f419d09ef30eb46a9717292060653a59ebdea7acb36216ae11c85f778e535
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.095, "diff_audit": 0.268, "docker_build": 0.26, "isolated_suite": 34.029, "mutation_smoke": 8.139, "static_scan": 0.061}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.413, "rc": 1, "status": "killed"}, "M2": {"duration_s": 8.136, "rc": 1, "status": "killed"}, "M3": {"duration_s": 7.28, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 141, "tests_failed": 0, "tests_total": 66, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-3/receipts/WO-03-a2.json
---

## DEFECTS

none
