# Unattended runs, batches and run evidence (agent guide)

Read this only when the user asks for an unattended run (a prompt run, a saved case or suite run, or a batch), or for
run verification and evidence exports. Through MCP the default is driver mode (`AGENTS.md`).

## Prompt runs and saved-case runs

- Use `run_mobile_test_from_prompt` (Jev chooses the actions) only when the user
  asks for an unattended prompt run. Pass the selected `platform`, `package`,
  `serial`, a concise goal, and a bounded `max_steps`, ground steps in observed
  controls, and inspect `get_run_result` and `get_run_screenshot` before turning the
  discovered path into a reusable test.
- Execute exported cases with `run_mobile_test`. For existing saved cases,
  discover the workspace with `list_test_workspaces`, find cases or suites,
  then read `get_test_case` and relevant history. Use `run_test_case` or
  `run_test_suite` instead of recreating saved cases from prompts when the user asks for an unattended
  run. Review suite ordering and pass `expected_revision` where supported to pin reviewed work.
- Saved case, suite, and matrix runs are asynchronous. Use their `session_id`
  for `get_run_progress`, `stop_run`, and `enter_text(run_id=session_id, ...)`.
  Use the child local `active_run_id` for results, screenshots, and exports;
  use the separate `dashboard_run_id` UUID with `get_saved_run`. Prompt runs
  return their own local `run_id`, including for `enter_text`.
- If a run returns `awaiting_input`, supply only user-authorized ordinary text
  through `enter_text`; credentials stay in the local provider. After a stop
  request, poll until terminal status before reusing the device. Inspect the
  session after an uncertain start response; reuse the same `request_id` for
  an identical retry and a fresh ID for an intentional new execution.

## Unattended batches

Jev, Scout's decision model, chooses the steps in runs started without an assistant: the dashboard, the CLI, or a
batch the user asks for. Then:

- Use `run_suite_by_actor` for Twomi Android UAT, and `run_test_suite` with `keep_going=true` for other apps and
  platforms. Run the dry run, then start straight away and report the plan, `fixes`, `left_out` and any `phone`
  warnings. `run_suite_by_actor` sets `ticket_limit` to `tickets_needed` and checks each paying account's balance in the
  UAT database itself. If it returns `stopped_for: tickets`, nothing started: give the user its `top_up` lines
  (account, balance, tickets needed) and ask them to top up. The batch may sign the phone out.
- After the start, do not stop or ask for a go-ahead until the batch ends. Ask mid-run only when an account runs out of
  tickets, to use an account the dry run did not pick, or to do something irreversible that is not part of the suite.
- The batch sets a problem case aside and goes on, waits for an unplugged phone, and tries unclear cases once more. If it
  was interrupted, continue with `resume_session_id` and the tickets still left of the limit.
- Report from the session's `report`, then rerun only the affected cases with `case_ids`, once.

## Verification and evidence

- Use `prepare_run_verification`, inspect the referenced safe screenshots,
  then `record_run_verification` for an independent assessment. Export evidence
  with `list_run_evidence`, `get_run_evidence`, or `export_run_evidence_bundle`. Use
  `export_project_report` when the user asks for an HTML summary of a project.
  Repair saved-run sync failures with `sync_run_result` without rerunning actions.
- To hand test results to QC on a ticket, use `start_qc_report`, `list_run_steps`, `update_qc_report`,
  `preview_qc_report` and `export_qc_report`. Name the build that was really tested, look at every chosen screenshot,
  and open the exported `index.html` once. Post the zip and comment on the ticket only when the user asks.
- Use `get_failure_investigation` for historical saved-run diagnostics.
