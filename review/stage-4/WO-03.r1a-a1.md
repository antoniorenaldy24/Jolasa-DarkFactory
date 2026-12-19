---
stage: 4
work_order: WO-03.r1a
attempt: 1
commit_sha: 8d5f8870716359f39a1056992d7bcbe183d4d05e
verdict: REJECT
route: ESCALATE
reason: SIGNATURE
tests_sha256: e607e8983d26a91f763ba514356d666446dedae53e4a57c5595044a07c46cad5
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 1.918, "diff_audit": 0.187, "docker_build": 0.233, "isolated_suite": 37.496, "static_scan": 0.075}, "failing_reqs": ["REQ-35", "REQ-38", "REQ-39", "REQ-69"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 78, "tests_failed": 4, "tests_total": 74}
receipt: review/stage-4/receipts/WO-03.r1a-a1.json
---

## DEFECTS

All four isolated-suite failures are test expectation defects, not service defects: in each case the candidate's `422` matches the ledger's validation rules, while the test expects `200`.

1. REQ-35 — `known < as_of` is invalid per ledger. Repro: after history with highest accepted day 8, ops `GET /exposures?as_of=4&known=2`. Ledger REQ-35 requires `known` in `[as_of, highest accepted day]`; `known=2 < as_of=4` must be `422 validation_failed`. Expected per ledger: `422 validation_failed`. Actual: `422` (spec-correct). Suite asserts `200` (and contradicts its own REQ-39 case asserting `known < as_of` is `422`). Gate: `assert 422 == 200`.

2. REQ-38 — `as_of` above highest accepted day is invalid. Repro: events accepted only through exploit day 3 (highest accepted day 3), ops `GET /summary?as_of=5`. Shared `as_of` validation (REQ-29/35/39: day 0 through highest accepted day) requires `422 validation_failed`. Expected per ledger: `422 validation_failed`. Actual: `422` (spec-correct). Suite asserts `200`. Gate: `assert 422 == 200`.

3. REQ-39 — `known < as_of` is invalid per ledger. Repro: after history with highest accepted day 8, ops `GET /summary?as_of=4&known=2`. Ledger REQ-35/39 requires `known` in `[as_of, highest accepted day]`; expected `422 validation_failed`, actual `422` (spec-correct). Suite asserts `200`. Gate: `assert 422 == 200`.

4. REQ-69 — `as_of` above highest accepted day is invalid. Repro: acceptances accepted at days 2, 4, 6 (highest accepted day 6), then ops `GET /summary?as_of=7` and `as_of=8`. Expected per shared `as_of` rule: `422 validation_failed`; actual `422` (spec-correct). Suite loop over days 2..8 asserts `200`. Gate: `assert 422 == 200`.
