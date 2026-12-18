---
stage: 2
work_order: WO-02.r1a
attempt: 1
commit_sha: 6df0bd047ea78aeccab4d6b82135b6fdf0456242
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 768ce9dc1ef74e62c250daf70825c715921776e7a9ab86cff42a171edeb9595c
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.092, "diff_audit": 0.143, "docker_build": 0.283, "isolated_suite": 23.71, "mutation_smoke": 7.125, "static_scan": 0.042}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 6.84, "rc": 1, "status": "killed"}, "M2": {"duration_s": 7.123, "rc": 1, "status": "killed"}, "M3": {"duration_s": 6.962, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 77, "tests_failed": 0, "tests_total": 53, "ui_audit": {"console_errors": 1, "external_requests": 0, "has_csp": false, "has_nosniff": true, "interactive_controls": 0, "is_html": false, "mobile_overflow_px": 0, "page_errors": 0, "status": 401, "unlabeled_inputs": 0}}
receipt: review/stage-2/receipts/WO-02.r1a-a1.json
---

## DEFECTS

none
