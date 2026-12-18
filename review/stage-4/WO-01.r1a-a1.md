---
stage: 4
work_order: WO-01.r1a
attempt: 1
commit_sha: 7d63e20292ae0fac921b264d22be8f2c68800db5
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: b3a716b733293bcfc465e244a9c60f70108403a6b085a608d8a0c32db9a08fa7
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.98, "diff_audit": 0.158, "docker_build": 2.924, "isolated_suite": 38.374, "mutation_smoke": 8.284, "static_scan": 0.071}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.752, "rc": 1, "status": "killed"}, "M2": {"duration_s": 8.28, "rc": 1, "status": "killed"}, "M3": {"duration_s": 8.003, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 340, "tests_failed": 0, "tests_total": 61, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-4/receipts/WO-01.r1a-a1.json
---

## DEFECTS

none
