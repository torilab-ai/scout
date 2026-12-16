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

Scout runs as two processes, and both must load the new code:

- **The MCP server** (the `scout` tools in Claude Code). Reload it with `/mcp` after every `git pull`.
- **The bridge**, which runs saved cases and batches on the phone (port 8765). Scout restarts it by itself on the next
  run once nothing is running on it. A batch that is still going keeps the old code until it ends.

If you need a fix inside a batch that is already running, stop the batch (`stop_run`), wait until it says `stopped`,
then resume it with `resume_session_id`: the cases not reached run on the new code. `diagnose_environment` and the
batch dry run say when either process is behind (`scout_code` / `code_warnings`).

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
