---
stage: 3
work_order: WO-02
attempt: 2
commit_sha: 8a36668278108e437ed0e601f59673a85c7bce7d
verdict: REJECT
route: ESCALATE
reason: TREE
tests_sha256: 6eac6ea1a37de5efcccb6c676ab2d273684a03c58ad7e6b3f1a33659c0f821ca
exit_codes: {"airgap_boot": null, "diff_audit": 1, "docker_build": null, "isolated_suite": null, "mutation_smoke": null, "sla_probe": null, "static_scan": null}
metrics: {"durations_s": {"diff_audit": 0.093}, "failing_reqs": [], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 0, "tests_failed": 0, "tests_total": 0}
receipt: review/stage-3/receipts/WO-02-a2.json
---

## DEFECTS

1. REQ-33 | TREE gate rejection (no black-box repro; diff_audit aborted before build/tests) | Repro: run the offline gate on candidate 8a36668278108e437ed0e601f59673a85c7bce7d with unchanged tests | Expected: gate proceeds to build/isolated suite for the new candidate tree | Actual: `diff_audit: FAIL(1)` — `[diff_audit TREE] duplicate (tree, tests, scope) already rejected`; all downstream phases SKIP; route ESCALATE, reason TREE
```
  diff_audit: FAIL(1)
  static_scan: SKIP
  docker_build: SKIP
  airgap_boot: SKIP
  isolated_suite: SKIP
  sla_probe: SKIP
  mutation_smoke: SKIP
[diff_audit TREE] duplicate (tree, tests, scope) already rejected
```
