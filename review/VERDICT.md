---
stage: 2
work_order: WO-03
attempt: 1
commit_sha: 9bbc3088365b77715077c288f4800fbd7242584f
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 768ce9dc1ef74e62c250daf70825c715921776e7a9ab86cff42a171edeb9595c
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.953, "diff_audit": 0.138, "docker_build": 0.284, "isolated_suite": 17.844, "static_scan": 0.048}, "failing_reqs": ["REQ-04", "REQ-57"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 174, "tests_failed": 2, "tests_total": 62}
receipt: review/stage-2/receipts/WO-03-a1.json
---

## DEFECTS

1. REQ-04 — Plan slot budget exceeded for shared-ecosystem upgrades.
   Repro: seed d1, d2, d3 with exposure-closing eligible upgrades of `heron libd` to `2.1`, then `POST /plans` with a `slots` budget of 2. Expected: plan upgrades consume at most `slots` slots under the shared-slot rule (same `heron libd` version shares one slot). Actual: plan returned 3 upgrades (`d1`, `d2`, `d3`, `heron libd 2.1`), violating `assert 3 <= 2`.
   Output:
   ```
   AssertionError: assert 3 <= 2
     where 3 = len([{'deployment_id': 'd1', 'ecosystem': 'heron', 'package': 'libd', 'version': '2.1'}, {'deployment_id': 'd2', ...}, {'deployment_id': 'd3', 'ecosystem': 'heron', 'package': 'libd', 'version': '2.1'}])
   ```

2. REQ-57 — Single-day freeze creation fails with 404.
   Repro: as team-2, `POST /freezes` (freeze creation) with `{"day": 11, "deployment_id": "d2", "from": 11, "until": 11}` for an existing deployment `d2`. Expected: `201` creating an inclusive single-day freeze on day 11. Actual: `404`.
   Output:
   ```
   AssertionError: assert 404 == 201
     where 404 = <Response [404]>.status_code
     where <Response [404]> = freeze(..., 'team-2', {'day': 11, 'deployment_id': 'd2', 'from': 11, 'until': 11})
   ```
