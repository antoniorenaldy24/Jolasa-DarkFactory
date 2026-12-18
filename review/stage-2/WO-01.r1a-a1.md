---
stage: 2
work_order: WO-01.r1a
attempt: 1
commit_sha: 91f17195bdc9c8cde6704911e66e972aefc22d0e
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 81ff99fc689a5bf10de49406c7721e29f3c03ad7a1e646213fd086270b68e983
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.2, "diff_audit": 0.152, "docker_build": 0.293, "isolated_suite": 20.434, "static_scan": 0.04}, "failing_reqs": ["REQ-50", "REQ-51"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 556, "tests_failed": 2, "tests_total": 51}
receipt: review/stage-2/receipts/WO-01.r1a-a1.json
---

## DEFECTS

1. REQ-50 — `heron` release grammar accepts single-component version `"2"`.
   Repro: `POST /releases` `{"ecosystem":"heron","package":"badheron","version":"2","day":0}` on fresh state → expected `422 validation_failed`; actual `201`.
   ```
   test_req50_heron_version_grammar
   AssertionError: 2
   assert 201 == 422
    + where 201 = <Response [201]>.status_code
   ```

2. REQ-51 — `heron` exposure range `[2.0, 1!0.3)` incorrectly omits deployed `1.0.1`.
   Repro: release `libz` heron `1.0.1`, `2.0`, `1!0.3`; create advisory `HEP` introduced `2.0` fixed `1!0.3`; scan `d1` with heron `libz` `1.0.1` → expected `HEP` in `GET /exposures` for `d1`; actual absent (`{'H08'}`).
   ```
   test_req51_heron_ordering_and_equivalence
   AssertionError: assert 'HEP' in {'H08'}
   ```
