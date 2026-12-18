---
stage: 2
work_order: WO-02
attempt: 2
commit_sha: 2f5cdb69df0a080dc4f1f264182ea769dbb42c25
verdict: REJECT
route: ESCALATE
reason: TREE
tests_sha256: 1ec620078d2973334349cba80c240ea1e4781c7257d7aeb4dc8a35aae2dbdcd5
exit_codes: {"airgap_boot": null, "diff_audit": 1, "docker_build": null, "isolated_suite": null, "mutation_smoke": null, "sla_probe": null, "static_scan": null}
metrics: {"durations_s": {"diff_audit": 0.108}, "failing_reqs": [], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 0, "tests_failed": 0, "tests_total": 0}
receipt: review/stage-2/receipts/WO-02-a2.json
---

## DEFECTS

1. REQ-29 — candidate tree `fd042263cd81` (commit `2f5cdb69df0a080dc4f1f264182ea769dbb42c25`) is a duplicate of an already-rejected (tree, tests, scope), so the build and REQ-29/REQ-35 suite were never executed.
   Repro: run the stage gate against commit `2f5cdb69df0a080dc4f1f264182ea769dbb42c25`.
   Expected: diff_audit passes and the committed suite runs against a fresh image for REQ-29/REQ-35.
   Actual: `diff_audit: FAIL(1)` with `[diff_audit TREE] duplicate (tree, tests, scope) already rejected`; verdict REJECT, route ESCALATE, reason TREE, all later phases SKIP.
   Prior attempt-1 defect still applies to this unchanged tree/tests: `POST /deployments/d1/scans` with `M2`/`A-lib` package names (violating REQ-13 grammar `^[a-z0-9][a-z0-9-]{0,63}$`) and unreleased packages (REQ-28) returned `422` where the REQ-29 test expected `200`, leaving REQ-29 ordering unverified; REQ-35 likewise unverified because no test ran.
