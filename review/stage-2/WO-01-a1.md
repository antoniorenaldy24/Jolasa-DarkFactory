---
stage: 2
work_order: WO-01
attempt: 1
commit_sha: 767795ebf0b64e5f8184fecb90dcd9a81dda08e1
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: af6ea02547351b6e92ce3039500f4bdb52c4b85f06219917cdb1b5557860a5dc
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.105, "diff_audit": 0.108, "docker_build": 1.202, "isolated_suite": 19.735, "static_scan": 0.04}, "failing_reqs": ["REQ-02", "REQ-11", "REQ-47", "REQ-49", "REQ-50", "REQ-51"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 433, "tests_failed": 6, "tests_total": 51}
receipt: review/stage-2/receipts/WO-01-a1.json
---

## DEFECTS

1. **REQ-02** — After a stage-2 scan, `GET /deployments/d1` package entries include `ecosystem`, so the exact-entry assertion fails.
   Repro: reset, create team/deployment, release plain `libz 1.0.0`, scan `d1` at day 3 with `libz 1.1.0` and `other 1.0.0`, then `GET /deployments/d1`.
   Expected: `{"package": "libz", "version": "1.1.0"}` present in `deployment.packages`.
   Actual: entries are `{"ecosystem": "plain", "package": "libz", "version": "1.1.0"}` and `{"ecosystem": "plain", "package": "other", "version": "1.0.0"}`, so the exact dict is absent.
   ```
   AssertionError: assert {'package': 'libz', 'version': '1.1.0'} in [{'ecosystem': 'plain', 'package': 'libz', 'version': '1.1.0'}, {'ecosystem': 'plain', 'package': 'other', 'version': '1.0.0'}]
   ```

2. **REQ-47** — Exposure `fix_by` is wrong for a heron advisory (severity 50, likelihood 10, published day 0) opened by a day-1 scan at `1.9`.
   Repro: release heron `libz 1.9` and `2.0` day 0; advisory `A1` ranges `[1.9, 2.0)` day 0; scan `d1` day 1 with `libz 1.9` heron; `GET /exposures`.
   Expected: `fix_by == 31` (with `opened_day: 1`); Actual: `fix_by == 91`.
   ```
   AssertionError: assert {'advisory_id...': False, ...} == {'advisory_id...': False, ...}
   Differing items: {'fix_by': 91} != {'fix_by': 31}
   ```

3. **REQ-11** — Releasing an equivalent wren version after a build-metadata spelling is rejected instead of accepted.
   Repro: release wren `libz 1.0.0+` + 58 `a` chars at day 0 (201), then release wren `libz 1.0.0` at day 0.
   Expected: `201`; Actual: `409`.
   ```
   AssertionError: assert 409 == 201
   where <Response [409]> = release(..., 'libz', '1.0.0', 0, 'wren')
   ```

4. **REQ-49** — Valid wren pre-release bounds are rejected in an advisory range.
   Repro: release wren `libz` versions in the documented chain, then create advisory range `introduced: 1.0.0-alpha.1`, `fixed: 1.0.0-alpha.beta`.
   Expected: `201`; Actual: `422`.
   ```
   AssertionError: ('1.0.0-alpha.1', '1.0.0-alpha.beta')
   assert 422 == 201
   where <Response [422]> = advisory(..., 'libz', [...], 50, 0, 'wren')
   ```

5. **REQ-50, REQ-51** — Heron grammar accepts an invalid version, and heron ordering misplaces epoch versions.
   Repro (grammar): release an invalid heron suffix form (e.g. `2.0rc01`); Expected `422 validation_failed`, Actual `201`.
   Repro (ordering): publish heron chain through `2.0` and `1!0.3`, scan `d1` at `1.0a1` heron, create plan day+1; Expected upgrade `1.0a2` (lowest newer fix), Actual `1!0.3`.
   ```
   AssertionError: 2 assert 201 == 422
   AssertionError: assert '1!0.3' == '1.0a2'
   ```
