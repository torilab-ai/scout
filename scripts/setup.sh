#!/usr/bin/env bash
# One-command local setup for Scout. Safe to rerun: each step skips work that is
# already done. It never installs system software (uv, Node, JDK, Android SDK,
# Xcode); it reports what is missing and how to get it.
#
#   scripts/setup.sh              # Android + Web (agent-browser) + dashboard
#   scripts/setup.sh --ios        # also the iOS (XCUITest) driver
#   scripts/setup.sh --check      # report only, change nothing
#   scripts/setup.sh --help
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

UIAUTOMATOR2_VERSION="8.7.0"
XCUITEST_VERSION="12.13.3"
NODE_MIN="22.13.0"

WITH_IOS=0
WITH_DASHBOARD=1
WITH_WEB=1
CHECK_ONLY=0
RUN_DOCTOR=0

usage() {
  sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Options:
  --ios            Install and check the iOS driver (macOS with Xcode only)
  --no-dashboard   Skip dashboard install, build and database migration
  --no-web         Skip agent-browser and its Chrome (Web platform)
  --doctor         Also run Appium's driver doctor (slower, more detail)
  --check          Report status only; install and change nothing
  -h, --help       Show this help
EOF
}

for arg in "$@"; do
  case "$arg" in
    --ios) WITH_IOS=1 ;;
    --no-dashboard) WITH_DASHBOARD=0 ;;
    --no-web) WITH_WEB=0 ;;
    --doctor) RUN_DOCTOR=1 ;;
    --check) CHECK_ONLY=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then
  C_OK=$'\033[32m'; C_WARN=$'\033[33m'; C_FAIL=$'\033[31m'; C_DIM=$'\033[2m'; C_B=$'\033[1m'; C_0=$'\033[0m'
else
  C_OK=; C_WARN=; C_FAIL=; C_DIM=; C_B=; C_0=
fi

SUMMARY=()
FAILED=0
ok()   { echo "  ${C_OK}✓${C_0} $1"; SUMMARY+=("${C_OK}✓${C_0} $1"); }
warn() { echo "  ${C_WARN}!${C_0} $1"; SUMMARY+=("${C_WARN}!${C_0} $1"); }
fail() { echo "  ${C_FAIL}✗${C_0} $1"; SUMMARY+=("${C_FAIL}✗${C_0} $1"); FAILED=1; }
hint() { echo "    ${C_DIM}→ $1${C_0}"; }
step() { echo; echo "${C_B}== $1${C_0}"; }
have() { command -v "$1" >/dev/null 2>&1; }

# version_ge A B: true when version A >= B
version_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n1)" = "$2" ]; }

# Run a command, indenting its output; return its status.
run() {
  echo "    ${C_DIM}\$ $*${C_0}"
  "$@" 2>&1 | sed 's/^/      /'
  return "${PIPESTATUS[0]}"
}

OS="$(uname -s)"

# --------------------------------------------------------------------------
step "1/8 Prerequisites"

if have uv; then
  ok "uv $(uv --version 2>/dev/null | awk '{print $2}')"
else
  fail "uv not found"
  hint "install: https://docs.astral.sh/uv/  (macOS: brew install uv)"
fi

NODE_OK=0
if have node; then
  NODE_VERSION="$(node -v | sed 's/^v//')"
  if version_ge "$NODE_VERSION" "$NODE_MIN"; then
    ok "Node.js $NODE_VERSION"; NODE_OK=1
  else
    fail "Node.js $NODE_VERSION is older than $NODE_MIN"
    hint "upgrade Node (macOS: brew upgrade node, or nvm install 22)"
  fi
else
  fail "Node.js not found (need $NODE_MIN+)"
  hint "macOS: brew install node"
fi

# Android SDK: same discovery order as scout_mobile/appium_runtime.py
if [ -z "${ANDROID_HOME:-}" ]; then
  if [ -n "${ANDROID_SDK_ROOT:-}" ]; then
    ANDROID_HOME="$ANDROID_SDK_ROOT"
  elif [ "$OS" = "Darwin" ] && [ -d "$HOME/Library/Android/sdk" ]; then
    ANDROID_HOME="$HOME/Library/Android/sdk"
  elif [ -d "$HOME/Android/Sdk" ]; then
    ANDROID_HOME="$HOME/Android/Sdk"
  fi
