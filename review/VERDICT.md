---
stage: 3
work_order: WO-01
attempt: 1
commit_sha: 7eb4d392227ecb258166fb795fab78377f274ec0
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: d804246904a3dee008b6d8422fd4cf1ada1b6d924b3d30755be94452b0b49647
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.701, "diff_audit": 0.09, "docker_build": 1.748, "isolated_suite": 23.367, "static_scan": 0.046}, "failing_reqs": ["REQ-64"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 39, "tests_failed": 1, "tests_total": 60}
receipt: review/stage-3/receipts/WO-01-a1.json
---

## DEFECTS

1. REQ-64 — Requirement-hold semantics not applied to plan eligibility.
   Repro (black-box, fresh reset): release `libz` 1.0.0/1.1.0/1.2.0/1.3.0/2.0.0 (plain, day 0); release `app` 1.0.0 with `requires: [{package: "libz", range: {introduced: "1.2.0", fixed: "2.0.0"}}]`; publish advisory `A1` on `libz` `[1.0.0, 3.0.0)`; scan `d1` day 1 with `app 1.0.0` and `libz 1.0.0`; `POST /plans` `{day: 7, slots: 1}` as ops.
   Expected: `201`, plan with one upgrade `d1` plain `libz` `1.2.0` (the oldest in-range version satisfying `app`'s requirement).
   Actual: `201`, plan upgrades is `[]` (no upgrade offered despite `libz 1.2.0` satisfying the requirement).
   Gate output:
   ```
   isolated_suite: FAIL(1)
   [failure] test_req64_requirement_holds_absent_bounds_installed_release_and_plan_eligibility: assert 0 == 1  +  where 0 = len([])
   ```
