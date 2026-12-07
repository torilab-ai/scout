# Web testing with agent-browser

Scout tests websites the same way it tests phones. `platform="Web"` uses
[agent-browser](https://github.com/vercel-labs/agent-browser) to drive Chrome
instead of Appium. Driver mode, refs, `mobile_check`, saved cases, the guards
and the evidence work as they do on Android and iOS. On top of those, Web-only
tools expose agent-browser's abilities: navigation, dialogs, tabs, frames,
network mocks, storage, device emulation, audits and captures.

## Install

`scripts/setup.sh` installs the pinned agent-browser into
`tooling/agent-browser` and downloads Chrome for Testing once per machine
(about 190 MB, into `~/.agent-browser`). Use `--no-web` to skip it. Scout uses
the pinned copy first, so every teammate runs the same version. Set
`SCOUT_AGENT_BROWSER` only to use another binary.

To upgrade, change the version in `tooling/agent-browser/package.json`, run
`npm install --prefix tooling/agent-browser`, and commit both files.
Teammates get a notice after their next pull (see below).

### Getting notified after a pull

Setup sets `core.hooksPath` to `.githooks`. After a pull, a rebase or a branch
switch, the hooks run `scripts/setup_stamp.py`, which compares what setup
installs from (lockfiles, `pyproject.toml`, `uv.lock`, `scripts/setup.sh`,
dashboard migrations) with what was there when setup last succeeded. If
something changed, git prints which files changed and asks you to rerun
`scripts/setup.sh`. With `SCOUT_AUTO_SETUP=1` it runs setup itself.
`diagnose_environment` reports the same state as `setup` (`ready`, `outdated`
or `missing`), and `web_browser` reports whether agent-browser is installed.

Hooks are set up by the first setup run. Anyone who pulls before ever running
it finds out through `diagnose_environment`, or through the Web session error
that points to `scripts/setup.sh`.

## Driver session

```
mobile_session_start(platform="Web", package="https://staging.example.com/login")
```

- `package` is the start URL. A bare host gets `https://` added. The session's
  package becomes the site's host, and actions run only while the page is on that
  host. Use `allowed_packages` to list up to 5 other hosts the user approved, such
  as an SSO domain.
- No serial is needed. Each session gets its own agent-browser session and
  browser, named in `device`. Set `SCOUT_WEB_HEADED=1` to show the window.
- On Web, `mobile_tap` clicks, `mobile_type` fills a field, `mobile_swipe`
  scrolls with the mouse wheel and `mobile_back` is the browser's Back.
- **Dialogs.** While an `alert`, `confirm` or `prompt` is open, a snapshot shows
  the dialog: its message, plus OK and Cancel controls (and a text field for a
  prompt). Tap them to answer. OK is guarded together with the dialog's text, so
  "Delete your account?" is refused when `allow_delete_account=false`. Other
  page reads return `DIALOG_OPEN` until the dialog is answered. No screenshot is
  taken of a dialog step, because Chrome cannot capture the page while one is
  open.

## Web-only tools

Each tool takes the `session_id` of a Web session.

**`web_act`** changes the page. It goes through the same path as `mobile_tap`:
the ref is resolved strictly, the guards apply, the step is recorded with a
screenshot, and the reply carries the new snapshot.

| action | arguments | does |
|---|---|---|
| `navigate`, `pushstate`, `tab_new` | `url` (session host or `allowed_packages`) | open a URL, SPA navigation, new tab |
| `reload`, `forward` | | browser reload and forward |
| `press_key` | `value`: `Enter`, `Tab`, `Escape`, `ArrowDown`, `Control+a` ... | keyboard |
| `hover`, `focus`, `scroll_into_view`, `dblclick` | `ref` | pointer and focus |
| `select` | `ref`, `value` or `values` | choose `<select>` or ARIA listbox options |
| `upload` | `ref`, `files` (local paths) | file inputs |
| `drag` | `ref`, `target_ref` | drag and drop |
| `dialog_accept`, `dialog_dismiss` | `value`: prompt text | answer a dialog (or tap OK / Cancel) |
| `tab_switch`, `tab_close` | `value`: tab id such as `t2` | tabs (ids from `web_inspect tabs`) |
| `frame`, `frame_main` | `ref` of an iframe | act inside an iframe, then return |
| `wait_url`, `wait_load` | `value`: URL pattern, or `load` / `domcontentloaded` / `networkidle` | explicit waits |

**`web_eval`** runs JavaScript in the page and returns its result. A script
can do anything the page can, so it is recorded as a step. Prefer typed actions.

**`web_inspect`** only reads: `console`, `errors`, `network_requests` (`value`
filters by URL), `network_request` (`value`: request id, with bodies),
`cookies` (values redacted), `storage_local`, `storage_session`, `tabs`,
`dialog`, `title`, `url`, `vitals` (Core Web Vitals), `a11y` (axe-core audit;
`value`: tags such as `wcag2a,wcag2aa`), `diff_snapshot`, and for one `ref`:
`html`, `text`, `value`, `attr` (`value`: name), `styles`, `box`, `count`,
`visible`, `enabled`, `checked`. Password values are never read back. These are
evidence for you; record verdicts with `mobile_check`.

**`web_browser`** sets up the browser and captures artifacts:

- Emulation: `viewport` (`width`, `height`), `device` (`value`: `iPhone 16 Pro`,
  `Pixel 9` ...; an unknown name lists the supported ones), `geolocation`,
  `offline` (`enabled`), `headers` (`body`; Authorization and Cookie are
  refused), `color_scheme` (`dark` / `light`), `reduced_motion`.
- State: `cookie_set`, `cookies_clear`, `storage_set` / `storage_clear`
  (`url="session"` for sessionStorage), `state_save` / `state_load` / `states`.
  Saved states live in `runner-output/web-states` (git-ignored). Use them to sign
  in once and start later sessions already signed in.
- Network: `route` (`url` pattern, with `abort=true` or a mock `body`),
  `unroute`, `har_start` / `har_stop`, `network_clear`. For contract-checked
  fixtures, use Scout's network sandbox.
- Captures go to the run folder as `web-<name>.<ext>`: `har_stop`,
  `trace_start` / `trace_stop`, `record_start` / `record_stop` (needs ffmpeg),
  `pdf`, and `screenshot_diff` against a baseline PNG (`name`) in the run folder
  or `runner-output/web-baselines`.

### Left out on purpose

These agent-browser features are not exposed, because each one either handles
secrets or lets actions bypass Scout's guards and evidence:

- the auth vault and `set credentials`: use `mobile_type credential=` or a saved state
- plugins, saved flows and WebMCP
- the clipboard
- CDP attach, DevTools `inspect` and streaming
- React DevTools, which needs a special launch

## Saved cases and suites

A saved case with `platform: "Web"` stores its start URL (or host) in `app_id`.
Run it with `run_test_case(..., serial="web")` or `run_test_suite(platform="Web",
serial="web")`. Each run opens a fresh browser at the start URL, whatever the
`start_mode`. Typed text works as on phones: the run asks for it with
`awaiting_input`, and you supply it with `enter_text`. In the dashboard, choose
Web in the case form's Platform field and in the platform filter. Web runs show
the browser version and console log instead of an OS version and logcat.

## Not yet supported

- `import_generated_test_cases`, `run_mobile_test_from_prompt` and
  `run_test_suite_on_both_platforms` accept only Android and iOS.
- Mobile browsers: Chrome on Android and Safari on iOS. Use `web_browser device`
  to emulate a phone in desktop Chrome.
