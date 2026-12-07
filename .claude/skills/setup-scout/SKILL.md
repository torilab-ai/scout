---
name: setup-scout
description: Set up Scout on this machine for a new teammate, or check an existing setup — runs scripts/setup.sh, explains what is missing, installs system tools only with the user's OK, and lists the .env keys the user must fill without ever reading their values. Use when asked to "set up Scout", "install Scout", "get Scout running", "onboard me", "check my setup", or after a pull when Scout stops working.
---

# setup-scout

`scripts/setup.sh` does the whole install and is safe to rerun. Your job is to
run it, read its summary, and walk the user through the few things only they
can do. `docs/onboarding.md` is the human version of this flow.

## Steps

1. **Platform.** If the user mentioned iPhone or iOS, add `--ios`. Web testing
   (agent-browser and its Chrome, about 190 MB) is installed by default; add
   `--no-web` only if the user says they will never test websites. Don't ask.
2. **Run** `scripts/setup.sh [--ios]` from the repository root. It takes a few
   minutes on a fresh machine (npm installs); run it in the background if your
   shell times out sooner.
3. **Read the summary.** Lines start with ✓ (done), ! (needs the user) or ✗
   (failed). The script stops after step 1 if prerequisites are missing.
4. **Missing system tools (✗ in Prerequisites).** Show the hint the script
   printed and ask before installing anything (Homebrew casks, Xcode, the
   Android SDK). After installing, rerun the script. Never run `sudo` yourself;
   give the user the command.
5. **`.env`.** The script names any empty required key. Tell the user which keys
   to fill and that they edit `.env` themselves (see the key list in
   `docs/onboarding.md`). Never open, print, grep for values in, or write `.env`,
   and never ask for the values in chat. If the user pastes one anyway, don't
   repeat it, and tell them to put it in `.env` instead.
6. **Devices.** Relay the script's hint for `unauthorized` or `offline` devices
   (unlock the phone, tap Allow). No device is a warning, not a failure.
7. **Other failures** (`uv sync`, `npm ci`, driver install, database
   migration): read the indented output above the ✗ line, fix the cause if it is
   in this repository or the local toolchain, and rerun. Rerun with `--doctor`
   for Appium driver problems.
8. **Finish.** Once the user has filled `.env`, ask them to reload the `scout`
   MCP server (`/mcp` in Claude Code), then run `scripts/setup.sh --check` and
   confirm every line is ✓ or an expected device warning.

## Report

End with a short status: what was installed, what still needs the user (as a
checklist), and the first thing to try once everything is green, for example
"On my Android device, open the app and confirm the home screen appears."

Don't start a device run as part of setup unless the user asks for one.
