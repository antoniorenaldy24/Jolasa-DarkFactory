---
stage: 2
work_order: WO-04
attempt: 1
commit_sha: 7ef2593437c6b06e2820fe02fa92ae21daf4562c
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 0297f6d3cf9381b651efd759dc48ee0443716b02fc89f69269f999712f7be4b0
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.915, "diff_audit": 0.127, "docker_build": 1.461, "isolated_suite": 18.308, "static_scan": 0.043}, "failing_reqs": ["REQ-44"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 16, "tests_failed": 2, "tests_total": 64}
receipt: review/stage-2/receipts/WO-04-a1.json
---

## DEFECTS

1. REQ-44 — test defect (not a service defect): stale-vs-duplicate precedence in the pre-export replay setup.
   Repro: on the stage-1 service, seed state, `POST /plans {"day": 7, "slots": 2}` (201), then `POST /releases {"package": "libz", "version": "1.0.0", "day": 0}` with a fresh key. Expected by REQ-09/REQ-16: `409 stale_time` (day 0 < high-water 7; stale time is checked before required state). Actual: stage-1 returns `409 stale_time`, while the REQ-44 test's first assertion wrongly expects `already_released`.
   Output:
   ```
   AssertionError: assert 'stale_time' == 'already_released'
     - already_released
     + stale_time
   ```

2. REQ-44 — test defect (not a service defect): package ordering after native stage-2 export/import.
   Repro: scan `d1` with heron, wren then plain entries, export via `GET /_test/export`, reset, `POST /_test/import`. Expected by REQ-29: `packages` ordered by ecosystem name then package name (heron, plain, wren). Actual: service returns `[('heron','libz','1.0'), ('plain','libz','1.0.0'), ('wren','libz','1.0.0')]` (correct); the REQ-44 test wrongly expects scan input order `heron, wren, plain`.
   Output:
   ```
   AssertionError: assert [('heron', ...), ...] == [('heron', ...), ...]
     At index 1 diff: ('plain', 'libz', '1.0.0') != ('wren', 'libz', '1.0.0')
   ```

All other gate phases passed (diff_audit, static_scan, docker_build, airgap_boot). The candidate's REQ-44 behavior observed above matches the ledger; the two failing assertions require a test rewrite (TEST_DEFECT) rather than service repair.
