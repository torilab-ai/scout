# What Scout needs to test a ticket

Most of the work for a ticket happens once, when you set it up. After that, every batch is mostly replay: about a minute per case, with no model and the same result each time. A batch that starts without this setup finishes quickly, but most cases end Inconclusive. It looked fast only because the cases gave up. Collect the inputs below before the first batch.

## Inputs

### 1. The ticket (required)

- **Ticket key and spec**: the Jira acceptance criteria and the Confluence spec. Generate cases from them with the `generate-test-cases` skill, which produces `cases.csv`. Import that file with `import_generated_test_cases`, doing a dry run first.
- **Or the QC team's test case file**: if QC already wrote the cases with their `rbt_manual_testing` skill, use their `tc_<feature>_<date>.md` as it is. See [Testing from a QC test case file](#testing-from-a-qc-test-case-file).
- **Expected behaviour in on-screen words**: exact labels, messages and limits, such as "300 characters" or "Create her face is disabled when the box is empty". Each one becomes an exact text check that needs no model. A vague expectation such as "the screen looks right" needs a model judge and often ends Inconclusive.

### 2. The app and device (required)

- **App ID and build under test**, installed on the phone. For example, `com.torilab.twomi.uat` 1.22.0-UAT.
- **Which phone**, by its serial number from `adb devices -l`.
- **Nobody else uses the phone while a batch runs.** Do not install a build, press Run in Android Studio, or drive the phone by hand during a batch. An install stops the app and loses the case that was running. If you need to install, stop the batch first and resume it afterwards with `resume_session_id`.
- **Where each flow starts**, if the spec does not make it clear.

### 3. Accounts and data (required)

- **The shared UAT test password or passwords**, stored in `.env` as `SCOUT_UAT_TEST_PASSWORD`, then `_2`, `_3` and so on for each further one. See [test account setup](test-account.md). Never send a password in chat or put one in a case.
- **Read-only access to the UAT database** (`SCOUT_UAT_DB_URL`), so Scout can choose the best-fit account for each case. Scout never writes to this database.
- **The kinds of account the cases need** (actors), such as creator, newcomer, old account or switcher, plus any account you want pinned.
- **Enough tickets on the accounts that spend them.** You don't approve the accounts or the ticket limit. Before a batch, `run_suite_by_actor` checks each account's ticket balance in the UAT database against what its cases need. If every balance is enough, the batch starts. If not, nothing starts and the result's `top_up` says which account to top up and by how much.
- **Data the database cannot provide**, which someone must create first:
  - test photos on the phone, such as a real face, a drawing, a pet and an unsupported file type;
  - purchased avatar images;
  - avatars in an old format, which the backend team creates;
  - states that the app can create (for example, an avatar in a particular style), made through the app as a setup step, which spends tickets from the same balance check.

### 4. Design (optional, helps)

- **A Claude Design or Figma prototype.** It provides exact text and states for checks, and Scout can compare screenshots against it. It cannot replace walking through the real app, because a prototype does not show timings, loading states or content below the fold.

### 5. Decisions only you can make (once per ticket)

- **Checks that need judgment**, such as "the idea fits the style". Choose keyword checks or human review for these.
- **Open questions in the spec**: behaviour the spec leaves undecided, so that each case knows what counts as a pass.

## Testing from a QC test case file

The QC team's `rbt_manual_testing` skill writes `06-test-plans/test-cases/tc_<feature>_<date>.md` in their project repo: one
table with the columns `# | Test Case | Pre-condition | Steps | Expected | Test Data | Priority`. Scout reads that file as it
is, in whichever form you have it:

- the `.md` file;
- a `.csv` with the same columns (for example the table downloaded from a sheet);
- a Google Sheets link. Scout reads the tab the link points at, so share the sheet as "Anyone with the link: Viewer", or
  download that tab as CSV and give the file instead.

If neither a `Jira: CA-5567` line nor the file or sheet name (`tc_ca5567_…`) shows the ticket, tell the assistant the
ticket key. Don't rewrite the cases, and don't edit their file: QC owns it.

Ask your assistant, for example:

> Import `tc_ca5567_create_avatar_styles_20261204.md` into Scout for Twomi Android UAT, project AI Avatar. Dry run first, then
> run the whole ticket on my phone.

What happens:

