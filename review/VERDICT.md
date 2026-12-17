---
stage: 1
work_order: WO-01
attempt: 2
commit_sha: b6b3d6319f13a9e238f2d03ace38f6596710dae4
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 11c881795138a326ff02496ca2cbdeffea84aefc0e8de35755d09ceb2fd04ae4
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.955, "diff_audit": 0.14, "docker_build": 0.758, "isolated_suite": 6.483, "static_scan": 0.019}, "failing_reqs": ["REQ-09", "REQ-11", "REQ-19", "REQ-22", "REQ-25", "REQ-26", "REQ-27", "REQ-28", "REQ-30", "REQ-36"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 42, "tests_failed": 10, "tests_total": 12}
receipt: review/stage-1/receipts/WO-01-a2.json
---

## DEFECTS

1. REQ-19 — Known wrong-role token returns `401 unauthenticated` instead of `403 forbidden`.
   Repro: reset with teams t1/team-1, feed-1, scan-1, ops-1; `POST /tokens` with `Authorization: Bearer team-1` (ops-only route) and an `Idempotency-Key`.
   Expected: `403 {"error":{"code":"forbidden"}}`. Actual: `401 unauthenticated`.
   Gate output: `test_req19_bearer_auth_required_exact_statuses (test_wo01.py:152): assert 401 == 403`

2. REQ-09 — `POST /releases` with valid feed token and missing/invalid `day` returns `401` instead of `422 validation_failed`; stale_time/high-water checks never reached.
   Repro: reset; `POST /releases` `Bearer feed-1` `{"package":"pbad","version":"1.0.0"}`.
   Expected: `422 validation_failed`. Actual: `401 unauthenticated`.
   Gate output: `test_req09_day_validation_stale_time_and_high_water (test_wo01.py:184): assert 401 == 422`

3. REQ-11, REQ-22, REQ-25, REQ-26, REQ-27 — Valid feed/ops tokens rejected `401` on version checks, token issue, release create, advisory create and exploited flag; expected `201`/`200` with documented bodies.
   Repro: `POST /releases` Bearer feed-1 `{"package":"vp0","version":"0.0.0","day":0}` -> 401 (expected 201); `POST /tokens` Bearer ops-1 -> 401 (expected 200); `POST /advisories` Bearer feed-1 -> 401 (expected 201); `POST /advisories/A1/exploited` Bearer feed-1 -> 401 (expected 201).
   Gate output: `test_wo01.py:245,274,302,337,405: assert 401 == 201/200`

4. REQ-28, REQ-30, REQ-36 — Valid scanner/ops tokens rejected `401` on scans, deployment changes and plans; expected `200`/`201`.
   Repro: `POST /deployments/d1/scans` Bearer scan-1 -> 401 (expected 200); `POST /deployments/d1/changes` Bearer ops-1 `{"day":5,"criticality":5}` -> 401 (expected 200); `POST /plans` Bearer ops-1 `{"day":7,"slots":12}` -> 401 (expected 201).
   Gate output: `test_wo01.py:441,491,541: assert 401 == 201/200`

5. REQ-17, REQ-19 (common root cause) — `POST /_test/reset` does not re-activate tokens that appeared in an earlier reset; only tokens new to the latest reset authenticate.
   Repro: reset A (feed-1/ops-1/scan-1/team-1) -> 204; reset B with new feed-9/team-9 -> 204; reset A again -> 204; `POST /releases` Bearer feed-1 `{"package":"libz","version":"1.0.0","day":0}`.
   Expected: `201`. Actual: `401 unauthenticated`. In reset B the new feed-9 returned `201`, while retained ops-1 returned `401`.
