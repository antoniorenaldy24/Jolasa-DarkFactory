---
stage: 1
work_order: WO-03.r1a
attempt: 1
commit_sha: de00caca7317bb58fba77c9add1219a4f633b504
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: a191679a718dd45668c5b4e04ed71871a68fe5468859b467fc64fec8944f0b4d
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.188, "diff_audit": 0.189, "docker_build": 0.293, "isolated_suite": 12.978, "static_scan": 0.022}, "failing_reqs": ["REQ-20"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 326, "tests_failed": 1, "tests_total": 34}
receipt: review/stage-1/receipts/WO-03.r1a-a1.json
---

## DEFECTS

1. REQ-20 — Non-ops caller denied on `GET /summary` receives 404 instead of 403.
   Repro: seed a team/deployment, then `GET /summary` with a `feed` token.
   Expected: `403` with `{"error": {"code": "forbidden"}}`.
   Actual: `404`.
   ```
   AssertionError: ('GET', '/summary') assert 404 == 403
    + where 404 = <Response [404]>.status_code
   ```
