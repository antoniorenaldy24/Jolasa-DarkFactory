---
stage: 4
work_order: WO-06
attempt: 1
commit_sha: 8c2d8f1c839bd72780057608cf873e6c18e21bcd
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 381df1c9da47c0d34fc72013a3df11df73e250e6c4fd8f55bcb519ff840ab68a
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.734, "diff_audit": 0.182, "docker_build": 14.905, "isolated_suite": 36.124, "static_scan": 0.072}, "failing_reqs": ["REQ-44"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 0, "tests_failed": 1, "tests_total": 82}
receipt: review/stage-4/receipts/WO-06-a1.json
---

## DEFECTS

1. REQ-44 — Stage-3 export setup rejected by the export source. Repro on previous-stage service: reset base state, publish pkg 1.0.0/2.0.0 day 0, advisory A1 day 0, scan d1 day 1, scan d1 day 10, then `POST /deployments/d2/scans` `{"day": 1, "packages": [{"ecosystem": "plain", "package": "pkg", "version": "1.0.0"}]}`. Expected `200`; actual `409 stale_time`. The stage-3 service rejects a day-1 scan after accepting day 10, so the populated stage-3 export fixture cannot be built; subsequent REQ-44 import/replay/bounds checks never execute.
```
AssertionError: assert 409 == 200
 + where 409 = <Response [409]>.status_code
 + where <Response [409]> = scan(..., 'http://prev:8080', 'd2', 1, [('plain', 'pkg', '1.0.0')])
```