fi
if [ -n "${ANDROID_HOME:-}" ] && [ -d "$ANDROID_HOME" ]; then
  export ANDROID_HOME
  ok "Android SDK at $ANDROID_HOME"
else
  unset ANDROID_HOME
  fail "Android SDK not found (ANDROID_HOME unset, no default location)"
  hint "install Android Studio or the command-line tools, then export ANDROID_HOME"
fi

ADB=""
if [ -n "${ANDROID_HOME:-}" ] && [ -x "$ANDROID_HOME/platform-tools/adb" ]; then
  ADB="$ANDROID_HOME/platform-tools/adb"
elif have adb; then
  ADB="$(command -v adb)"
fi
if [ -n "$ADB" ]; then ok "adb at $ADB"; else
  fail "adb not found"
  hint "install SDK platform-tools (macOS: brew install --cask android-platform-tools)"
fi

if [ -z "${JAVA_HOME:-}" ] && [ "$OS" = "Darwin" ] && [ -x /usr/libexec/java_home ]; then
  JAVA_HOME="$(/usr/libexec/java_home 2>/dev/null || true)"
fi
if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
  export JAVA_HOME
  ok "JDK at $JAVA_HOME"
else
  unset JAVA_HOME
  fail "JDK not found (UiAutomator2 needs one)"
  hint "macOS: brew install --cask temurin, or use Android Studio's bundled JBR and export JAVA_HOME"
fi

if [ "$WITH_IOS" = 1 ]; then
  if [ "$OS" != "Darwin" ]; then
    fail "--ios needs macOS"
  elif XCODE_DIR="$(xcode-select -p 2>/dev/null)" && [[ "$XCODE_DIR" == *.app/Contents/Developer ]]; then
    ok "Xcode at $XCODE_DIR"
    if ! xcodebuild -checkFirstLaunchStatus >/dev/null 2>&1; then
      warn "Xcode first-launch setup is not complete"
      hint "open Xcode once, or run: sudo xcodebuild -runFirstLaunch"
    fi
  else
    fail "full Xcode is not selected (xcode-select points to ${XCODE_DIR:-nothing})"
    hint "install Xcode, then: sudo xcode-select -s /Applications/Xcode.app/Contents/Developer"
  fi
fi

if [ "$FAILED" = 1 ]; then
  echo
  echo "${C_FAIL}Fix the prerequisites above, then rerun scripts/setup.sh.${C_0}"
  exit 1
fi

# --------------------------------------------------------------------------
step "2/8 Python environment"
if [ "$CHECK_ONLY" = 1 ]; then
  if [ -x .venv/bin/python ]; then ok ".venv present"; else warn ".venv missing (run without --check)"; fi
elif run uv sync --inexact; then  # --inexact keeps optional extras (e.g. sandbox) a teammate installed
  ok "uv sync (keeps installed extras)"
else
  fail "uv sync failed"
fi

# --------------------------------------------------------------------------
step "3/8 Local secrets (.env)"
if [ ! -f .env ]; then
  if [ "$CHECK_ONLY" = 1 ]; then
    warn ".env missing"
  else
    cp .env.example .env && chmod 600 .env
    ok "created .env from .env.example (owner-only)"
  fi
else
  ok ".env exists (left unchanged)"
fi
if [ -f .env ]; then
  # Report names of empty required keys only; never print values.
  missing=()
  for key in TYPESAFE_API_KEY SCOUT_TEST_EMAIL SCOUT_TEST_PASSWORD; do
    if ! grep -Eq "^${key}=.+" .env; then missing+=("$key"); fi
  done
  if [ "$WITH_IOS" = 1 ] && ! grep -Eq "^SCOUT_IOS_TEAM_ID=.+" .env; then
    missing+=("SCOUT_IOS_TEAM_ID")
  fi
  if [ "${#missing[@]}" -gt 0 ]; then
    warn "fill in .env: ${missing[*]}"
    hint "edit .env locally; never paste these values into chat. See docs/test-account.md"
  else
    ok "required .env keys are set"
  fi
fi

# --------------------------------------------------------------------------
step "4/8 Appium and drivers"
export APPIUM_HOME="$ROOT/tooling/appium/.appium"
APPIUM="$ROOT/tooling/appium/node_modules/.bin/appium"

