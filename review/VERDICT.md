---
stage: 3
work_order: WO-06.r1b
attempt: 1
commit_sha: 296429d162a88a26e8520add211e87888cc38c6e
verdict: ACCEPT
route: ACCEPTED
reason: NONE
tests_sha256: cdebd1e860f5b64897614b24135b399646e12d860732dc193d9c22c5091dfbe6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 0, "mutation_smoke": 0, "sla_probe": 0, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.719, "diff_audit": 0.137, "docker_build": 0.236, "isolated_suite": 30.884, "mutation_smoke": 7.515, "static_scan": 0.059}, "failing_reqs": [], "mutant_details": {"M1": {"duration_s": 7.422, "rc": 1, "status": "killed"}, "M2": {"duration_s": 7.513, "rc": 1, "status": "killed"}, "M3": {"duration_s": 7.273, "rc": 1, "status": "killed"}}, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 183, "tests_failed": 0, "tests_total": 77, "ui_audit": {"console_errors": 0, "external_requests": 0, "has_csp": true, "has_nosniff": true, "interactive_controls": 4, "is_html": true, "mobile_overflow_px": 0, "page_errors": 0, "status": 200, "unlabeled_inputs": 0}}
receipt: review/stage-3/receipts/WO-06.r1b-a1.json
---

## DEFECTS

none
