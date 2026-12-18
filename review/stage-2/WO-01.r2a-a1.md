---
stage: 2
work_order: WO-01.r2a
attempt: 1
commit_sha: 9d065f64658386f1555da9fd76223c3836bee2d5
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 1002dde86d0815bca4a1e1572852f0563d8831aaaa9fe318c8c8c2f094e41d5f
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.22, "diff_audit": 0.175, "docker_build": 1.418, "isolated_suite": 21.464, "static_scan": 0.042}, "failing_reqs": ["REQ-50"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 566, "tests_failed": 1, "tests_total": 51}
receipt: review/stage-2/receipts/WO-01.r2a-a1.json
---

## DEFECTS

1. **REQ-50** — Single-component `heron` release `"2"` is accepted with `201` while the verification assertion expects `422 validation_failed`.
   Repro: fresh state; `POST /releases` `{"ecosystem":"heron","package":"badheron","version":"2","day":0}`.
   Expected (by the failing assertion): `422 validation_failed`; Actual: `201`.
   Note: ledger REQ-50 says "The release is one to five numbers separated by dots", which permits a single number, so the service behavior matches the ledger; the assertion appears inconsistent with the spec and the service should not reject `"2"`. Because the loop aborts at `"2"`, later invalid forms were not exercised.
   ```
   test_req50_heron_version_grammar
   AssertionError: 2
   assert 201 == 422
    + where 201 = <Response [201]>.status_code
   ```
