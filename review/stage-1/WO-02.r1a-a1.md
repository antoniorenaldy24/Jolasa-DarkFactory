---
stage: 1
work_order: WO-02.r1a
attempt: 1
commit_sha: 9af3c91a0da93d05e3e873f3660d8bc48741de80
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 7a65f466aa826857cffa809f22198f700b0bfe23c8cbd592421b4cba40226027
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.125, "diff_audit": 0.178, "docker_build": 0.855, "isolated_suite": 11.039, "static_scan": 0.023}, "failing_reqs": ["REQ-03", "REQ-12", "REQ-24"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 292, "tests_failed": 3, "tests_total": 24}
receipt: review/stage-1/receipts/WO-02.r1a-a1.json
---

## DEFECTS

1. REQ-03 — Repro: publish an advisory with a bounded range and scan a deployment at a version outside that range, then read exposure results. Expected: no exposure for the outside-range version. Actual: the version is reported exposed. Evidence: `test_req03_exposure_iff_package_version_inside_range` (test_wo02.py:220): `assert not True + where True = any(<generator ...>)`.

2. REQ-12 — Repro: publish an advisory with `introduced`/`fixed` and scan deployments at boundary versions, then read exposures. Expected: boundary versions inside the range, including `('d1','A1')`, are exposed. Actual: `('d1','A1')` absent from `{('d2','A1'), ('d5','A2'), ('d7','A3')}`. Evidence: `test_req12_range_boundaries_and_invalid_ranges` (test_wo02.py:366): `AssertionError: assert ('d1', 'A1') in {('d2', 'A1'), ('d5', 'A2'), ('d7', 'A3')}`.

3. REQ-24 — Repro: issue a token, rotate it, then authenticate a request with the old token. Expected: old token rejected (test expects `404`). Actual: old token still accepted with HTTP `200`. Evidence: `test_req24_rotation_invalidates_old_and_new_acts` (test_wo02.py:686): `assert 200 == 404 + where 200 = <Response [200]>.status_code`.
