---
stage: 3
work_order: WO-01
attempt: 2
commit_sha: 85bd6d29a3fa54f0395682e61cd49f3092094315
verdict: REJECT
route: ESCALATE
reason: SIGNATURE
tests_sha256: d804246904a3dee008b6d8422fd4cf1ada1b6d924b3d30755be94452b0b49647
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.989, "diff_audit": 0.113, "docker_build": 1.829, "isolated_suite": 27.562, "static_scan": 0.058}, "failing_reqs": ["REQ-64"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 63, "tests_failed": 1, "tests_total": 60}
receipt: review/stage-3/receipts/WO-01-a2.json
---

## DEFECTS

1. REQ-64 — Requirement-hold semantics not applied to plan eligibility.
   - Repro (black-box): reset; POST /releases app 1.0.0 day0; POST /releases app 2.0.0 day0 requires [{package:"libz",range:{introduced:"1.2.0",fixed:"2.0.0"}}]; POST /releases libz 1.3.0 day0; POST /advisories {advisory_id:"A1",package:"app",ranges:[{introduced:"1.0.0",fixed:"3.0.0"}],severity:50,likelihood:10,day:0}; POST /scans d1 {day:8,packages:[{package:"app",version:"1.0.0"},{package:"libz",version:"1.3.0"}]}; POST /plans {day:9,slots:1}.
   - Expected: 201 with one upgrade (deployment d1, plain, app, 2.0.0), because libz 1.3.0 is inside [1.2.0, 2.0.0) and the requirement holds.
   - Actual: 201 with `plan.upgrades == []` (len 0 != 1).
   - Gate output:
     ```
     isolated_suite: FAIL(1)
     test_req64_requirement_holds_absent_bounds_installed_release_and_plan_eligibility
     test line 307: assert 0 == 1  +  where 0 = len([])
     ```
