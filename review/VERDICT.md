---
stage: 1
work_order: WO-01.r1a
attempt: 1
commit_sha: 78ccb660143d4460987756b07295489532467643
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 23b89b6e2de3aff72960b26cdd6ed5eb8290d5e02f404ebda06b8d56d859d871
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.953, "diff_audit": 0.157, "docker_build": 0.293, "isolated_suite": 9.761, "mutation_smoke": 6.501, "static_scan": 0.02}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 6.499, "rc": 1, "status": "killed"}, "M2": {"duration_s": 6.161, "rc": 1, "status": "killed"}, "M3": {"duration_s": 6.317, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 192, "tests_failed": 0, "tests_total": 12, "ui_audit": {"console_errors": 1, "external_requests": 0, "has_csp": false, "has_nosniff": false, "interactive_controls": 0, "is_html": false, "mobile_overflow_px": 0, "page_errors": 0, "status": 401, "unlabeled_inputs": 0}}
receipt: review/stage-1/receipts/WO-01.r1a-a1.json
---

## DEFECTS

none
