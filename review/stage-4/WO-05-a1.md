---
stage: 4
work_order: WO-05
attempt: 1
commit_sha: f37be5137e556089792bfb52b79c760caa8372dd
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 7e2d5fd17ebc2bc84c6288a330dd16891a3f5fab4a078b983bb0c52e0344a003
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.003, "diff_audit": 0.175, "docker_build": 3.693, "isolated_suite": 41.491, "static_scan": 0.073}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 28, "tests_failed": 1, "tests_total": 77}
receipt: review/stage-4/receipts/WO-05-a1.json
---

## DEFECTS

1. REQ-45 — Service quarter loss is worse than the stage-4 acceptance-aware baseline on a valid 3-day workload. Repro (black-box): seed a 3-day workload with one deployment `d1` (criticality 5, windows [0..6]) running `app=1.0.0`, `lib=1.0.0`; packages `lib` [1.0.0, 2.0.0, 2.1.0], `app` [1.0.0, 1.1.0]; dependencies `app 1.0.0 -> lib 1.0.0..2.0.0`, `app 1.1.0 -> lib 2.0.0..3.0.0`; advisories `ADV-APP` (sev 90, affects `app 1.0.0..1.1.0`) and `ADV-LIB` (sev 80, affects `lib 1.0.0..2.1.0`); no accepted exposures. Run the service's daily plans and the stage-4 acceptance-aware baseline over 3 days, carry out each plan, and compare total post-plan quarter loss. Expected: service total post-plan quarter loss strictly lower than baseline loss. Actual: service loss 2550, baseline loss 400; assertion `svc_b < pol_b` fails (`2550 < 400` false). Gate output: `[failure] test_req45_beat_stage4_acceptance_aware_starting_policy: assert 2550 < 400`; `isolated_suite: FAIL(1)`; `mutation_smoke: SKIP`; `VERDICT: REJECT`; `ROUTE: REPAIR`.
