# Authoring and importing Scout cases (agent guide)

Read this before defining, importing or editing a saved case, or before drafting checkpoints from a design. The core
rules are in `AGENTS.md`; this guide adds the detail for case work.

## Importing ticket and QC case lists

- Convert `generate-test-cases` output (`cases.csv`) and QC team test case lists (their `tc_*.md`, the same table as a
  `.csv`, or a Google Sheets link as `sheet_url`) only with `import_generated_test_cases`, dry run first, and never
  map them by hand. Report their held, rejected and `setup_required` rows. Then run the whole suite (see "Running a
  ticket or suite" in `AGENTS.md`). For each case that got through: turn the confirmed path into a typed execution with
  `draft_typed_path`, then record it with `mark_generated_case_explored`, including starting conditions and
  `control_state` or exact-text checkpoints observed in that run.

## Defining checkpoints

- Read `get_test_case_template` before defining a case. Map acceptance criteria
  to observable checkpoints with unique `id`, `expected`, `scope`, `required`,
  and `method` fields; use at most 12 checkpoints and at least one required.
  `during_run` means observed at least once; `final` checks only the final
  observation. Neither proves a condition held throughout an interval.
- `classification` uses screen text and accessibility control states, not
  screenshot pixels or backend access. `text_present` and `text_absent` are
  case-insensitive substring checks. Use specific text and screen context;
  absence on the wrong screen does not establish a failure.
- Define `starting_conditions` using prerequisites observable on the opening
  screen. Missing or unverifiable prerequisites produce Blocked. For login
  tests, require signed-out state rather than an account identifier that only
  becomes visible after login.
- Enforce a case's account and test data instead of leaving them in preconditions. Use
  `account_username` on the case, or the username the user gave for the run, with a `REQUIRE`
  `require_account` step, and `REQUIRE` steps for data, so missing setup ends as Blocked with a
  `reason_code`. Report that as a setup blocker. Keep emails and passwords in the local provider,
  and never type credentials through `TYPE_TEXT`.

## Designs

- To compare the app with a Claude Design prototype or design image, take the screenshot in a run
  or driver session, use `list_design_screens` to find the matching screen, then
  `prepare_design_comparison` and look at both images before `record_design_comparison`. Judge
  structure, copy, control states and style, not user data. It is your independent assessment,
  never Scout's verdict; name the element for every deviation.
- `draft_checkpoints_from_design` only suggests checkpoints from a prototype screen. A human must review
  the drafts before they are saved: drop user data and copy the app need not show, delete `source`, promote
  at least one to required, keep at most 12, then save with `create_test_case` or `update_test_case`. Never
  save drafts unreviewed, and confirm them against an on-device run.
