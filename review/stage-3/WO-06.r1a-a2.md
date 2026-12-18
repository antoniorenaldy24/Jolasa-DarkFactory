---
stage: 3
work_order: WO-06.r1a
attempt: 2
commit_sha: b968863ceb258caa69564557c9a978db028b72ac
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: cdebd1e860f5b64897614b24135b399646e12d860732dc193d9c22c5091dfbe6
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.156, "diff_audit": 0.19, "docker_build": 0.253, "isolated_suite": 35.817, "static_scan": 0.063}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 167, "tests_failed": 2, "tests_total": 77}
receipt: review/stage-3/receipts/WO-06.r1a-a2.json
---

## DEFECTS

1. **REQ-45** — Coordinated-set fallback selects a 3-upgrade set instead of the fewest-upgrade set.

   **Repro (black-box):** `POST /_test/reset` with team `t1` and deployment `d1` (criticality 3, windows `[0,1,2,3,4,5,6]`); publish `plain` releases `lib` `{1.0.0,2.0.0}`, `mid` `{1.0.0,2.0.0}`, `app` `{1.0.0,1.1.0,1.2.0}` where `app 1.0.0` requires `lib [1.0.0,2.0.0)` and `mid [1.0.0,2.0.0)`, `app 1.1.0` requires `lib [2.0.0,3.0.0)` and `mid [2.0.0,3.0.0)`, `app 1.2.0` requires `lib [2.0.0,3.0.0)`; publish advisory `A-APP` for `app [1.0.0,1.1.0)` severity 50; scan `d1` day 1 with `app 1.0.0`, `lib 1.0.0`, `mid 1.0.0`; `POST /plans {"day":1,"slots":3}`.

   **Expected:** `201` with exactly 2 upgrades: `app 1.2.0` and `lib 2.0.0` (fewest-upgrade rule-3-allowed set closing `A-APP`; no `mid` upgrade).

   **Actual:** `201` with 3 upgrades: `app 1.1.0`, `lib 2.0.0`, `mid 2.0.0`.

   **Gate output:**

   ```
   AssertionError: assert 3 == 2
    + where 3 = len([{'deployment_id': 'd1', ..., 'package': 'app', 'version': '1.1.0'},
   {'deployment_id': 'd1', ..., 'package': 'lib', 'version': '2.0.0'},
   {'deployment_id': 'd1', ..., 'package': 'mid', 'version': '2.0.0'}])
   ```

2. **REQ-45** — Individual walk does not choose the oldest rule-3-allowed closing version and instead returns a two-upgrade set.

   **Repro (black-box):** `POST /_test/reset` with team `t1` and deployment `d1` (criticality 3, windows `[0,1,2,3,4,5,6]`); publish `plain` releases `lib` `{1.0.0,2.0.0}`, `app` `{1.0.0,1.1.0,1.2.0}` where `app 1.0.0` requires `lib [1.0.0,2.0.0)`, `app 1.1.0` requires `lib [2.0.0,3.0.0)`, `app 1.2.0` requires `lib [1.0.0,2.0.0)`; publish advisory `A-APP` for `app [1.0.0,1.1.0)` severity 50; scan `d1` day 1 with `app 1.0.0`, `lib 1.0.0`; `POST /plans {"day":1,"slots":3}`.

   **Expected:** `201` with exactly 1 upgrade: `app 1.2.0` (oldest closing version rule 3 permits alone; `app 1.1.0` is ineligible alone because its `lib >= 2.0.0` requirement is unmet).

   **Actual:** `201` with 2 upgrades: `app 1.1.0` and `lib 2.0.0`.

   **Gate output:**

   ```
   AssertionError: assert 2 == 1
    + where 2 = len([{'deployment_id': 'd1', ..., 'package': 'app', 'version': '1.1.0'},
   {'deployment_id': 'd1', ..., 'package': 'lib', 'version': '2.0.0'}])
   ```
