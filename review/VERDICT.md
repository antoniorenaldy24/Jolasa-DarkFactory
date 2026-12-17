---
stage: 1
work_order: WO-03.r1a
attempt: 2
commit_sha: 4f18969d7f0056dff10bd0415c8b52966e5c164a
verdict: REJECT
route: ESCALATE
reason: SIGNATURE
tests_sha256: a191679a718dd45668c5b4e04ed71871a68fe5468859b467fc64fec8944f0b4d
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.187, "diff_audit": 0.191, "docker_build": 0.936, "isolated_suite": 12.684, "static_scan": 0.022}, "failing_reqs": ["REQ-20"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 327, "tests_failed": 1, "tests_total": 34}
receipt: review/stage-1/receipts/WO-03.r1a-a2.json
---

## DEFECTS

1. **REQ-20** — Feed caller is allowed to report scans.
   - Repro: reset with a feed token `feed-1` and deployment `d1`; then send `POST /deployments/d1/scans` with `Authorization: Bearer feed-1` and body `{"day": 2, "packages": []}`.
   - Expected: `403 forbidden` (only scanner may report scans).
   - Actual: `200`, scan accepted.
   - Output:
     ```
     AssertionError: ('POST', '/deployments/d1/scans') assert 200 == 403
      +  where 200 = <Response [200]>.status_code
     ```
