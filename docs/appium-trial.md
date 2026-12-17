# Appium Android setup and measurements

Appium is the default Android backend. The previous ADB execution backend
remains available through `--driver adb` or `SCOUT_ANDROID_DRIVER=adb`. Appium handles hierarchy observations, screenshots, app
activation, foreground app lookup, taps, text, swipes, and Back. Android device
discovery, installation checks, metadata, logs, prompt settings, and recording
still use ADB. iOS uses the shared runner through XCUITest; see [iOS setup and limitations](ios-appium.md). Measurements below describe the original Android trial.

## Install and start

Run from the repository root with Node 22.12+ (or another version supported by
Appium 3), an Android SDK, and a JDK installed:

```sh
uv sync
npm ci --prefix tooling/appium
export APPIUM_HOME="$PWD/tooling/appium/.appium"
export ANDROID_HOME=/path/to/Android/sdk
export JAVA_HOME=/path/to/jdk/Contents/Home
tooling/appium/node_modules/.bin/appium driver install uiautomator2@8.7.0
tooling/appium/node_modules/.bin/appium driver doctor uiautomator2
npm --prefix tooling/appium start
```

The manual server command is optional after installation. On the first Appium
operation, Scout reuses a healthy server or starts the bundled server at
127.0.0.1:4723. macOS Android SDK and Java paths are discovered when possible;
set ANDROID_HOME and JAVA_HOME if installed elsewhere. A custom Appium URL
must already be running. Startup failures report the local log or setup steps.

Appium is pinned to 3.8.0; the trial uses UiAutomator2 8.7.0. Server dependencies
and installed drivers stay inside `tooling/appium`. The server listens only on
127.0.0.1:4723 and logs warnings/errors to avoid routine text-entry payload logs.
Do not enable debug logging while entering credentials.

## Choose a backend

```sh
.venv/bin/python -m scout_mobile --driver appium --case /path/to/case.json --package com.example.uat --serial DEVICE_SERIAL
```

Defaults are `SCOUT_ANDROID_DRIVER=appium` and
`SCOUT_APPIUM_URL=http://127.0.0.1:4723`; local `.env` values can override them. Restart the MCP
server and dashboard bridge using the virtual environment. All Agent entrypoints
use that setting. CLI `--driver adb` overrides it. Old processes must be restarted
to load the new implementation. No dashboard backend selector is added yet.

Sessions are opened lazily, use an explicit device serial, preserve application
data (`noReset=true`, `fullReset=false`), and do not automatically launch an app.
The runner controls app activation. Sessions close on completion/error and remain
open during a pending text request. No UI command silently falls back to ADB.
Appium native element lookup must match the observed bounds unambiguously.
The lookup filters for actionable nodes so a label child with the same bounds
as its clickable parent does not create an ambiguous match.

Results record `automation_backend` and Appium session startup milliseconds in
device info. Observation timings include `page_source_ms` in the local trace.
The dashboard accepts and displays backend metadata when runs are imported.

## Per-operation timing harness

`tooling.bench.device_speed` times every device operation a step pays for: screen read (ADB and Appium,
split into page source and parse), the driver-mode snapshot (read + foreground package), screenshots, and the
XPath re-lookup of an observed control. It writes JSON to `runner-output/benchmarks/`.

```sh
.venv/bin/python -m tooling.bench.device_speed --serial DEVICE_SERIAL --samples 6
```

Add `--tap-text "EXACT TEXT"` to also time tap dispatch (UiAutomator2 click gesture against a W3C pointer tap).
The text must match exactly one node that neither it nor any ancestor marks clickable, such as a sheet heading,
so the tap reaches nothing; the harness re-reads the screen afterwards and warns if it changed. Without the flag
it taps, types and launches nothing. Numbers cover device and transport latency only, not model time, settle
waits or rendering.

Reference (Galaxy S22, Twomi UAT comment sheet, 6 samples, 2026-12-01): Appium read 162 ms, ADB read 2454 ms,
snapshot 202 ms, screenshot 574 ms (Appium) / 501 ms (ADB), XPath re-lookup 190 ms, click gesture 42 ms,
W3C pointer tap 116 ms. Since that measurement an Android tap on a just-read screen is a coordinate click
gesture on the observed bounds (42 ms), not a re-lookup and element click (232 ms).
The reads above were taken with the then-default 1000 ms idle wait on a still screen, where it costs nothing.

## Read-only speed comparison

Keep the device on one stable screen, with no other automation running:

```sh
.venv/bin/python -m tooling.bench.android_observation --serial DEVICE_SERIAL --samples 5 --output runner-output/appium-trial/observation-benchmark.json
```

This measures ADB observations followed by Appium observations, with cold Appium
startup measured separately. It prints medians, ranges, element counts, and the
number of distinct screen fingerprints. It performs no taps, saves no screen
content, and calls no model. A changing screen, different element coverage,
batch ordering, or a small sample size limits comparisons. This is not a full
test-run benchmark. Startup and source timings should always be measured separately on a warm session.

### Idle wait and settle check

UiAutomator2 can wait for the app to go idle before every command (`waitForIdleTimeout`). Scout's default is
0 ms (since 2026-12-01; it was 1000 ms). Instead, after an action `wait_for_change` keeps reading the
screen once it changes until two reads match, for at most one second, so a half-animated screen is not returned
and an app that never goes idle no longer pays the wait on every read.

Measured on a Galaxy S22 (Twomi UAT comment sheet, 8 open/close transitions each):

| Setting | Tap + wait for the next screen | Settled screen returned |
| --- | ---: | ---: |
| 1000 ms idle, first changed read (before) | about 1410 ms (232 ms tap + 1178 ms wait) | 8/8 |
| 0 ms idle + settle check (default) | 1044 ms median | 8/8 |

An earlier probe on the same screen saw the first changed read still mid-animation in 2 of 6 transitions with a
1000 ms idle wait, and in 5 of 6 with 0 ms. Reads during an animation are slow at any setting (about 500 ms),
so most of a transition's time is the app's own animation.

`SCOUT_APPIUM_IDLE_TIMEOUT_MS` (0–10000) overrides the default, for example from `.env`. At 1000 or more the
settle check is off, because UiAutomator2's own wait already settles the screen; this reproduces the earlier
behaviour exactly. With `--idle-timeout-ms`, the observation benchmark compares settings.

Contract checks: `.venv/bin/python -m unittest discover -s checks`.

## Initial local measurements (2026-10-02)

On `emulator-5554`, a debug app's stable Settings screen, five observations
per backend (ADB first):

| Measurement | ADB | Appium, idle timeout 1000 ms |
| --- | ---: | ---: |
| Median observation | 2549 ms | 45 ms |
| Range | 2240–2742 ms | 43–197 ms |
| Appium session startup, separate | — | 2888 ms |
| Last actionable control count | 14 | 14 |
| Last visible text length | 238 | 238 |

Both batches had one stable screen fingerprint internally. These measurements
show a substantial observation improvement on this screen, not an end-to-end
speed guarantee. An earlier animated home-screen comparison with default
Appium settings returned different element coverage and is not a fair speed
comparison. A physical-device profile navigation smoke test has also passed. Authentication
entry and typing have not been benchmarked.
Raw local metrics are in `runner-output/appium-trial/settings-benchmark.json`.

Official references: [UiAutomator2 driver](https://github.com/appium/appium-uiautomator2-driver)
and [Appium Python client](https://github.com/appium/python-client).
