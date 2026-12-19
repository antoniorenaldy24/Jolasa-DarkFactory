---
stage: 4
work_order: WO-05.r2a
attempt: 1
commit_sha: be9b4c0bd616fb20b60e374886ad34887a59a940
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: 381df1c9da47c0d34fc72013a3df11df73e250e6c4fd8f55bcb519ff840ab68a
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.958, "diff_audit": 0.234, "docker_build": 0.231, "isolated_suite": 42.398, "mutation_smoke": 9.196, "static_scan": 0.078}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.894, "rc": 1, "status": "killed"}, "M2": {"duration_s": 9.19, "rc": 0, "status": "survived"}, "M3": {"duration_s": 7.629, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "survived", "M3": "killed"}, "mutation": "weak", "organizer_checks_ok": true, "requests_seen": 138, "tests_failed": 0, "tests_total": 81, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-4/receipts/WO-05.r2a-a1.json
---

## DEFECTS

none
