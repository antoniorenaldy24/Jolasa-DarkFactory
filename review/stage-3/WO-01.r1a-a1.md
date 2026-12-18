---
stage: 3
work_order: WO-01.r1a
attempt: 1
commit_sha: c2bd433fcbb6d35e748cb1a751550e69e155d7fc
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 6eac6ea1a37de5efcccb6c676ab2d273684a03c58ad7e6b3f1a33659c0f821ca
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.961, "diff_audit": 0.138, "docker_build": 0.243, "isolated_suite": 31.912, "mutation_smoke": 7.119, "static_scan": 0.054}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 6.962, "rc": 1, "status": "killed"}, "M2": {"duration_s": 7.117, "rc": 1, "status": "killed"}, "M3": {"duration_s": 6.813, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 163, "tests_failed": 0, "tests_total": 60, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-3/receipts/WO-01.r1a-a1.json
---

## DEFECTS

none
