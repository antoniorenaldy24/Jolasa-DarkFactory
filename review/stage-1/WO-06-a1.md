---
stage: 1
work_order: WO-06
attempt: 1
commit_sha: b351ca56ac20c8e3205a1c1b6bd1abf1528f9c3f
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 3a373736285cfa44519239c790f2d343421df69c370c25925a4ba74802584e07
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.03, "diff_audit": 0.166, "docker_build": 0.269, "isolated_suite": 15.137, "static_scan": 0.022}, "failing_reqs": ["REQ-41", "REQ-42"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 94, "tests_failed": 2, "tests_total": 43}
receipt: review/stage-1/receipts/WO-06-a1.json
---

## DEFECTS

1. REQ-41 / REQ-42 — verification.stage-1.test_wo06::test_req41_idempotency_key_required_on_every_mutation (test_wo06.py:146)
   Repro: caller feed-1 sends `POST /releases {"package":"p1","version":"1.0.0","day":0}` with `Idempotency-Key: a` (201), then `POST /advisories {"advisory_id":"A1","package":"libz",...}` with the same `Idempotency-Key: a`.
   Expected by test assertion: `201`; Actual: `409` (`idempotency_key_reuse`).
   Note: 409 matches §12/REQ-42 ("same key ... on a different path is `409 idempotency_key_reuse`"), so the test expectation conflicts with the spec; the repro reuses one key across `/releases` and `/advisories`.
   Output:
   ```
   AssertionError: assert 409 == 201
   where 409 = <Response [409]>.status_code
   where <Response [409]> = advisory(..., 'A1', 'libz', 0, k='a')
   ```

2. REQ-42 — verification.stage-1.test_wo06::test_req42_replay_refusals_scope_rotation_and_reuse (test_wo06.py:224)
   Repro: after `POST /tokens {"role":"feed","token":"feed-n","day":0}` rotates feed-1 -> feed-n (feed-1 now 401), test calls `POST /advisories {"advisory_id":"A2",...}` using stale token `feed-1` with a fresh `Idempotency-Key`.
   Expected by test assertion: `201`; Actual: `401` (old token invalidated by rotation).
   Note: 401 matches §5/REQ-24 ("caller's old token is unknown"); the test keeps using the rotated-out token.
   Output:
   ```
   assert 401 == 201
   where 401 = <Response [401]>.status_code
   ```
