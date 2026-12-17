---
stage: 1
work_order: WO-01
attempt: 3
commit_sha: 6058850cd1d8e192b8274f329df83b00b3e4658d
verdict: REJECT
route: ESCALATE
reason: ATTEMPTS
tests_sha256: 11c881795138a326ff02496ca2cbdeffea84aefc0e8de35755d09ceb2fd04ae4
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.971, "diff_audit": 0.139, "docker_build": 0.781, "isolated_suite": 6.667, "static_scan": 0.02}, "failing_reqs": ["REQ-17"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 189, "tests_failed": 1, "tests_total": 12}
receipt: review/stage-1/receipts/WO-01-a3.json
---

## DEFECTS

1. REQ-17 — `test_req17_reset_replaces_state_and_invalid_preserves` fails after the second reset.
   Repro: `POST /_test/reset` with base body (`feed_token: feed-1`, `scanner_token: scan-1`, `ops_token: ops-1`) → `204`; `POST /releases` with `feed-1` `{"package":"libz","version":"1.0.0","day":0}` → `201`; `POST /_test/reset` with fresh body (teams `t9`, deployments `d9`, `feed_token: feed-9`, `ops_token` left as `ops-1`) → `204`; `GET /advisories/KEEP1` with `Authorization: Bearer ops-1`.
   Expected: `401 unauthenticated` (test treats the pre-reset token as invalidated). Actual: `404` — the fresh reset body still carries `ops_token: ops-1`, so the token remains valid and the removed advisory yields `404`.
   ```
   FAILED test_req17_reset_replaces_state_and_invalid_preserves
   line 119: assert 404 == 401
    +  where 404 = <Response [404]>.status_code
   ```
