---
stage: 1
work_order: WO-03
attempt: 1
commit_sha: b0656320fa6480b2997b9c06368628f751d4bf22
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 6bd506f2e0e37deb53bbcc204ce7c72fcb353887d6a9ff6edb9ba73f6e1aaf7f
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.199, "diff_audit": 0.163, "docker_build": 0.905, "isolated_suite": 13.024, "static_scan": 0.021}, "failing_reqs": ["REQ-20", "REQ-35"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 325, "tests_failed": 2, "tests_total": 34}
receipt: review/stage-1/receipts/WO-03-a1.json
---

## DEFECTS

1. REQ-20 — `GET /summary` as role `feed` returns `404` instead of `403 forbidden`.
   Repro: reset state with a valid feed token, then `GET /summary` authenticated as `feed-1`.
   Expected: `403` with error code `forbidden` (feed may only publish releases/advisories and flag exploited; summary is ops-only).
   Actual: `404` (`AssertionError: ('GET', '/summary') assert 404 == 403`).
   Output: `verification.stage-1.test_wo03::test_req20_role_permission_matrix (test_wo03.py:257): AssertionError: ('GET', '/summary') assert 404 == 403  +  where 404 = <Response [404]>.status_code`

2. REQ-35 — `GET /exposures?deployment_id=d1` as `team-1` returns 100 items, test asserts 105.
   Repro: reset with deployments d1 (team t1) and d2 (team t2), publish 105 advisories matching libz 1.0.0, scan both deployments on day 1, then `GET /exposures?deployment_id=d1` as `team-1` with no `limit`.
   Expected per REQ-35: default `limit` is 100, so 100 items with `has_more: true` (the same test already asserts this default for ops); the failing assertion `len == 105` contradicts the REQ-35 default-limit rule. Service returns 100.
   Actual: `len(...) == 100`; gate reports `AssertionError: assert 100 == 105`.
   Output: `verification.stage-1.test_wo03::test_req35_exposure_filters_limits_cursor_and_errors (test_wo03.py:670): AssertionError: assert 100 == 105`
