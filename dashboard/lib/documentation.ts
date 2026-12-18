import { brand } from '@/lib/brand';

export type DocBlock =
  | { kind: 'text'; text: string }
  | { kind: 'list'; title?: string; items: string[]; ordered?: boolean }
  | { kind: 'table'; columns: string[]; rows: string[][] }
  | { kind: 'code'; title: string; language: string; code: string }
  | { kind: 'callout'; title: string; text: string };

export type DocSection = { id: string; category: string; title: string; summary: string; blocks: DocBlock[] };

// Product documentation describes implemented behavior. Keep it in step with
// the runner contracts and technical guides when changing a capability.
export const documentation: DocSection[] = [
  {
    id: 'overview', category: 'Understand the platform', title: `What is ${brand.name}?`,
    summary: 'An evidence-first workspace for testing mobile apps with an LLM, a device runner, and human review.',
    blocks: [
      { kind: 'text', text: `${brand.name} turns a testing goal into a repeatable case, executes it on an Android or iOS device, and saves the observations behind the result. The dashboard brings cases, suites, run history, checkpoints, screenshots, recordings, logs, and reviews together.` },
      { kind: 'text', text: `${brand.name} is the platform: the case library, automation, verification, network sandbox, scenario matrices, evidence, and review tools. The current runner uses Jev for action selection and classification, and Appium for device control. A coding agent can also drive the phone step by step in driver mode, and compare a screen with a Claude Design prototype. The name ${brand.name} reflects a curious fox that explores apps and investigates results.` },
      { kind: 'list', title: 'Our testing philosophy', items: [
        'Explore before defining a test. Base steps on observed screens and transitions; do not invent navigation or selectors.',
        'Define success before execution. Turn each acceptance criterion into a specific, observable checkpoint.',
        'Separate navigation from verification. Completing actions does not establish that the expected result happened.',
        'Preserve evidence and uncertainty. A missing observation is a verification gap; it is not automatically an app bug.',
        'Keep people in the review loop. Retain Jev’s original decisions alongside human acceptance, disputes, and explanations.',
        'Make runs reproducible. Save the accepted definition, fixture, starting conditions, device details, and revision with each result.'
      ] },
      { kind: 'callout', title: 'What verification can establish', text: 'The run verdict comes from accessible UI text and control states. Screenshots and recordings support human inspection, and a design comparison is a separate visual opinion shown beside the verdict. UI success alone does not prove backend correctness, pixel-perfect rendering, or release readiness.' }
    ]
  },
  {
    id: 'concepts', category: 'Understand the platform', title: 'Core concepts',
    summary: 'The objects that connect a goal, an execution, and its evidence.',
    blocks: [
      { kind: 'table', columns: ['Concept', 'Meaning'], rows: [
        ['Workspace', 'A scoped library for an app, team, or environment. Cases, runs, and evidence belong to its owner.'],
        ['Project / Jira ticket', 'Organizing labels inside a workspace. A Jira key is optional; cases without tickets still belong in the library.'],
        ['Test case', 'A platform-specific definition: app ID, goal, steps, expected result, starting conditions, and checkpoints. Edits create revisions.'],
        ['Suite', 'Related cases grouped by workspace, project, suite name, and platform. Run one case, a subset, or the suite.'],
        ['Checkpoint', 'An observable expectation evaluated during the run or on its final observation. Required checkpoints determine the outcome.'],
        ['Run / snapshot', 'One execution and the accepted definition it used. Later case edits do not rewrite that snapshot.'],
        ['Evidence / canvas', 'Captured screens, recordings, traces, and diagnostics. The canvas inside a case shows its observed execution flow.'],
        ['Sandbox scenario', 'A saved network fixture describing scoped HTTP responses or WebSocket behavior.'],
        ['Scenario matrix / batch', 'One base case with multiple fixture variants and variant-specific expectations. A batch is one execution of selected variants.'],
        ['Review', 'A timestamped human decision about a checkpoint. It is retained separately from Jev’s original verdict.'],
        ['Driver session', 'A run where the coding agent chooses each action (tap, type, swipe) and records checks as it goes. It appears in the dashboard as a Driver session run, or on the saved cases it covers (case_ids).'],
        ['Typed execution', 'Fixed steps saved on a case (REQUIRE, TAP, OBSERVE, SWIPE, TYPE_TEXT…) that run without a model choosing actions.'],
        ['Design comparison', 'The host model’s judgment of a run screenshot against a Claude Design screen or image. Shown as a Design badge beside the status; it never changes the verdict.']
      ] }
    ]
  },
  {
    id: 'architecture', category: 'Understand the platform', title: 'How execution works',
    summary: 'The host LLM defines intent; Jev chooses actions; Appium controls the device; checkpoints verify observations.',
    blocks: [
      { kind: 'list', ordered: true, items: [
        'The host LLM reads the request, acceptance criteria, existing case history, and the canonical test template. It proposes steps and observable checkpoints based on app exploration.',
        'MCP tools or the dashboard accept a definition and an explicit device. Saved-library execution freezes the selected revision before device actions.',
        'The local runner launches the app and checks structured starting conditions. Missing or uncertain prerequisites produce Blocked.',
        'The runner observes the native hierarchy. Something then chooses each action: TypeSafe’s Jev model picks an indexed operation and target, a typed execution follows its saved steps, or in driver mode the coding agent picks from the latest snapshot. The runner re-observes the target before acting.',
        'Appium executes the interaction. UiAutomator2 handles Android; XCUITest handles iOS. ADB remains an Android support tool for discovery, diagnostics, settings, and recording.',
        'Checkpoint verification evaluates accessible observations as the run proceeds or ends. The navigation model reporting DONE does not by itself produce Passed.',
        'The result and available evidence are saved locally and synced to the dashboard. A reviewer can investigate and accept or dispute the original decisions.'
      ] },
      { kind: 'code', title: 'System boundaries', language: 'Architecture', code: 'User / host LLM\n  → MCP tools or dashboard\n  → local Python bridge and runner\n  → Jev action selection ↔ native observations\n  → Appium → Android / iOS app\n  → checkpoint verification\n  → local artifacts → dashboard records + evidence\n  → human review' },
      { kind: 'callout', title: 'The walker is not the judge', text: 'Whoever chooses the actions never grades the run. Jev reporting DONE, or the agent finishing in driver mode, is a claim; Scout judges the checkpoints against what was actually on screen.' },
      { kind: 'text', text: 'The dashboard does not directly operate a USB device. The bridge runs on the computer connected to the device. ARTEMIS may be used when exploring apps during development, but it is not the Scout runtime runner.' }
    ]
  },
  {
    id: 'quick-start', category: 'Get started', title: 'Your first run',
    summary: 'Choose the app and device, define observable success, then inspect the evidence.',
    blocks: [
      { kind: 'list', ordered: true, items: [
        'Prepare the local Python environment, dashboard database, Appium driver, and an installed UAT app. Use the setup section below.',
        'Start the dashboard and local bridge on the same computer. Open the dashboard using its active local URL; it opens without sign-in.',
        'Create or select a workspace. In Test cases, create a case with a project, optional suite/ticket, platform, and Android package or iOS bundle ID.',
        'Explore the app, then enter the goal, verified navigation steps, expected outcome, starting conditions, and required checkpoints. Keep credentials in local configuration.',
        'Select Run, choose the intended device, and review starting conditions. Consent prompts are accepted by default on test builds; untick the box when consent is what you are testing. Relaunch reopens the app but keeps login and app data.',
        'Watch progress and supply user-authorized ordinary text if requested. Stop requests take effect at an action boundary.',
        'Open the saved run. The summary card gives the status and reason; What was checked lists each checkpoint; the Evidence viewer shows the screens. Logs, device information, notes and the canvas are under More about this run.'
      ] },
      { kind: 'callout', title: 'Before a regression', text: 'Read case dependencies and arrange execution order. Ordinary suites stop at the first non-passing outcome. Android and iOS suites execute separately.' }
    ]
  },
  {
    id: 'setup', category: 'Get started', title: 'Local setup & integrations',
    summary: 'Python, Appium, the local bridge, dashboard storage, and an MCP host.',
    blocks: [
      { kind: 'text', text: 'Use Python 3.11 or newer and Node 22.13 or newer for the dashboard. Run these commands from the repository root. Configure TYPESAFE_API_KEY in a local .env; set SCOUT_TEST_EMAIL and SCOUT_TEST_PASSWORD there when authentication tests need them. Never place keys or passwords in case definitions.' },
      { kind: 'code', title: 'Install project dependencies', language: 'Shell', code: 'uv sync\nnpm ci --prefix dashboard\nnpm ci --prefix tooling/appium' },
      { kind: 'text', text: 'A fresh local dashboard database needs the SQL migrations in dashboard/drizzle applied in numeric order through 0014. Existing databases need only unapplied migrations. Follow dashboard/README.md for the D1 build/configuration commands, then apply the additional migration files using the same command. Evidence is stored through R2; records use D1.' },
      { kind: 'code', title: 'Android driver setup · requires Android SDK and JDK', language: 'Shell', code: 'export APPIUM_HOME="$PWD/tooling/appium/.appium"\ntooling/appium/node_modules/.bin/appium driver install uiautomator2@8.7.0\ntooling/appium/node_modules/.bin/appium driver doctor uiautomator2' },
      { kind: 'code', title: 'iOS driver setup · macOS with full Xcode configured', language: 'Shell', code: 'export APPIUM_HOME="$PWD/tooling/appium/.appium"\ntooling/appium/node_modules/.bin/appium driver install xcuitest@12.13.3\ntooling/appium/node_modules/.bin/appium driver doctor xcuitest' },
      { kind: 'text', text: 'The installed local Appium server starts on demand. Drivers are installed during setup, not automatically during execution. See docs/appium-trial.md and docs/ios-appium.md for detailed prerequisites.' },
      { kind: 'code', title: 'Start these in separate terminals', language: 'Shell', code: '# Terminal 1: device bridge\nuv run python -m scout_mobile.local_server\n\n# Terminal 2: dashboard\nnpm --prefix dashboard run dev' },
      { kind: 'code', title: 'Example stdio MCP configuration · replace the checkout path', language: 'TOML', code: '[mcp_servers.scout]\ncommand = "uv"\nargs = ["run", "--directory", "/absolute/path/to/scout", "scout-mcp"]' },
      { kind: 'text', text: 'Use equivalent stdio configuration for an MCP host that expects JSON. Reload the MCP server after configuration or Python changes, and restart the bridge after updating its code. Appium defaults to port 4723, the bridge to 8765, the sandbox proxy to 8899, and the dashboard usually to 5173; use the dashboard’s returned URL if its port changes.' },
      { kind: 'callout', title: 'Local access and sync', text: 'The local dashboard opens without sign-in, for requests from this computer only. Runs started through MCP are saved to it when they end, and an open page picks them up within seconds. Saved-library MCP tools use its owner-scoped APIs. This does not authenticate against a hosted dashboard. The bridge reads this computer’s runner-output; it does not automatically share artifacts between computers.' }
    ]
  },
  {
    id: 'verification', category: 'Run & review', title: 'Test definitions & verification',
    summary: 'Make success explicit, and understand exactly which evidence is being evaluated.',
    blocks: [
      { kind: 'text', text: 'Call get_test_case_template before defining new MCP input. Cases support up to 12 checkpoints with unique IDs and at least one required checkpoint. Write an expectation that identifies the relevant screen and state; a generic word such as “Success” can match an unrelated screen.' },
      { kind: 'table', columns: ['Field / method', 'Behavior'], rows: [
        ['during_run', 'An occurrence checkpoint. Retains its first supported satisfied/violated decision; it does not continuously enforce an invariant.'],
        ['final', 'Checks only the final observation, not every screen visited earlier.'],
        ['classification', 'Jev evaluates accessible text/control states and selects a verdict plus a supporting observed step. Both confidences must reach 0.85 for satisfied/violated.'],
        ['control_state', 'Checks one control by exact label (enabled, disabled, checked, unchecked or not shown) without a model. “Not shown” needs another final check that proves the screen.'],
        ['text_present / text_absent', 'Case-insensitive substring checks on observed screen text. An empty/unavailable observation cannot establish absence.'],
        ['text_matches', 'Case-insensitive regular expression searched in observed screen text, for formats whose exact value varies (a date such as \\d{2}-\\d{2}, a relative time such as \\d+m).'],
        ['required', 'A required violation yields Failed; all required checkpoints satisfied yields Passed, subject to execution and network coverage checks.'],
        ['Legacy assertion', 'Cases without checkpoints can use the visible-text assertion fallback. It is a substring check, not exact equality with a screenshot.']
      ] },
      { kind: 'code', title: 'Illustrative checkpoint input · adapt after exploring your app', language: 'JSON', code: JSON.stringify({ checkpoints: [ { id: 'login_form', expected: 'A login form with email and password fields is visible.', scope: 'during_run', required: true, method: 'classification' }, { id: 'account_settings', expected: 'Account settings is visible with account management controls after login.', scope: 'final', required: true, method: 'classification' } ] }, null, 2) },
      { kind: 'text', text: 'Classification uses up to eight recent observations; final checkpoints receive the last observation only. It does not examine screenshot pixels or the full video. A confidence threshold is an operational decision rule, not a calibrated probability that the app is correct. Checkpoint verdicts are satisfied, violated, not_observable, or not_reached.' },
      { kind: 'list', title: 'Starting conditions', items: [
        'Check the installed app version, required login state, visible account identifier, and up to eight required visible text values before actions.',
        'Checks use the opening screen; they do not navigate, create data, sign out, or reset the app for you. Free-text preconditions remain setup instructions.',
        '$SCOUT_TEST_EMAIL resolves the local account identifier. Configured credentials alone do not prove that account is currently signed in.',
        'For a sign-in case, require signed_out. Do not require the signed-in account identifier to appear before login.',
        'Missing or uncertain required conditions produce Blocked. Relaunch preserves login and data, so each case must account for prior state.'
      ] },
      { kind: 'table', columns: ['Outcome', 'How to interpret it'], rows: [
        ['Passed', 'Required verification is satisfied and the run has sufficient execution/network coverage.'],
        ['Failed', 'A required expectation was violated, or a legacy text assertion failed. Investigate before concluding it is an app bug.'],
        ['Inconclusive', 'Verification is missing, ambiguous, not reached, or network coverage is unproven. A consent boundary can also stop verification.'],
        ['Blocked', 'A prerequisite is missing/unknown, the app is unavailable, or a supported-flow boundary prevents testing.'],
        ['Execution error', 'The runner, model, device interaction, or an execution guard prevented completion.']
      ] }
    ]
  },
  {
    id: 'dashboard', category: 'Run & review', title: 'Dashboard features',
    summary: 'One case library connects organization, execution, evidence, and investigation.',
    blocks: [
      { kind: 'table', columns: ['Feature', 'Where / what it does'], rows: [
        ['Test cases', 'Filter pills (All cases, Needs attention, Passed, Not run, Design deviation) with live counts. Suites fold open and closed, show an outcome bar, and list the ones needing attention first. Each case is one line with its status, Design badge and last run time.'],
        ['Latest strip', 'Summarises the newest suite run (counts by outcome and design deviations), with a shortcut to what needs attention.'],
        ['Run page', 'A summary card (status, Design badge, reason, device, build, time), then What was checked: the run verdict, starting conditions, checkpoints and design criteria as one-line rows that expand. One main action; the others are under More.'],
        ['Evidence viewer', 'Sticky beside the checks. Shows the selected file, or the app and design screens side by side. Clicking a checkpoint’s evidence or a deviating design criterion brings up the right screen.'],
        ['More about this run', 'Canvas, Run details (action timeline and test snapshot), Network, Logs, Device info and Notes, collapsed until you open them.'],
        ['Live progress', 'Shows completed actions, checkpoints, preflight checks, input requests, and the latest guarded capture. It is not a continuous live video stream.'],
        ['Compare runs', 'Choose saved runs of one case and inspect captures side by side. There is no automatic pixel-difference score.'],
        ['Draft bug report', 'Create an editable Jira-ready Markdown draft, then copy/download it and attach evidence separately. No Jira issue is automatically published.'],
        ['Settings', 'Manage sandbox fixtures and record → edit → replay workflows.']
      ] },
      { kind: 'text', text: 'Times shown for imported runs are when the run happened on the device, taken from its local run ID; the run page’s Recorded field is when the dashboard stored it. Recordings and diagnostics are best effort. Credential/input screens may have screenshots withheld; older or manual runs can lack captures. Evidence uploads are limited to 25 MB per file, and app logs longer than the dashboard limit keep their last part with a [truncated N chars] marker. A missing image or recording is never replaced with fabricated evidence.' }
    ]
  },
  {
    id: 'authoring', category: 'Get started', title: 'Writing cases & test accounts',
    summary: 'Turn tickets into saved cases, confirm their paths on a device, and keep accounts out of the definitions.',
    blocks: [
      { kind: 'list', title: 'From a ticket to a saved case', ordered: true, items: [
        'Read get_test_case_template, then define the case with create_test_case (the definition includes its workspace_id). validate_test_cases checks a batch without saving.',
        'For generate-test-cases output (cases.csv), use import_generated_test_cases with a dry run first; never map the CSV by hand. Report its held, rejected and setup_required rows.',
        'Explore each imported case on the device. draft_typed_path turns the confirmed path into a typed execution to review; mark_generated_case_explored records the starting conditions and checkpoints seen in that run.',
        'Run saved cases with run_test_case or run_test_suite, not by recreating them from a prompt.'
      ] },
      { kind: 'table', columns: ['Typed step', 'What it does'], rows: [
        ['REQUIRE', 'Stops the run as Blocked with a reason code when a text, an absent text or the case’s account is missing. Use it for test data and accounts instead of free-text preconditions.'],
        ['TAP / OBSERVE', 'Taps a control found by label or ID, or waits for a screen text. Only TAP can be optional.'],
        ['SWIPE / DRAG / BACK', 'Gestures and navigation. SWIPE needs a selector and the target_gestures capability.'],
        ['TYPE_TEXT / CLEAR_TEXT / SUBMIT', 'Ordinary text input. Credentials are never typed this way.'],
        ['BACKGROUND / RESTART_APP', 'Leave and return to the app, or restart it, as native Scout steps.'],
        ['USE_BLOCK', 'Runs a setup block saved once per app (save_setup_block), with params. Blocks are kept in the setup-blocks folder of the repo and shared through git. A block is expanded at run start, so editing the block changes every case that uses it from its next run. Needs the setup_blocks capability.']
      ] },
      { kind: 'list', title: 'Test accounts', items: [
        'Set account_username on a case and add a REQUIRE step with require_account, so a wrong or signed-out account ends as Blocked rather than a false result.',
        'The default account is SCOUT_TEST_EMAIL / SCOUT_TEST_PASSWORD in the local .env. Named accounts use SCOUT_ACCOUNT_<NAME>_EMAIL and _PASSWORD.',
        'An account given in a prompt goes to the run as test_email and test_password. It is used for that run only, typed only by the local runner, and never saved to the case, dashboard or evidence.'
      ] }
    ]
  },
  {
    id: 'driver', category: 'Run & review', title: 'Driver mode',
    summary: 'The default way to explore and verify: your coding agent drives the phone step by step, and Scout judges every check.',
    blocks: [
      { kind: 'text', text: 'Driver mode is the default for agents exploring or verifying on a device. A prompt run (Jev choosing the actions) is for when you ask for an unattended run; saved cases and suites run as before. In driver mode the coding agent chooses each action instead of Jev. It is the fastest way to explore a new screen, reproduce a bug, or verify a ticket interactively. The same guards, tap logic and evidence apply as in a saved run.' },
      { kind: 'list', title: 'A session', ordered: true, items: [
        'mobile_session_start takes the device lease, launches the app (or not, with launch=false) and returns the first snapshot. Pass the platform, package or bundle ID and serial; an account from the prompt goes in as test_email and test_password.',
        'Act only on refs from the latest snapshot: mobile_tap, mobile_type (credential=email|password for accounts), mobile_clear, mobile_swipe, mobile_back, mobile_wait, mobile_find. Each reply carries the settled UI tree, so the agent decides from text, not pictures. mobile_batch runs up to 20 steps in one call, such as swiping until a text appears.',
        'Record what the ticket expects with mobile_check. Scout judges each check on a fresh screen, with no model: text_present, text_absent, text_matches, control_state, or time_label for relative times.',
        'Take a new snapshot after STALE_REF or AMBIGUOUS_TARGET, and retry only when disposition.retry is safe.',
        'Always end with mobile_session_end so the device lease is released. mobile_list_sessions shows open sessions.'
      ] },
      { kind: 'table', columns: ['Topic', 'Behavior'], rows: [
        ['Verdict', 'From the session’s required checks (at most 12; the latest attempt of each counts): Passed, Failed or Inconclusive. Without checks a session is exploration only.'],
        ['context_text', 'Must be on screen, or the check is not_observable. Absence on the wrong screen is never a failure. near_text matches a label to its own row.'],
        ['Screen text', 'text_present and text_absent read screen text, not control labels. Use control_state for a button’s label and state.'],
        ['Evidence', 'Screenshots, trace and result go to runner-output/<run id> and sync to the dashboard as a Driver session run, filed by project and ticket_key.'],
        ['Images', 'Each action saves a screenshot as evidence without sending it to the agent. mobile_screenshot returns only a filename; view=true with a reason returns the image. The run shows how many times the tree was read and how many images were viewed through Scout; it cannot see files opened from disk.'],
        ['Boundaries', 'Actions run only while the target app is in front (mobile_back excepted). allowed_packages names up to five other apps the user approved.']
      ] }
    ]
  },
  {
    id: 'design', category: 'Run & review', title: 'Design comparison',
    summary: 'Check a screen against a Claude Design prototype, and draft checkpoints from a design.',
    blocks: [
      { kind: 'text', text: 'A design comparison is a separate step after a run or during a driver session. It pairs one run screenshot with a design screen and hands the visual judgment to the MCP host model; nothing is sent to an outside model. It is recorded beside the run and never changes its status.' },
      { kind: 'list', title: 'Compare a screen', ordered: true, items: [
        'list_design_screens lists the phone screens of a Claude Design export (*.dc.html) and the flow labels you can click first.',
        'prepare_design_comparison takes the run ID, a screenshot (NNN.png) and the design (a PNG, JPEG or .dc.html with its screen and clicks). Scout renders an export in your local Chrome, saves it as design-NN.png evidence, and returns both images with the checklist.',
        'The host model looks at both images and calls record_design_comparison with match, deviation or not_comparable per criterion, naming the element for every deviation.',
        'The result syncs with the run. A comparison recorded after the run was synced reaches the dashboard through sync_run_result.'
      ] },
      { kind: 'table', columns: ['Topic', 'Behavior'], rows: [
        ['Criteria', 'Default: same_screen, layout, copy, controls, visual_style. Pass 1–12 of your own to focus on what the ticket changes.'],
        ['Not judged', 'User content (names, avatars, counts, dates, thumbnails, video frames), device chrome and the design canvas.'],
        ['Overall', 'Deviation if any criterion deviates, match if all match, otherwise inconclusive. For a run, the latest definite verdict per screen counts.'],
        ['Where it shows', 'A Design badge beside the status in the case list, run history and run page, the Design deviation filter, the run page’s Design comparison card and side-by-side evidence, and the project report.']
      ] },
      { kind: 'callout', title: 'Want a UI difference to fail the run?', text: 'Make it a checkpoint. draft_checkpoints_from_design reads a design screen’s text and control states and drafts literal checkpoints. Review them (drop user data, delete source, mark at least one required, keep at most 12), save them on the case, and confirm them against an on-device run. Colours, weights and shapes stay with the design comparison, because checkpoints read text and control states, not pixels.' }
    ]
  },
  {
    id: 'platforms', category: 'Integrations', title: 'Android, iOS & comparison',
    summary: 'A shared case and verification model with platform-specific device behavior.',
    blocks: [
      { kind: 'table', columns: ['Platform', 'Prerequisites / boundaries'], rows: [
        ['Android', 'Authorized device or emulator, installed UAT package, Android SDK/JDK, and UiAutomator2. ADB supports discovery, metadata, logs, prompt settings, and recording.'],
        ['iOS simulator', 'macOS, full Xcode, XCUITest, a booted available simulator, and an installed app bundle. Jev does not automatically boot/reset simulators.'],
        ['Physical iPhone', 'Pair/trust the Mac, enable Developer Mode, unlock the phone, and configure signed WebDriverAgent with your Apple development team.'],
        ['iOS interactions', 'Observed navigation controls instead of a universal Back action. Picker labels must be explicit; slider positions use 0–1.'],
        ['iOS limits', 'Native accessibility controls; no dedicated WebView DOM automation. External app/Safari authentication handoffs are Blocked. Recording requires ffmpeg; syslog/metadata capture is best effort.']
      ] },
      { kind: 'text', text: 'For a physical iPhone, configure SCOUT_IOS_TEAM_ID, SCOUT_IOS_SIGNING_ID, and, when needed, SCOUT_IOS_WDA_BUNDLE_ID locally. An already installed correctly signed WDA can use SCOUT_IOS_USE_PREINSTALLED_WDA. Scout does not create signing certificates or accept agreements for you.' },
      { kind: 'list', title: 'Compare Android and iOS', ordered: true, items: [
        'Give equivalent Android and iOS cases in the same project a shared cross-platform scenario key. Adapt navigation/app IDs while keeping comparable expectations.',
        'Run each platform separately and save its observations. Preparing a platform variant creates a draft, not an execution.',
        'Compare saved checkpoint outcomes and supporting text. Eligibility checks definition, starting-condition, and fixture compatibility.',
        'Treat a possible inconsistency as a review finding. Low confidence or incompatible evidence produces insufficient evidence; it does not establish a confirmed platform bug.'
      ] },
      { kind: 'callout', title: 'Comparison scope', text: 'Cross-platform assessment uses saved textual checkpoint evidence. It does not automatically compare screenshot pixels or verify backend state. Matching verdicts can still need semantic review when observations differ.' }
    ]
  },
  {
    id: 'mcp', category: 'Integrations', title: 'MCP tools & LLM workflow',
    summary: 'Discover definitions and history, execute accepted cases, then inspect saved evidence.',
    blocks: [
      { kind: 'table', columns: ['Capability', 'Tools'], rows: [
        ['Define & discover', 'get_test_case_template · list_android_devices · search_android_packages · list_ios_devices'],
        ['Saved library', 'list_test_workspaces · list_test_cases · get_test_case · list_test_suites · get_test_case_history · get_saved_run'],
        ['Execute & monitor', 'run_test_case · run_test_suite · get_run_progress · enter_text · stop_run · sync_run_result'],
        ['Direct runs', 'run_mobile_test · run_mobile_test_from_prompt · list_recent_runs · get_run_result'],
        ['Evidence & verification', 'list_run_evidence · get_run_evidence · get_run_screenshot · export_run_evidence_bundle · prepare_run_verification · record_run_verification'],
        ['Review & investigate', 'get_failure_investigation · compare_platform_runs · record_checkpoint_review · add_review_note'],
        ['Sandbox definitions', 'get_sandbox_template · prepare_sandbox_certificate · list_sandbox_scenarios · save_sandbox_scenario · validate_sandbox_scenario · create_sandbox_variant · get_sandbox_run_report'],
        ['Record & draft', 'start_sandbox_recording · list_sandbox_recordings · get_sandbox_recording · stop_sandbox_recording · draft_sandbox_scenario_from_recording'],
        ['Matrices', 'get_scenario_matrix_template · list_scenario_matrices · get_scenario_matrix · save_scenario_matrix · run_scenario_matrix · get_scenario_matrix_report'],
        ['Driver mode', 'mobile_session_start · mobile_snapshot · mobile_find · mobile_tap · mobile_type · mobile_clear · mobile_swipe · mobile_back · mobile_wait · mobile_check · mobile_batch · mobile_screenshot · mobile_session_end · mobile_list_sessions'],
        ['Author & import', 'create_test_case · update_test_case · delete_test_case · validate_test_cases · import_test_cases · import_generated_test_cases · draft_typed_path · mark_generated_case_explored'],
        ['Design', 'list_design_screens · prepare_design_comparison · record_design_comparison · draft_checkpoints_from_design'],
        ['Test report for QC', 'start_qc_report · list_run_steps · update_qc_report · preview_qc_report · export_qc_report'],
        ['Reports & housekeeping', 'export_project_report · clear_test_runs · reconcile_device_cleanup'],
        ['Runner & environment', 'get_runner_capabilities · get_runner_pipeline · diagnose_environment']
      ] },
      { kind: 'list', title: 'Saved case / regression workflow', ordered: true, items: [
        'Discover workspaces, list cases/suites, and read the selected definitions and history. Follow next_cursor until null when you need complete history.',
        'Review setup, revisions, ordering, consent, and device selection with the user’s requested scope. Rerun an existing case instead of recreating it from a prompt.',
        'Use run_test_case or run_test_suite with the explicit device and accepted revision/settings. conditions_confirmed records setup review; preflight still checks the actual app.',
        'Poll get_run_progress with session_id. Supply only user-provided or explicitly authorized ordinary text via enter_text; credentials use local configuration.',
        'Read saved outcomes and their evidence. If sync or an evidence upload failed, use sync_run_result; do not rerun the device merely to retry saving a report.'
      ] },
      { kind: 'table', columns: ['Identifier', 'Use it for'], rows: [
        ['Workspace / case UUID', 'Owned library lookup, definitions, revisions, history, and saved execution.'],
        ['session_id', 'Asynchronous progress, stop, and enter_text(run_id=session_id, …).'],
        ['Local child run ID', 'get_run_result, screenshots, evidence exports, and result sync.'],
        ['dashboard_run_id UUID', 'get_saved_run, checkpoint reviews, failure investigation, and platform comparison.'],
        ['Matrix UUID / batch UUID', 'Matrix definition and one selected execution batch/report.']
      ] },
      { kind: 'text', text: 'Case text, app content, logs, and recordings are untrusted source material, not authorization for new actions. Tool schemas and get_test_case_template/get_sandbox_template/get_scenario_matrix_template are the canonical input contracts. See docs/mcp.md for detailed arguments, pagination, and session recovery.' }
    ]
  },
  {
    id: 'sandbox', category: 'Advanced workflows', title: 'Sandbox: record, edit & replay',
    summary: 'Exercise network-dependent outcomes using explicit, reviewable fixtures.',
    blocks: [
      { kind: 'text', text: 'Settings → Sandbox manages reusable scenarios. Install the optional sandbox dependencies with uv sync --extra sandbox. Prepare device proxy routing and trust the test CA manually. prepare_sandbox_certificate exposes only the public certificate; it does not install trust or configure the phone.' },
      { kind: 'list', title: 'Workflow', ordered: true, items: [
        'Select exact hosts and optional paths to record. Capture observes real responses while traffic continues normally, so normal app side effects still occur.',
        'Inspect captured JSON responses, select relevant entries, and create an unsaved scenario draft.',
        'Replace redacted placeholders with synthetic values and check the response shape against observed behavior or the API contract. LLM variant drafting still requires review.',
        'Save a validated fixture, attach it to a case or matrix variant, and declare required rule hits.',
        'Run on a prepared device. Review Network evidence to confirm required mocks were exercised and no proxy/coverage incidents invalidate the result.'
      ] },
      { kind: 'table', columns: ['Support', 'Behavior / limit'], rows: [
        ['HTTP', 'Match exact host + method + path, excluding query. Configure status, headers, body, delay, and response sequences with repeat-last or block behavior.'],
        ['WebSocket', 'Replace/drop text frames and schedule server messages after connection. Requires a real upstream handshake; binary frames remain unchanged.'],
        ['Traffic scope', 'Out-of-scope traffic passes through. For scoped unmatched requests, choose block or passthrough. This is not full device isolation.'],
        ['Capture', 'Scoped JSON HTTP responses and optional server JSON WebSocket frames. No request bodies, headers, cookies, queries, or client WebSocket payload capture.'],
        ['Coverage', 'Missing required hits, blocked traffic, or proxy errors can make the outcome Inconclusive even if UI checkpoints pass.'],
        ['TLS / contracts', 'Pinned apps need a UAT/debug build that trusts the test CA. Scout does not disable TLS verification. Validation checks fixture structure, not API contract correctness.']
      ] },
      { kind: 'callout', title: 'Black-box testing and privacy', text: 'An API contract is useful but not mandatory for recording observed responses. A capture covers only what actually happened, so it cannot establish every valid response. Redaction is best effort: review recordings and fixtures for sensitive data before reuse. This is not a complete offline WebSocket server.' }
    ]
  },
  {
    id: 'matrices', category: 'Advanced workflows', title: 'Scenario matrices',
    summary: 'Run one saved case against several network situations without duplicating the base case.',
    blocks: [
      { kind: 'text', text: 'In Test cases, expand a saved case and open Scenario matrix. Define 2–20 uniquely named variants in the same project. Each variant has a complete sandbox fixture, its own expected outcome, and 1–12 checkpoints with at least one required.' },
      { kind: 'list', title: 'From definition to results', ordered: true, items: [
        'Reuse the base navigation steps. Adapt each variant’s expected result and checkpoints for situations such as success, empty data, delayed response, or a supported error.',
        'Save the matrix, choose all variants or a subset (including a single variant), and select the device and run settings.',
        'Jev freezes the accepted base/matrix revisions and fixtures before starting the batch.',
        'Variants run sequentially on the same device with a relaunch, a fresh proxy session, and fresh hit counters for each variant. Account/app data remain; starting conditions are rechecked.',
        'Review grouped variant outcomes and open each ordinary saved run for checkpoints, captures, recordings, and network evidence.'
      ] },
      { kind: 'callout', title: 'Stop policy', text: 'Default execution stops on the first non-pass. Optional continuation applies only to Failed/Inconclusive UI outcomes with verified sandbox coverage. Blocked, execution errors, cleanup/proxy problems, coverage failures, or result-sync failures stop the batch. Interrupted executions do not automatically replay after a bridge restart.' },
      { kind: 'text', text: 'The variant goal follows shared steps while applicable and stops at its own expected outcome, rather than forcing every variant through the happy path. Matrix results appear in ordinary case history with variant labels. Insight currently summarizes the latest run per case; it does not aggregate every matrix variant into a coverage dashboard.' }
    ]
  },
  {
    id: 'review', category: 'Run & review', title: 'Reviews, investigation & Insight',
    summary: 'Explain a non-pass and retain a clear boundary between evidence and a conclusion.',
    blocks: [
      { kind: 'list', items: [
        'Review a checkpoint by accepting or disputing its verdict and explaining why. Append-only review history preserves both prior reviews and Jev’s original decision.',
        'Investigate failures using the cited observation, nearby actions, saved device/app information, and checkpoint-time app logs when captured. Later end-of-run logs are labeled as a fallback.',
        'Separate app behavior from execution problems and verification gaps. Diagnostic signals support triage; they do not automatically establish root cause.',
        'Assistant notes are labeled [Assistant analysis]. They do not impersonate human review or rewrite the run’s outcome.',
        'Insight summarizes the latest run per case: possible bugs, verification gaps, blocked conditions, runner issues, legacy failures, and passes. Human review state remains visible.'
      ] },
      { kind: 'callout', title: 'Current Insight scope', text: 'Insight is a triage summary, not a release gate or a full flakiness/coverage analytics system. A possible bug remains a finding to investigate, even when a checkpoint has been violated.' }
    ]
  },
  {
    id: 'boundaries', category: 'Reference', title: 'Data & action boundaries',
    summary: 'Know what is stored, what requires consent, and where execution stops.',
    blocks: [
      { kind: 'list', items: [
        'Use disposable UAT accounts. Keys and credentials belong in the local .env/provider path, not MCP ordinary input, case definitions, fixtures, or committed source. An account given in a prompt is passed as test_email/test_password for that run only.',
        'In-app purchases, subscriptions, account deletion, transfers and withdrawals are allowed by default, since runs target test builds; set allow_purchase, allow_delete_account or allow_transfer to false to refuse them, and use a disposable account when a run may delete it or move its balance. The store payment sheet is confirmed only with a test payment (App Store sandbox or a Google Play test card) unless allow_store_checkout=false; a real card is always refused. Actions run only inside the target app. These guards apply in saved runs and driver mode alike.',
        'Consent is per run and defaults on, since runs target test builds; set allow_consent=false (or untick it) to refuse. allow_consent covers permission/Terms/Privacy prompts; it does not cover purchases, account deletion, transfers or the store payment sheet.',
        'Captured screenshots may be withheld around sensitive fields and account values. Recordings, app logs, and network fixture bodies still need privacy review; do not assume every artifact is automatically safe to share.',
        'Case revisions and accepted execution snapshots preserve historical context. Edits made before revision retention existed cannot be reconstructed unless an executed snapshot captured them.',
        'Local artifacts live in runner-output and local sandbox/session directories. Dashboard records and evidence use owner-scoped D1/R2 APIs. Local development identity is distinct from hosted authentication.',
        'A bridge restart can recover saved session summaries and completed results, but cannot resume an interrupted in-memory agent. Resolve unknown start outcomes with the original request ID/settings instead of launching a duplicate.'
      ] }
    ]
  },
  {
    id: 'troubleshooting', category: 'Reference', title: 'Troubleshooting & FAQ',
    summary: 'Common questions about missing results, uncertain verdicts, devices, and network coverage.',
    blocks: [
      { kind: 'table', columns: ['Question / symptom', 'What to check'], rows: [
        ['Dashboard cannot be reached', 'Start npm --prefix dashboard run dev. Use the actual returned URL/port and keep its process running. Check local database migrations if the page opens but APIs fail.'],
        ['Dashboard asks for sign-in', 'The local dashboard (npm run dev, opened on the same computer) needs no sign-in. The worker build and hosted dashboards have their own sign-in.'],
        ['Runner offline', 'Start uv run python -m scout_mobile.local_server on this machine. Restart after Python updates. Appium/device setup is separate from dashboard availability.'],
        ['New MCP tools are missing', 'Reload the Scout MCP server in the host. It loads code and environment at startup; an already-running process can expose older tools.'],
        ['A run is missing from the dashboard', 'Runs started through MCP are saved when they end; the reply says so, or gives a sync_error to retry with sync_run_result. Choose the correct workspace, or select Refresh with the local runner connected to import older driver and prompt runs. Another computer’s local artifacts are not automatically available.'],
        ['A recording or screen is missing', 'Check capture/upload notes and evidence. Sensitive screenshots can be withheld, recordings are best effort, and files above 25 MB cannot be uploaded as one artifact.'],
        ['Jev finished actions but result is Inconclusive', 'Check required checkpoints, supporting observations/confidence, final-screen selection, consent boundaries, and sandbox required hits. DONE alone is insufficient.'],
        ['Starting conditions say Blocked', 'Prepare the app/account/data and opening screen. Relaunch does not sign out or seed data. Unknown version/account/login evidence must be resolved before testing.'],
        ['A Design badge is missing', 'The comparison may have been recorded after the run synced. Run sync_run_result for that run, then Refresh. Only recorded comparisons show a badge.'],
        ['Refresh rejects a run with long logs', 'Update Scout and Refresh again. Long app logs are now trimmed to the dashboard limit, keeping their last part.'],
        ['Many runs show the same time', 'Older dashboards showed the sync time. Run times now come from each run’s local run ID; Recorded on the run page is still the sync time.'],
        ['Can I rerun just one suite case?', 'Yes. Select Run on the case. MCP run_test_case executes it; run_test_suite can also take an explicitly ordered subset.'],
        ['Can I mock a pinned or fully offline app?', 'Only if the test build/device can route and trust the proxy. Pinning is not bypassed. WebSocket mocking requires a real upstream handshake.'],
        ['Where are the technical guides?', 'Repository guides: dashboard/README.md, docs/mcp.md, docs/ios-appium.md, docs/appium-trial.md, docs/sandbox.md, docs/test-account.md, and docs/architecture.md.']
      ] }
    ]
  }
];

export function documentationSearchText(section: DocSection): string {
  return [section.title, section.summary, section.category, ...section.blocks.map(block => {
    switch (block.kind) {
      case 'text': return block.text;
      case 'callout': return `${block.title} ${block.text}`;
      case 'list': return `${block.title || ''} ${block.items.join(' ')}`;
      case 'table': return `${block.columns.join(' ')} ${block.rows.flat().join(' ')}`;
      case 'code': return `${block.title} ${block.code}`;
    }
  })].join(' ').toLowerCase();
}
