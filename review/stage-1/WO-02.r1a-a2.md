---
stage: 1
work_order: WO-02.r1a
attempt: 2
commit_sha: 6fff228e40247ced43a878274db2c4374469fd93
verdict: REJECT
route: ESCALATE
reason: SIGNATURE
tests_sha256: 7a65f466aa826857cffa809f22198f700b0bfe23c8cbd592421b4cba40226027
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.175, "diff_audit": 0.191, "docker_build": 0.862, "isolated_suite": 11.57, "static_scan": 0.02}, "failing_reqs": ["REQ-03", "REQ-12", "REQ-24"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 292, "tests_failed": 3, "tests_total": 24}
receipt: review/stage-1/receipts/WO-02.r1a-a2.json
---

## DEFECTS

1. REQ-03 — Stale exposure survives when a newer scan removes the package.
   Repro: reset with d1, release pkgx 1.0.0, advisory A-OTHER pkgx [1.0.0,2.0.0), scan d1 day1 [(pkgx,1.0.0)], then scan d1 day2 [(pkgx,2.0.0)]; GET /exposures.
   Expected: no exposure for d1 (latest scan 2.0.0 is outside the range).
   Actual: an exposure for d1 remains in the response.
   ```
   assert not any(e["deployment_id"] == "dx" for e in open_exposures(...)["exposures"])
   assert not True
   ```

2. REQ-12 — Expected range exposure missing for d1/A1 after subsequent scan.
   Repro: scan d1 day1 [(pa,1.0.0)], scan d1 day2 [(pc,1.0.0)]; GET /exposures; check (d1,A1) with advisory A1 pa [1.0.0,2.0.0).
   Expected: ("d1","A1") present in exposure pairs.
   Actual: pairs = {('d2','A1'), ('d5','A2'), ('d7','A3')}; ("d1","A1") absent.
   ```
   AssertionError: assert ('d1', 'A1') in {('d2', 'A1'), ('d5', 'A2'), ('d7', 'A3')}
   ```

3. REQ-24 — Team token can read another team's deployment instead of 404.
   Repro: reset with t1->d1, t2->d2; rotate t1 token to team-1b; GET /exposures?deployment_id=d2 with team-1b.
   Expected: 404 not_found (deployment not owned by caller).
   Actual: 200 with exposure data.
   ```
   assert new_team_wrong.status_code == 404
   assert 200 == 404
   ```