# Reinstall npm deps only when the lockfile changed since the last install.
npm_ci_if_needed() {
  local dir="$1" label="$2"
  if [ -f "$dir/node_modules/.package-lock.json" ] && \
     [ ! "$dir/package-lock.json" -nt "$dir/node_modules/.package-lock.json" ]; then
    ok "$label dependencies up to date"
    return 0
  fi
  if [ "$CHECK_ONLY" = 1 ]; then warn "$label dependencies need install"; return 0; fi
  if run npm ci --prefix "$dir"; then ok "$label dependencies installed"; else fail "$label npm ci failed"; return 1; fi
}

driver_version() {
  [ -x "$APPIUM" ] || return 0
  "$APPIUM" driver list --installed --json 2>/dev/null | \
    node -e 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{try{const v=JSON.parse(s)[process.argv[1]];if(v&&v.installed)process.stdout.write(v.version)}catch{}})' "$1"
}

ensure_driver() {
  local name="$1" want="$2" have_version
  have_version="$(driver_version "$name")"
  if [ "$have_version" = "$want" ]; then
    ok "Appium driver $name@$want"
  elif [ "$CHECK_ONLY" = 1 ]; then
    warn "Appium driver $name@$want not installed (found: ${have_version:-none})"
  else
    if [ -n "$have_version" ]; then run "$APPIUM" driver uninstall "$name" >/dev/null; fi
    if run "$APPIUM" driver install "$name@$want"; then
      ok "Appium driver $name@$want installed"
      warn "restart any running Appium server to load $name@$want"
    else
      fail "installing $name@$want failed"
    fi
  fi
  if [ "$RUN_DOCTOR" = 1 ] && [ -n "$(driver_version "$name")" ]; then
    run "$APPIUM" driver doctor "$name" || warn "$name doctor reported problems (see above)"
  fi
}

if npm_ci_if_needed tooling/appium "Appium"; then
  ensure_driver uiautomator2 "$UIAUTOMATOR2_VERSION"
  if [ "$WITH_IOS" = 1 ]; then ensure_driver xcuitest "$XCUITEST_VERSION"; fi
fi

# --------------------------------------------------------------------------
step "5/8 Web browser (agent-browser)"
AGENT_BROWSER="$ROOT/tooling/agent-browser/node_modules/.bin/agent-browser"
AGENT_BROWSER_VERSION="$(node -p 'require("./tooling/agent-browser/package.json").devDependencies["agent-browser"]' 2>/dev/null)"
if [ "$WITH_WEB" = 0 ]; then
  echo "  skipped (--no-web)"
elif npm_ci_if_needed tooling/agent-browser "agent-browser"; then
  found="$("$AGENT_BROWSER" --version 2>/dev/null | awk '{print $2}')"
  if [ -n "$found" ] && [ "$found" = "$AGENT_BROWSER_VERSION" ]; then ok "agent-browser $found"
  elif [ "$CHECK_ONLY" = 1 ]; then warn "agent-browser $AGENT_BROWSER_VERSION not installed (found: ${found:-none})"
  else fail "agent-browser $AGENT_BROWSER_VERSION did not install (found: ${found:-none})"; fi
  # Chrome for Testing, downloaded once per machine into ~/.agent-browser (about 190 MB).
  if ls -d "$HOME"/.agent-browser/browsers/chrome-* >/dev/null 2>&1; then
    ok "Chrome for Testing installed"
  elif [ "$CHECK_ONLY" = 1 ]; then
    warn "Chrome for Testing missing (run without --check; about 190 MB)"
  elif [ -x "$AGENT_BROWSER" ] && run "$AGENT_BROWSER" install; then
    ok "Chrome for Testing installed"
  else
    fail "agent-browser install (Chrome download) failed"
    hint "Linux may need system libraries: $AGENT_BROWSER install --with-deps"
  fi
fi

# --------------------------------------------------------------------------
step "6/8 Dashboard"
if [ "$WITH_DASHBOARD" = 0 ]; then
  echo "  skipped (--no-dashboard)"
