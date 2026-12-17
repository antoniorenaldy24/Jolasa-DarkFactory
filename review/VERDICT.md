---
stage: 1
work_order: WO-04.r1a
attempt: 2
commit_sha: 1d3c65453b4e6d74e8064ce6cad5bd99e691ed80
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 991c3a7e70dc6666ff74a736d96317a778e31cc128016e39b1fd133e7307e482
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.951, "diff_audit": 0.189, "docker_build": 0.842, "isolated_suite": 12.311, "static_scan": 0.019}, "failing_reqs": ["REQ-05"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 95, "tests_failed": 1, "tests_total": 37}
receipt: review/stage-1/receipts/WO-04.r1a-a2.json
---

## DEFECTS

1. REQ-05 — Plan spends slots on upgrades that cannot close an open exposure.
   Repro: reset; deployments d1,d2 (windows [0]); releases libz 1.0.0/2.0.0 and inside 1.0.0/1.5.0; advisory A1 libz [1.0.0,2.0.0), A2 inside [1.0.0,2.0.0); scan d1 with libz 1.0.0 + inside 1.0.0, d2 with inside 1.0.0; GET plan day 7 slots 10.
   Expected: upgrades == [("d1","libz")] (inside 1.5.0 is still inside A2's range, so no inside upgrade closes an exposure).
   Actual: upgrades has 3 items instead of 1; first extra item is ("d1","inside") (also an upgrade for d2).
   Output:
   AssertionError: assert [('d1', 'libz...2', 'inside')] == [('d1', 'libz')]
     Left contains 2 more items, first extra item: ('d1', 'inside')
   Failing check: REQ-05 plan-fullness test.
