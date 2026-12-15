# What Scout needs to test a ticket

Most of the work for a ticket happens once, when you set it up. After that, every batch is mostly replay: about a minute per case, with no model and the same result each time. A batch that starts without this setup finishes quickly, but most cases end Inconclusive. It looked fast only because the cases gave up. Collect the inputs below before the first batch.

## Inputs

### 1. The ticket (required)

- **Ticket key and spec**: the Jira acceptance criteria and the Confluence spec. Generate cases from them with the `generate-test-cases` skill, which produces `cases.csv`. Import that file with `import_generated_test_cases`, doing a dry run first.
- **Expected behaviour in on-screen words**: exact labels, messages and limits, such as "300 characters" or "Create her face is disabled when the box is empty". Each one becomes an exact text check that needs no model. A vague expectation such as "the screen looks right" needs a model judge and often ends Inconclusive.

### 2. The app and device (required)

- **App ID and build under test**, installed on the phone. For example, `com.torilab.twomi.uat` 1.22.0-UAT.
- **Which phone**, by its serial number from `adb devices -l`.
- **Nobody else uses the phone while a batch runs.** Do not install a build, press Run in Android Studio, or drive the phone by hand during a batch. An install stops the app and loses the case that was running. If you need to install, stop the batch first and resume it afterwards with `resume_session_id`.
- **Where each flow starts**, if the spec does not make it clear.

### 3. Accounts and data (required)

- **The shared UAT test password or passwords**, stored in `.env` as `SCOUT_UAT_TEST_PASSWORD` (and `_2`). See [test account setup](test-account.md). Never send a password in chat or put one in a case.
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

## Setup order

1. **Import the cases** from `cases.csv`.
2. **Prepare data.** Choose the best-fit account for each case from the UAT database. This step is read-only: `check_before_run`, or a dry run of `run_suite_by_actor`, shows the automatic choices and the `fixes`. Pin a different account where you want one. Any case that no account fits needs data created as described in section 3.
3. **Walk each distinct screen once** in driver mode (`mobile_session_start`). Record the exact text, how long screens take to load, and anything below the fold. The cost grows with the number of screens, not the number of cases.
4. **Save the shared part as a setup block** (`save_setup_block`; available once the setup-blocks change is merged), for example "open the create flow at Step 2 with style X". Then record each case's own steps as a typed path. Later tickets in the same flow reuse the blocks.
5. **Turn vague checks into exact text checks** wherever the screen shows the text.
6. **Run the batch** (see [Running a batch](../AGENTS.md#running-a-batch)).

## What can still interrupt a batch later

- **A new build that changes screens.** A saved path stops at the changed step and hands over to the model. Refresh that path once.
- **Accounts and data changing over time.** Tickets get spent and avatars get created or changed, so check accounts before every batch.
- **Slow servers.** For example, face generation can take from 40 seconds to more than 2 minutes. Waits allow for this, but on a very slow day a few cases can still time out.