elif npm_ci_if_needed dashboard "Dashboard"; then
  # Local use needs no build (npm run dev serves the source); the database must be migrated.
  # npm run dev also migrates on every start, so this only saves the first start's wait.
  if [ "$CHECK_ONLY" = 1 ]; then
    pending="$(cd dashboard && node scripts/migrate-local.mjs --status 2>/dev/null | grep -c '^pending' || true)"
    if [ "${pending:-0}" = 0 ]; then ok "local database up to date"; else warn "local database has $pending pending migration(s) (applied on next npm run dev)"; fi
  elif (cd dashboard && run npm run db:migrate); then
    ok "local database migrated"
  else
    fail "database migration failed"
  fi
fi

# --------------------------------------------------------------------------
step "7/8 Devices"
if [ -n "$ADB" ]; then
  devices="$("$ADB" devices -l 2>/dev/null | tail -n +2 | sed '/^$/d')"
  if [ -z "$devices" ]; then
    warn "no Android device attached"
    hint "plug in a device with USB debugging on and accept the prompt on the phone"
  else
    while IFS= read -r line; do
      serial="$(echo "$line" | awk '{print $1}')"; state="$(echo "$line" | awk '{print $2}')"
      model="$(echo "$line" | grep -o 'model:[^ ]*' | cut -d: -f2)"
      case "$state" in
        device) ok "Android $serial ${model:+($model)} ready" ;;
        unauthorized) warn "Android $serial unauthorized"; hint "unlock the phone and tap Allow on the USB debugging prompt" ;;
        *) warn "Android $serial is $state"; hint "reconnect the cable, or: $ADB kill-server" ;;
      esac
    done <<< "$devices"
  fi
fi
if [ "$WITH_IOS" = 1 ] && [ "$OS" = "Darwin" ]; then
  # devicectl states: connected / available (paired) / unavailable (not reachable now)
  ios="$(xcrun devicectl list devices 2>/dev/null | awk 'NR>2 && (/ connected / || / available /)' | wc -l | tr -d ' ')"
  booted="$(xcrun simctl list devices booted 2>/dev/null | grep -c Booted || true)"
  if [ "${ios:-0}" -gt 0 ] || [ "${booted:-0}" -gt 0 ]; then
    ok "iOS: ${ios:-0} paired device(s), ${booted:-0} booted simulator(s)"
  else
    warn "no paired iOS device or booted simulator"
  fi
fi

# --------------------------------------------------------------------------
step "8/8 Updates after pull"
if [ "$(git config --get core.hooksPath 2>/dev/null)" = ".githooks" ]; then
  ok "git hooks report tooling changes after a pull"
elif [ "$CHECK_ONLY" = 1 ]; then
  warn "git hooks not enabled (run without --check)"
elif git config core.hooksPath .githooks; then
  ok "git hooks enabled: a pull that changes Scout's tooling tells you to rerun setup"
  hint "set SCOUT_AUTO_SETUP=1 in your shell to have pulls run setup for you"
else
  warn "could not enable git hooks (git config core.hooksPath .githooks)"
fi
if [ "$CHECK_ONLY" = 1 ]; then
  stamp="$(python3 scripts/setup_stamp.py 2>/dev/null)"
  case "$stamp" in current) ok "setup matches this checkout" ;; never*) warn "setup has not completed in this checkout" ;; *) warn "setup is out of date: ${stamp#stale: }"; hint "run scripts/setup.sh" ;; esac
elif [ "$FAILED" = 0 ]; then
  python3 scripts/setup_stamp.py --write && ok "recorded this setup (pulls compare against it)"
fi

# --------------------------------------------------------------------------
echo
echo "${C_B}== Summary${C_0}"
for line in "${SUMMARY[@]}"; do echo "  $line"; done
echo
if [ "$FAILED" = 1 ]; then
  echo "${C_FAIL}Setup incomplete. Fix the ✗ items above and rerun scripts/setup.sh.${C_0}"
  exit 1
fi
cat <<EOF
${C_B}Next:${C_0}
  1. Fill any empty .env keys listed above in your editor (never in chat),
     then reload the 'scout' MCP server (/mcp in Claude Code).
  2. Start Claude Code in this folder and try:
     "On my Android device, open the app and confirm the home screen appears."
     or: "On the web, open https://example.com and check the heading."
  Scout starts Appium and the dashboard when a run needs them.
  Rerun scripts/setup.sh after every pull; finished steps are skipped.
EOF
