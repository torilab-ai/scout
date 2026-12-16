# New teammate setup

Scout runs on the computer your phone is plugged into: the runner, Appium and
your own dashboard database all live there. Setup is one command, or one
sentence to your assistant. Both run the same script, and both are safe to repeat.

## Set up

Clone the repository first:

```sh
git clone https://github.com/torilab-ai/scout.git
cd scout
```

Then pick one:

**Ask Claude (recommended).** Start Claude Code in the `scout` folder, approve
the `scout` MCP server when asked, and say:

> Set up Scout on this machine.

Add "for iPhone too" if you test iOS. Claude runs `scripts/setup.sh`, explains
anything missing, asks before installing software, and tells you which `.env`
keys to fill. It never asks for the key values.

**Or run it yourself.**

```sh
scripts/setup.sh          # add --ios for iPhone testing
```

Either way you end with the Python environment, Appium and its drivers,
agent-browser with its Chrome for website testing (skip it with `--no-web`), the
dashboard with a migrated database, and a `.env` file.

**After a pull.** Setup turns on the repository's git hooks. When a pull or a
branch switch changes something setup installs (a pinned tool, a dependency, a
database migration), git prints a notice. Run `scripts/setup.sh` when you see
it, and finished steps are skipped. Set `SCOUT_AUTO_SETUP=1` in your shell to
have pulls run setup for you. `diagnose_environment` also reports an outdated
setup, so Claude can tell you too.

## What only you can do

The script reports these; it cannot do them for you.

- [ ] **Install missing system tools** it lists (uv, Node.js 22.13+, Android SDK
      and `adb`, a JDK; Xcode for iOS). Claude can install them with your OK.
- [ ] **Fill `.env`** in your editor. Never paste these values into chat, test
      cases or commits.
  - `TYPESAFE_API_KEY`: the Jev model key; ask the team lead how keys are issued.
  - `SCOUT_TEST_EMAIL` / `SCOUT_TEST_PASSWORD`: **your own** disposable UAT
    account. Don't share one with a teammate (concurrent sessions break login
    tests) and never use production credentials. See [test account setup](test-account.md).
  - Real iPhone only (not simulators): the `SCOUT_IOS_*` signing values, after
    [signing WebDriverAgent](ios-appium.md#sign-webdriveragent-physical-iphone-only)
    once in Xcode.
- [ ] **Connect the phone.** Android: turn on USB debugging and tap Allow on the
      phone. Some UAT builds reject emulators. iOS: trust the Mac and turn on
      Developer Mode.
- [ ] **Install the UAT build** of the app under test.

After editing `.env`, reload the `scout` MCP server (Claude Code: `/mcp`), then
check everything is green:

```sh
scripts/setup.sh --check
```

## After updating Scout

Do this after every `git pull` of `develop`. It takes a few minutes; finished steps are skipped.

1. **Pull and run setup.**
   ```sh
   git switch develop
   git pull
   scripts/setup.sh
   ```
   It must end with a Summary and no ✗ lines; fix any ✗ it lists and rerun. Setup also migrates the dashboard
   database and enables a git hook that tells you after a pull when setup must run again.
2. **Check `.env`** in your editor (never paste values in chat). For Twomi UAT it needs:

   | Key | What |
   |---|---|
   | `SCOUT_UAT_TEST_PASSWORD` | The shared UAT test-account password, from your QA lead |
   | `SCOUT_UAT_TEST_PASSWORD_2`, `_3`, … | Every other password QA's accounts use; Scout finds each account's own |
   | `SCOUT_UAT_DB_URL` | Read-only UAT database login, from your QA lead |
   | `TYPESAFE_API_KEY` | Already set if Scout ran before |
   | `SCOUT_GUARDS` | `off` (the default), so runs are not blocked by the ticket limit or the app boundary |

   No account emails go here: Scout picks a fitting account and reads its email from the database.
3. **Reload Scout.** In Claude Code: `/mcp` → **scout** → **Reconnect**. Scout runs as two processes, and both must
   load the new code:
   - the **MCP server** (the `scout` tools) loads it on reconnect;
   - the **bridge**, which runs saved cases and batches on the phone (port 8765), restarts by itself on the next run
     once nothing is running on it. A batch still going keeps the old code until it ends; to apply a fix mid-batch,
     stop the batch (`stop_run`), wait for `stopped`, then resume it with `resume_session_id`.

   **Set up before December 16, 2026?** Your bridge predates automatic restarts. Stop it once, with no batch running:
   ```sh
   pkill -f scout_mobile.local_server
   ```
4. **Check it is green.**
   ```sh
   scripts/setup.sh --check
   ```
   Then ask your assistant to run `diagnose_environment` for your phone: `setup`, `scout_code` and `devices` are ready, and
   `devices` lists your phone. The batch dry run lists anything behind under `code_warnings`.
5. **Phone.** USB debugging on and **Allow** tapped; the UAT build (`com.torilab.twomi.uat`) installed; unlocked and
   plugged in. A batch may sign accounts in and out.

Then run a ticket from the QC team's list (the `.md` file, a `.csv`, or a Google Sheets link shared as *Anyone with
the link: Viewer*) as described in [Testing from a QC test case file](ticket-inputs.md#testing-from-a-qc-test-case-file).

## Try it

Ask your assistant:

> On my Android device, open the app and confirm the home screen appears.

- [ ] It reports the result with a dashboard link, and the run is in the
      dashboard with a trace

Scout starts the dashboard and Appium when a run needs them. To open the
dashboard yourself, run `cd dashboard && npm run dev` and go to
[localhost:5173](http://localhost:5173) (no sign-in). Create a workspace named
the way your team agreed for your app.

Only one controller may drive a device at a time, so don't share a phone with a
teammate's running session.

## Load the team's shared cases

Ask your assistant to import the team's exported case JSON with
`import_test_cases` (dry run first), or a `cases.csv` from the
`generate-test-cases` skill or a QC team `tc_*.md` file with `import_generated_test_cases`
(see [Testing from a QC test case file](ticket-inputs.md#testing-from-a-qc-test-case-file)). Then run one
saved case end to end and check that its result is in your dashboard.

Before filing a bug from a Failed run, review the checkpoint evidence: a
violated checkpoint is a possible bug until a person accepts it.

## Before you test a ticket

Read [what Scout needs to test a ticket](ticket-inputs.md). It lists the inputs to collect before the first batch, including the spec, app build, phone, accounts, data and decisions, and the setup order to follow.

## If something fails

- Setup: rerun `scripts/setup.sh --doctor` for Appium's driver checks.
- Web sessions fail with "agent-browser is not installed": rerun `scripts/setup.sh`.
- Dashboard says "Workspace unavailable" or returns 503: the local database is
  behind. Restart it (`npm run dev` migrates on start) or rerun `scripts/setup.sh`.
  Use `localhost` or `127.0.0.1` on the same computer; other addresses get no
  local sign-in.
- Runs: check the run's folder and the `*.log` files in `runner-output/`, then
  [Appium setup](appium-trial.md) or [iOS setup](ios-appium.md).
- Claude Desktop or Codex instead of Claude Code: add the MCP server by hand;
  see [MCP setup](mcp.md#setup).

## Reference

| Script option | Effect |
| --- | --- |
| `--ios` | Also install the XCUITest driver and check Xcode |
| `--check` | Report status only, change nothing |
| `--doctor` | Also run Appium's driver doctor |
| `--no-dashboard` | Skip the dashboard |

The manual steps the script replaces are in [Appium setup](appium-trial.md#install-and-start),
[iOS host setup](ios-appium.md#host-setup) and the [dashboard README](../dashboard/README.md).
