---
stage: 3
work_order: WO-03
attempt: 1
commit_sha: e4b315753776b10f868079c535b38680d829cc6b
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: e67dbde032eb4e76962b91d4c2cdae234a8859711cadf08bb000d474bab541c4
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.927, "diff_audit": 0.119, "docker_build": 1.917, "isolated_suite": 28.699, "static_scan": 0.053}, "failing_reqs": ["REQ-05"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 81, "tests_failed": 1, "tests_total": 64}
receipt: review/stage-3/receipts/WO-03-a1.json
---

## DEFECTS

1. REQ-05 — Grouped-slot fullness does not add dependency-compatible same-deployment sets for every deployment sharing the slots.
   Repro (black-box): POST /_test/reset with three identical wren deployments d1,d2,d3; POST /releases libz 1.0.0 and 1.5.0; app 1.0.0 requires libz [1.0.0,2.0.0), app 2.0.0 requires libz [1.5.0,2.0.0); advisory A1 on app [1.0.0,2.0.0); scan each deployment with wren app 1.0.0 + libz 1.0.0; POST plan day 8 slots 2.
   Expected: plan has 6 upgrades: d1,d2,d3 each to app 2.0.0 + libz 1.5.0 (2 slot groups <= 2 slots).
   Actual: plan has only d1's 2 upgrades; d2 and d3 sets omitted.
   Output:
   ```
   AssertionError: assert {('d1','wren','app','2.0.0'),('d1','wren','libz','1.5.0')} == {all six}
     Extra items in the right set:
       ('d2','wren','libz','1.5.0') ('d2','wren','app','2.0.0')
       ('d3','wren','libz','1.5.0') ('d3','wren','app','2.0.0')
   ```
