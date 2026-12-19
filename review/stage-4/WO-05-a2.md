---
stage: 4
work_order: WO-05
attempt: 2
commit_sha: dfc30db07741841eb4a287139be7312c70497051
verdict: REJECT
route: ESCALATE
reason: SIGNATURE
tests_sha256: 7e2d5fd17ebc2bc84c6288a330dd16891a3f5fab4a078b983bb0c52e0344a003
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.021, "diff_audit": 0.195, "docker_build": 0.244, "isolated_suite": 40.976, "static_scan": 0.075}, "failing_reqs": ["REQ-45"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 28, "tests_failed": 1, "tests_total": 77}
receipt: review/stage-4/receipts/WO-05-a2.json
---

## DEFECTS

1. REQ-45 — Service total post-plan quarter loss is not strictly lower than the stage-4 acceptance-aware baseline on the deterministic 3-day workload. Repro (black-box): POST /_test/reset with one deployment `d1` (criticality 5, windows [0..6]) running `app=1.0.0`, `lib=1.0.0`; publish releases `lib` [1.0.0, 2.0.0, 2.1.0], `app` [1.0.0, 1.1.0]; requirements `app 1.0.0 -> lib [1.0.0,2.0.0)`, `app 1.1.0 -> lib [2.0.0,3.0.0)`; advisories `ADV-APP` (severity 90, app [1.0.0,1.1.0)) and `ADV-LIB` (severity 80, lib [1.0.0,2.1.0)); scan; then for days 1..3 POST /plans {"day": d, "slots": 1} and carry out upgrades; compare total post-plan quarter loss to the stage-4 acceptance-aware baseline. Expected: service total loss strictly lower than baseline loss. Actual: service loss 2550, baseline loss 400; `assert svc_b < pol_b` fails (`2550 < 400`). Gate: `[failure] test_req45_beat_stage4_acceptance_aware_starting_policy (test_wo05.py:369): assert 2550 < 400`; `isolated_suite: FAIL(1)`; `mutation_smoke: SKIP`; `VERDICT: REJECT`; `ROUTE: ESCALATE`.