1. **Dry run of the import** (`import_generated_test_cases` with the `.md` as `csv_path`). It saves nothing and reports:
   - **ready** cases, titled `TC-<ticket>-<ID>` (`TC-5567-STY-01`) in suite `<ticket> LIVE`. Re-importing a newer version of
     the file updates the same cases.
   - **held** rows Scout cannot settle from the screen: tracking and analytics events, and CMS website checks.
   - **setup picked**: the setup block each case starts from, chosen from its Pre-condition ("The user is on step 2 Look
     with Anime selected" starts on Step 2 with Anime). "Not picked" means the Pre-condition names no saved screen, or names
     screens on two different paths. Those cases start from the app's opening screen.
   - **setup_required**: cases that need an account state or test data (5 tickets, an Anime avatar, an old avatar).
   - **contract**: whether the QC repo has an API contract for the ticket, and, under `server_dependent`, the cases whose
     expected result needs server behaviour a real build cannot produce (see below).
2. **The import itself** (`dry_run=false`).
3. **Account check** (`check_before_run`, or the batch dry run `run_suite_by_actor`). It picks an account for each case from the UAT database, counts the
   tickets the cases will spend (a step that taps Bring to life counts as one), and checks each balance. Cases that say no
   account use the default one, Creator. Read `left_out`, `top_up` and `logins_missing` here.
4. **The assistant runs every case in driver mode**, one at a time: it reads the case, walks the setup and steps on the
   phone, checks each expected result against the saved case, and records the result there. Where the spec's wording
   differs from the app, it finds the way like a tester would. Each confirmed path is saved, so later unattended batches
   replay it. A case it cannot run (another account, a photo, a server failure) gets a written reason instead.
   Ask for an unattended batch only if you want Jev, Scout's decision model, to choose the steps with nobody watching.

Before the batch, fix what the dry run lists:

- **`top_up`**: add tickets to that account. An avatarless account starts with 0 tickets.
- **`logins_missing`**: an account kind with no login in your `.env`. Its cases cannot sign in.
- **`left_out`**: no account has the state the case needs, such as an avatar in a given style. Create it in the app, or
  accept that the case ends as "could not run".
- **`readiness`**: what a new area lacks. `no_start_point` lists, by module, cases that would start from the app's opening
  screen: walk those screens once in driver mode and save setup blocks first, and the batch goes far more smoothly.
  `default_account` cases use Creator; check that fits. `unlisted_paid_control` names buttons that look paid: if one
  spends tickets, add it to `data-profiles/apps.json`.

Accounts are named by username and login email, so you can find them in the admin tool.

### Cases that need the server to misbehave

Some cases expect what a real UAT build won't do on demand: the style list failing to load, a preview or story taking too
long, the server rejecting a photo with an error code, or the server sending a different list. Run as they are, they end
Inconclusive. The dry run reads the ticket's API contract from the QC repo (`torilab-ai/project-twomi`,
`04-api-contracts/<ticket>-<slug>/`, read only, through your signed-in `gh`) and lists those cases with a **draft network
fixture** for each: the endpoint the case most likely hits, the contract's own error code and response envelope, and
synthetic values. Nothing is saved. For each draft:

1. Check the endpoint, status and body against the case, and read its `review` notes (for example, the sandbox can delay
   a reply by 30 s at most).
2. Fix it, check it with `validate_sandbox_scenario`, then save it with `save_sandbox_scenario` and attach it to the case
   (or make it a scenario matrix variant).
3. Set up the phone's proxy and test certificate once ([sandbox.md](sandbox.md)) before running those cases.

If `gh` is not signed in, run `gh auth login`. A ticket with no contract gets the list without drafts. Ask the assistant
for `get_ticket_contract` to see a contract's endpoints, error codes and limits on their own.

Known limits today: cases that use the photo picker, need two accounts in one case, or need two phones side by side end as
"could not run" with the reason. Report those as Scout gaps, not app bugs.

## Setup order

1. **Import the cases** from `cases.csv`, or from the QC team's `tc_*.md`.
2. **Prepare data.** Choose the best-fit account for each case from the UAT database. This step is read-only: `check_before_run`, or a dry run of `run_suite_by_actor`, shows the automatic choices and the `fixes`. Pin a different account where you want one. Any case that no account fits needs data created as described in section 3.
3. **Walk each distinct screen once** in driver mode (`mobile_session_start`). Record the exact text, how long screens take to load, and anything below the fold. The cost grows with the number of screens, not the number of cases.
4. **Save the shared part as a setup block** (`save_setup_block`; available once the setup-blocks change is merged), for example "open the create flow at Step 2 with style X". Then record each case's own steps as a typed path. Later tickets in the same flow reuse the blocks.
5. **Turn vague checks into exact text checks** wherever the screen shows the text.
6. **Run the batch** (see [Unattended batches](agents/unattended-runs.md#unattended-batches)).

## What can still interrupt a batch later

- **A new build that changes screens.** A saved path stops at the changed step and hands over to the model. Refresh that path once.
- **Accounts and data changing over time.** Tickets get spent and avatars get created or changed, so check accounts before every batch.
- **Slow servers.** For example, face generation can take from 40 seconds to more than 2 minutes. Waits allow for this, but on a very slow day a few cases can still time out.
