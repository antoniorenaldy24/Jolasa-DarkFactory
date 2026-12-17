---
stage: 1
work_order: WO-04
attempt: 1
commit_sha: e98dd98200d923082c88773743a38948ecee724f
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: a49bb5ed0b1e6809fc9a02e60c133869c935d2d3b7624ee319ac5474326e9bde
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.99, "diff_audit": 0.142, "docker_build": 0.874, "isolated_suite": 12.81, "static_scan": 0.02}, "failing_reqs": ["REQ-04", "REQ-05"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 61, "tests_failed": 2, "tests_total": 37}
receipt: review/stage-1/receipts/WO-04-a1.json
---

## DEFECTS

1. **REQ-04** — Plan for day 2 selects no upgrades for deployments with windows [0]/[0,1]. Repro: reset with d1 windows [0], d2 windows [1], d3 windows [0,1]; publish liba 1.0.0/1.5.0/2.0.0 and libd 1.0.0/1.1.0 with advisories covering 1.0.0; scan d1/d2/d3 on day 1; ops `POST /plans {"day": 2, "slots": 10}`. Expected per failing check: upgrades include `("d1","liba")` and `("d3","libd")`. Actual: `upgrades == []`.
   ```
   AssertionError: assert ('d1', 'liba') in []
   ```
   Ledger note: REQ-10 says a day is in a window when `d mod 7` is listed; day 2 has `2 mod 7 = 2`, so no listed window includes it. The service result matches REQ-10; this fixture expectation conflicts with it.

2. **REQ-05** — Plan with day 2 and slots 2 selects zero upgrades where the check expects two. Repro: reset deployments d1..d6 with windows [0]; publish libz 1.0.0/2.0.0 and advisory on 1.0.0; scan d1..d5 with libz 1.0.0 and d6 with harmless 1.0.0 on day 1; ops `POST /plans {"day": 2, "slots": 2}`. Expected per failing check: `len(upgrades) == 2`. Actual: `len(upgrades) == 0`.
   ```
   assert 0 == 2
    +  where 0 = len([])
   ```
   Ledger note: same REQ-10 conflict; windows [0] do not include day 2, so no deployment is eligible and the empty plan matches the ledger.
