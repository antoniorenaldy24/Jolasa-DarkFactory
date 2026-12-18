---
stage: 2
work_order: WO-05
attempt: 2
commit_sha: e7922c833c9b9420284a50beb06591cb70ab1cc1
verdict: REJECT
route: REPAIR
reason: NONE
tests_sha256: bf8c0ecff75fa1e6480975ea782858b7af117e64e277871a90430ad25b661e33
exit_codes: {"airgap_boot": 0, "diff_audit": 0, "docker_build": 0, "isolated_suite": 1, "mutation_smoke": null, "sla_probe": null, "static_scan": 0}
metrics: {"durations_s": {"airgap_boot": 2.207, "diff_audit": 0.143, "docker_build": 1.506, "isolated_suite": 77.882, "static_scan": 0.044}, "failing_reqs": ["REQ-59", "REQ-60", "REQ-61", "REQ-62", "REQ-63"], "mutant_details": {}, "mutants": {}, "mutation": "ok", "organizer_checks_ok": true, "requests_seen": 460, "tests_failed": 10, "tests_total": 75}
receipt: review/stage-2/receipts/WO-05-a2.json
---

## DEFECTS

1. REQ-59, REQ-63 — `/dashboard` client script throws an uncaught error on load, so the page never becomes interactive.
   Repro: load `GET /dashboard` in a browser (no token), then open with a non-ops token, then with the ops token; observe the page console/DOM.
   Expected: page loads with no uncaught JS error; `dashboard-error` shows a message on a bad token and is hidden on success; no `summary-*`/`exposure-*` is visible before a successful open; controls open/refresh work.
   Actual: uncaught page error `Cannot set properties of null (setting 'textContent')`; the open/error/refresh state never updates and the assertions time out.
   Output:
   ```
   [failure] test_req63_no_fleet_visible_before_successful_open: AssertionError: condition not met before timeout
   [setup_error] test_req63_no_fleet_visible_before_successful_open: Failed: PAGE_ERROR: Cannot set properties of null (setting 'textContent')
   [failure] test_req59_open_error_visibility_and_refresh_retains_token_and_filter: AssertionError: condition not met before timeout
   [setup_error] test_req59_open_error_visibility_and_refresh_retains_token_and_filter: Failed: PAGE_ERROR: Cannot set properties of null (setting 'textContent')
   ```

2. REQ-60, REQ-61, REQ-62 — after a successful open, summary fields, ecosystem filter and exposure rows never render because the same page script error aborts the render path.
   Repro: seed fleet data, load `GET /dashboard`, enter the ops token, click `dashboard-open`, inspect `summary-*`, `exposures-ecosystem` and `exposures` children.
   Expected: `summary-day`, `summary-open-exposures`, `summary-overdue`, `summary-exploited-open`, `summary-risk` show plain decimals matching `GET /summary`; `exposures-ecosystem` has the 5 option values and filters rows; `exposures` shows the first 50 API-ordered rows with `exposure-*` field test-ids and state precedence.
   Actual: the open handler fails with `Cannot set properties of null (setting 'textContent')`; no summary or exposure content appears and all assertions time out.
   Output:
   ```
   [failure] test_req60_summary_fields_match_api_as_plain_decimals: AssertionError: condition not met before timeout
   [setup_error] test_req60_summary_fields_match_api_as_plain_decimals: Failed: PAGE_ERROR: Cannot set properties of null (setting 'textContent')
   [failure] test_req61_ecosystem_select_options_and_filtering: AssertionError: condition not met before timeout
   [setup_error] test_req61_ecosystem_select_options_and_filtering: Failed: PAGE_ERROR: Cannot set properties of null (setting 'textContent')
   [failure] test_req62_exposure_rows_first_50_order_fields_and_state_precedence: AssertionError: condition not met before timeout
   [setup_error] test_req62_exposure_rows_first_50_order_fields_and_state_precedence: Failed: PAGE_ERROR: Cannot set properties of null (setting 'textContent')
   ```
