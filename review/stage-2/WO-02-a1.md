---
stage: 2
work_order: WO-02
attempt: 1
commit_sha: fe518b793f0958fd3364590882e56771345183cc
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: 1ec620078d2973334349cba80c240ea1e4781c7257d7aeb4dc8a35aae2dbdcd5
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.134, "diff_audit": 0.121, "docker_build": 0.288, "isolated_suite": 20.998, "static_scan": 0.042}, "failing_reqs": ["REQ-29"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 56, "tests_failed": 1, "tests_total": 53}
receipt: review/stage-2/receipts/WO-02-a1.json
---

## DEFECTS

1. REQ-29 — scan rejected with 422 instead of 200; deployment package ordering not observable.
   Repro: `POST /_test/reset` (teams t1/t2, deployments d1/d2); `POST /deployments/d1/scans` with
   `{"day":4,"packages":[{"package":"zlib","version":"1.0.0","ecosystem":"wren"},{"package":"a-lib","version":"1.0.0","ecosystem":"heron"},{"package":"libz","version":"1.0.0","ecosystem":"wren"},{"package":"libz","version":"1.0.0","ecosystem":"crane"},{"package":"libz","version":"1.0.0"},{"package":"M2","version":"1.0.0","ecosystem":"crane"},{"package":"m10","version":"1.0.0","ecosystem":"heron"},{"package":"m2","version":"1.0.0","ecosystem":"heron"},{"package":"a-lib","version":"1.0.0"},{"package":"A-lib","version":"1.0.0","ecosystem":"wren"}]}`
   Expected: `200` with `deployment.packages` carrying `ecosystem` and ordered by ecosystem then package name.
   Actual: `422` validation_failed (`assert 422 == 200`, test_wo02.py line 113).
   Note: entries `M2`/`A-lib` violate the REQ-13 package-name grammar `^[a-z0-9][a-z0-9-]{0,63}$`, and all listed package/version pairs are unreleased (REQ-28 would give `409 unknown_release`); 422 is spec-consistent with REQ-13/REQ-15, so the scan fixture input appears invalid rather than the service.
