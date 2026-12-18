---
stage: 2
work_order: WO-04
attempt: 2
commit_sha: cdae73ba811db92dd18cc1483fd26f21995cb69d
verdict: REJECT
route: ESCALATE
reason: TREE
tests_sha256: 0297f6d3cf9381b651efd759dc48ee0443716b02fc89f69269f999712f7be4b0
exit_codes: {"airgap_boot": null, "diff_audit": 1, "docker_build": null, "isolated_suite": null, "mutation_smoke": null, "sla_probe": null, "static_scan": null}
metrics: {"durations_s": {"diff_audit": 0.111}, "failing_reqs": [], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 0, "tests_failed": 0, "tests_total": 0}
receipt: review/stage-2/receipts/WO-04-a2.json
---

## DEFECTS

1. REQ-44: candidate tree not built (duplicate already rejected)
   Repro: submit candidate cdae73ba811db92dd18cc1483fd26f21995cb69d for verification.
   Expected: candidate tree is built and black-box behaviour is exercised.
   Actual: tree audit rejects it as a duplicate already-rejected (tree, tests, scope); all later phases skipped.
   ```
   diff_audit: FAIL(1)
   static_scan: SKIP
   docker_build: SKIP
   airgap_boot: SKIP
   isolated_suite: SKIP
   [diff_audit TREE] duplicate (tree, tests, scope) already rejected
   ```
