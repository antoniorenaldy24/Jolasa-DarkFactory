---
stage: 1
work_order: WO-01
attempt: 1
commit_sha: 75a387ab39fe3a1c29895a400d478b55c7a2ce8b
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 11c881795138a326ff02496ca2cbdeffea84aefc0e8de35755d09ceb2fd04ae4
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.048, "diff_audit": 0.144, "docker_build": 0.77, "isolated_suite": 6.732, "static_scan": 0.022}, "failing_reqs": ["REQ-17", "REQ-36"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 177, "tests_failed": 2, "tests_total": 12}
receipt: review/stage-1/receipts/WO-01-a1.json
---

## DEFECTS

1. REQ-17 — Reset does not invalidate a previously issued ops token (or returns wrong error for removed advisory).
   Repro: `POST /_test/reset` with `{"teams":[{"team_id":"t1","token":"team-1"}],"deployments":[...],"feed_token":"feed-1","scanner_token":"scan-1","ops_token":"ops-1"}`, create release+advisory `KEEP1`, then reset with fresh body (`teams` t9, `feed_token` feed-9, same `ops_token` "ops-1"), then `GET /advisories/KEEP1` with `Authorization: Bearer ops-1`.
   Expected: `401` (`unauthenticated`) — advisory state/token from prior reset is gone.
   Actual: `404` — old advisory lookup resolves past auth and returns not-found.
   Output:
   `assert 404 == 401`
   `where 404 = <Response [404]>.status_code`

2. REQ-36 — Repeat plan for an already-planned day reports `stale_time` instead of `already_planned`.
   Repro: reset, create plan day 7 slots 12 (`201`), plan day 8 slots 0 (`201`), plan day 9 slots 1000 (`201`), then `POST /plans {"day": 7, "slots": 3}` with ops token.
   Expected: `409` with `error.code == "already_planned"` (day 7 already has a plan).
   Actual: `409` with `error.code == "stale_time"`.
   Output:
   `AssertionError: assert 'stale_time' == 'already_planned'`
   `- already_planned   + stale_time`
