---
stage: 4
work_order: WO-02.r2a
attempt: 1
commit_sha: f41e66896d260c00aade6f8f67a6dd6473d44b0a
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 974722bddc237a37ba6ff19de108d9933e63de4c4355616f695eb94a3b633397
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.945, "diff_audit": 0.192, "docker_build": 3.269, "isolated_suite": 36.324, "static_scan": 0.07}, "failing_reqs": ["REQ-02"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 221, "tests_failed": 1, "tests_total": 66}
receipt: review/stage-4/receipts/WO-02.r2a-a1.json
---

## DEFECTS

1. REQ-02 — Historical exposure `opened_day` resets on a same-day close/reopen.
   Repro: reset; release `libz` 1.0.0/2.0.0/3.0.0 and `alpha` 1.0.0; publish `A-plain` (plain `libz` [1.0.0, 2.5.0), day 0); accept d1 scans in this order: day 19 (wren libz 1.0.0, heron alpha 1.0.0), day 10 (plain libz 3.0.0), day 15 (plain libz 2.0.0), day 5 (plain libz 2.0.0), day 10 (plain libz 2.0.0), day 15 (plain libz 3.0.0); then `GET /exposures?as_of=14` as `ops-1`.
   Expected: d1/A-plain `opened_day` == 5 (end-of-day reads show the exposure continuously open from day 5 through day 14; day 15 closes it).
   Actual: `opened_day` == 10.
   Output: `assert 10 == 5`
