# Diagnosing Scout failures (agent guide)

Read this when a Scout tool errors, tools are missing, or a device or run fails for reasons that are not the app's.

- Diagnose Scout failures using its actual tool errors, local logs, and documented
  setup. Distinguish dashboard, bridge, authentication, workspace, Appium/device,
  app/build, and proxy/CA failures. Do not assume a diagnostic tool exists or
  require ARTEMIS diagnostics for Scout. Ask before installing software.
- If Scout tools are missing, inspect the MCP host's server logs and checkout
  path against `docs/mcp.md`. For device failures, follow
  `docs/appium-trial.md` or `docs/ios-appium.md`; inspect available run artifacts
  in `runner-output/` before retrying. Reload the MCP server after configuration
  changes, and after pulling or merging Scout code (`diagnose_environment` and `mobile_session_start` say when the
  server runs older code). Do not invent a Scout doctor, self-healing tool, or emulator launcher.
- If `diagnose_environment` reports `setup` as outdated or missing, or a Web
  session says agent-browser is not installed, tell the user to run
  `scripts/setup.sh` (it is safe to rerun) and reload the MCP server.
- Supplemental ADB/Appium diagnostics or verified actions may be used within the
  user's authorized scope. Label their evidence separately from native Scout
  coverage and retain the existing safeguards.
- Relaunching preserves login and app data. Scope resets and cleanup explicitly,
  verify each variant's starting state, and stop subsequent variants if cleanup
  fails. Use `adb -s <serial> pull ...` when device artifacts must be extracted.
  `reconcile_device_cleanup` restores settings a failed cleanup left changed.
