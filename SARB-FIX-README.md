# South Africa regulator outage fix

This patch changes temporary network and HTTP failures from South African regulator websites into warnings.
The daily workflow keeps the last successful snapshot instead of ending with a red failure.

It deliberately does **not** hide parser errors, malformed data, suspicious removals, or other processing faults.

## Apply

From the root of the `licence-tracker` repository:

```sh
git apply sarb-transient-outage-fix.patch
python -m pytest -q tests/test_tracker.py::test_za_regulator_connection_failure_retains_last_snapshot tests/test_tracker.py::test_za_fsca_link_manual_files_and_finma_fintech tests/test_tracker.py::test_source_waiting_is_warning_not_failed_run
```

Commit and push the two changed files, then re-run **Daily licence check** in GitHub Actions.

Expected behavior during another SARB outage:

- existing South Africa rows remain in the spreadsheet;
- the run report says the regulator is temporarily unavailable;
- the source is shown as `waiting`, not `FAILED`;
- the GitHub Actions job succeeds unless a separate genuine error occurs.
