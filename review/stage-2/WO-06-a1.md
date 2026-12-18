---
stage: 2
work_order: WO-06
attempt: 1
commit_sha: ba6002cc466a824bf7e2a8396e26c3f34613e294
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 68096771b677f0ca3c03f4d8dd279571e9ab1f7504d4729d0992e0b64b7ff5c6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.184, "diff_audit": 0.141, "docker_build": 19.769, "isolated_suite": 34.05, "mutation_smoke": 6.943, "static_scan": 0.042}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 6.941, "rc": 1, "status": "killed"}, "M2": {"duration_s": 6.713, "rc": 1, "status": "killed"}, "M3": {"duration_s": 6.613, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 102, "tests_failed": 0, "tests_total": 71, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-2/receipts/WO-06-a1.json
---

## DEFECTS

none
