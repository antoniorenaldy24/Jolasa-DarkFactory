---
stage: 2
work_order: WO-05
attempt: 1
commit_sha: ec09149724d50730862c6b0c98145a2d067a18e5
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: bf8c0ecff75fa1e6480975ea782858b7af117e64e277871a90430ad25b661e33
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.033, "diff_audit": 0.147, "docker_build": 1.542, "isolated_suite": 77.438, "static_scan": 0.042}, "failing_reqs": ["REQ-58", "REQ-59", "REQ-60", "REQ-61", "REQ-62", "REQ-63"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 460, "tests_failed": 11, "tests_total": 75}
receipt: review/stage-2/receipts/WO-05-a1.json
---

## DEFECTS

1. REQ-58 / REQ-59 / REQ-60 / REQ-61 / REQ-62 / REQ-63 — `GET /dashboard` page script fails to parse.
   Repro: load `GET /dashboard` in the headless browser, wait for `dashboard-token`/`dashboard-open`, inspect page errors.
   Expected: page renders with required test-ids and script executes without errors.
   Actual: teardown fails with `PAGE_ERROR: Invalid or unexpected token`; no dashboard controls appear, so open/summary/filter/exposure assertions time out.
   ```
   [setup_error] ...test_req58_dashboard_served_without_token_same_host_and_testids ... "Failed: PAGE_ERROR: Invalid or unexpected token"
   [failure] ...test_req59_open_error_visibility_and_refresh_retains_token_and_filter ... "AssertionError: condition not met before timeout"
   [setup_error] ...test_req63_no_fleet_visible_before_successful_open ... "Failed: PAGE_ERROR: Invalid or unexpected token"
   ```

2. REQ-63 — fleet visibility gating before open cannot be exercised because the dashboard script aborts on parse.
   Repro: fresh `GET /dashboard` with pre-existing fleet data; wait for `dashboard-token`/`dashboard-open`.
   Expected: controls present, no `summary-*`/`exposure-*` visible before successful open.
   Actual: timeout waiting for controls; `PAGE_ERROR: Invalid or unexpected token`.
   ```
   test_wo05.py:198 -> test_wo05.py:100: AssertionError: condition not met before timeout
   ```

3. REQ-60 / REQ-61 / REQ-62 — summary decimals, ecosystem select options/filtering, and 50-row exposure rendering all fail after open due to the same page script error.
   Repro: open dashboard with ops token; read `summary-*`, `exposures-ecosystem` options, and `exposures` children.
   Expected: values match `GET /summary` and `GET /exposures`; 5 select options; first 50 rows in order.
   Actual: controls never render; `AssertionError: condition not met before timeout`.
   ```
   test_wo05.py:251 -> ...:100: AssertionError: condition not met before timeout
   test_wo05.py:278 -> ...:100: AssertionError: condition not met before timeout
   test_wo05.py:310 -> ...:100: AssertionError: condition not met before timeout
   ```
