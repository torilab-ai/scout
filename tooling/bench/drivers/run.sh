#!/usr/bin/env bash
# Run both drivers one after another on one device, never at the same time, then print the comparison.
#   tooling/bench/drivers/run.sh SERIAL PACKAGE [ROUNDS]
# Start with the app open on the screen that shows the target control (see README.md).
set -euo pipefail
serial=${1:?serial}; package=${2:?package}; rounds=${3:-20}
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../../.." && pwd)
out="$here/results/$(date +%Y%m%d-%H%M%S)"; mkdir -p "$out"

# Only one UiAutomation client can hold the device: stop whichever driver ran before.
stop_appium_server() { adb -s "$serial" shell am force-stop io.appium.uiautomator2.server >/dev/null 2>&1 || true
                       adb -s "$serial" shell am force-stop io.appium.uiautomator2.server.test >/dev/null 2>&1 || true; }
stop_agent_device() { (cd "$here" && npx --no-install agent-device daemon stop >/dev/null 2>&1) || true; }

stop_agent_device
(cd "$root" && uv run python "$here/bench_appium.py" --serial "$serial" --package "$package" --rounds "$rounds" --out "$out/appium.json")
stop_appium_server
(cd "$here" && node bench_agent_device.mjs --serial "$serial" --package "$package" --rounds "$rounds" --out "$out/agent-device.json")
stop_agent_device

python3 "$here/compare.py" "$out/appium.json" "$out/agent-device.json" | tee "$out/summary.md"
echo "Results: $out"
