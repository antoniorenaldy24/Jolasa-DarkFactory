---
stage: 4
work_order: WO-02
attempt: 1
commit_sha: 255474c2ee92779aea11cc1e5e58ed4ed0787152
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: b3a716b733293bcfc465e244a9c60f70108403a6b085a608d8a0c32db9a08fa7
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.982, "diff_audit": 0.135, "docker_build": 3.164, "isolated_suite": 35.864, "static_scan": 0.071}, "failing_reqs": ["REQ-02", "REQ-06", "REQ-29", "REQ-32", "REQ-67"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 80, "tests_failed": 5, "tests_total": 67}
receipt: review/stage-4/receipts/WO-02-a1.json
---

## DEFECTS

1. REQ-02 — scan of an unreleased ecosystem/version pair rejected with 409; test expected 200.
   Repro: reset; releases wren/libz/1.0.0, plain/libz/2.0.0, plain/libz/3.0.0, heron/alpha/1.0.0; scans d1 day19 (wren/libz/1.0.0, heron/alpha/1.0.0), day10 (plain/libz/3.0.0), then day15 (plain/libz/1.0.0).
   Expected (test): `200`. Actual: `409` (`unknown_release`; plain/libz/1.0.0 was never released — only wren/libz/1.0.0 — and REQ-02 keeps prior scan validation / REQ-46 ecosystem identity).
   Gate: `verification.stage-4.test_wo02::test_req02_deployment_installed_software_by_moment_and_late_scans` (`test_wo02.py:129`) `AssertionError: assert 409 == 200`.

2. REQ-06 — `known` cutoff omits the A90 exposure at `as_of=11, known=13`.
   Repro: reset; release plain libz 1.0.0/2.0.0 day0; advisories A90(90), A89(89), A69(69), A39(39), A0(0), A-PRE(39) day0; amend A-PRE day5 sev90; scan d1 day10 libz1.0.0; change d1 day11 crit5; amend A90 day12 sev69; amend A89 day14 sev39; scan d1 day11 libz2.0.0; `GET /exposures?as_of=11&known=13`.
   Expected: `(d1,A90)` present, `opened_day=10`, `fix_by=17` (the day11 scan was accepted after the first day>13 request, so `known=13` excludes it; severity on day11 is 90).
   Actual: `(d1,A90)` absent.
   Gate: `verification.stage-4.test_wo02::test_req06_fix_by_tracks_read_day_severity_amendments_and_known` (`test_wo02.py:261`) `KeyError: ('d1', 'A90')`.

3. REQ-29 — backdated deployment change day10 after day20 rejected with 409; test expected 200.
   Repro: reset; `POST /deployments/d1/changes` day20 `{"criticality":5,"windows":[0,2,4]}` (200); then day10 `{"criticality":2,"windows":[1,3]}`.
   Expected (test): `200`. Actual: `409` (`stale_time`; REQ-09 keeps §3 high-water rule for non-scan requests — stage 4's 14-day backdating applies only to scans).
   Gate: `verification.stage-4.test_wo02::test_req29_deployment_as_of_reconstruction_settings_packages_and_last_scan` (`test_wo02.py:278`) `AssertionError: assert 409 == 200`.

4. REQ-32 — `as_of=4` above highest accepted day 2 rejected with 422; test expected 200.
   Repro: reset; release libz 1.0.0/2.0.0 day0; advisory A1 day0; scan d1 day2 libz1.0.0 (200); `GET /exposures?as_of=4` as ops.
   Expected (test): `200` with `(d1,A1)` `opened_day=2`. Actual: `422 validation_failed` (`as_of` must be 0..highest accepted day, per stage-3 Reading the past / REQ-35; highest accepted day is 2).
   Gate: `verification.stage-4.test_wo02::test_req32_exposure_lifetime_opened_day_recurrence_and_same_day_events` (`test_wo02.py:354`) `assert 422 == 200`.

5. REQ-67 — exposure row at `as_of=5` lacks the `accepted_until` field.
   Repro: reset; release libz 1.0.0/2.0.0 day0; advisory A1 sev50 day0; scan d1 day5 libz1.0.0; amend A1 day5 sev60; exploit A1 `{day:5,since:5}`; accept d1/A1 `{until:9,day:5}` (201); amend A1 day5 sev80; `GET /exposures?as_of=5`.
   Expected: `(d1,A1)` has `opened_day=5`, `fix_by=35`, `exploited=true`, `accepted_until=9` (REQ-69: every exposure record carries `accepted_until`; acceptance from day5 covers day5).
   Actual: row has opened_day/fix_by/exploited but no `accepted_until` key.
   Gate: `verification.stage-4.test_wo02::test_req67_day_then_acceptance_order_same_day_and_late_knowledge` (`test_wo02.py:414`) `KeyError: 'accepted_until'`.
