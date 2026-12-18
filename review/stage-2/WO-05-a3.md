---
stage: 2
work_order: WO-05
attempt: 3
commit_sha: d69559fdb64433b576c29782b8179ded96b827e7
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 68096771b677f0ca3c03f4d8dd279571e9ab1f7504d4729d0992e0b64b7ff5c6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.256, "diff_audit": 0.152, "docker_build": 0.284, "isolated_suite": 33.109, "mutation_smoke": 14.795, "static_scan": 0.041}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.553, "rc": 1, "status": "killed"}, "M2": {"duration_s": 14.789, "rc": 0, "status": "survived"}, "M3": {"duration_s": 8.436, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "survived", "M3": "killed"}, "mutation": "weak", "organizer_checks_ok": true, "requests_seen": 516, "tests_failed": 0, "tests_total": 70, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-2/receipts/WO-05-a3.json
---

## DEFECTS

none
