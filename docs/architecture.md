# Architecture: layers and the node pipeline

Scout's runner is organised as **layers** (what a module may depend on) and a
**node pipeline** (how a run executes). Each step of a run is a named node that
you can inspect, and unlocked nodes can be replaced, removed, or extended with
plugins.

## Layers

`scout_mobile/core/architecture.py` assigns every module to a layer. A module may
import only from its own layer or a lower one. `checks/test_architecture.py`
enforces this, including lazy imports inside functions, and fails when a new
module has no layer.

| Rank | Layer | Responsibility | Folder: modules |
|---|---|---|---|
| 0 | foundation | Configuration and identity | `core/`: `config`, `branding`, `architecture`, `code_version`, `scope` |
| 1 | platform | Device drivers: observe, act, record | `devices/`: `device`, `appium_runtime`, `appium_device`, `ios_device`, `web_device`, `inventory` |
| 2 | contracts | Pure policy and schema | `contracts/`: `execution_contract`, `setup_blocks`, `network_contract`, `temporal`, `validation`, `skill_import`, `evidence`, `safety`, `media_verification`, `log_bounds`, `actors`, `app_alias`, `a11y`, `app_failures`, `reply_size` |
| 3 | intelligence | Model-backed judgment (Jev) | `judge/`: `model`, `checkpoints`, `starting_conditions`, `platform_comparison`, `block_picker`, `image_judge` |
| 4 | runtime_services | Side services a run can start | `sandbox/`: `fixtures`, `routing`, `recording`, `variants`, `worker`, the mitmproxy `addon` and `recording_addon`; `services/`: `run_analysis`, `design_reference`, `design_checkpoints`, `uat_accounts`, `ticket_contracts` |
| 5 | engine | Run orchestration | `engine/` (pipeline + nodes); `runner/`: `agent`, `execution_runtime`, `lifecycle`, `device_lease`, `capabilities`, `account_switch`; `driver/` (host-driven sessions: `session` core with `actions`, `checks` and `batch` mixins, `common` limits and errors, the session registry in `__init__`, and `web_actions` for web sessions) |
| 6 | application | Jobs, sessions, dashboard sync | `jobs/`: `dashboard_client`, `dashboard_runtime`, `dashboard_jobs`, `batch`, `library_sessions`, `project_report`, `qc_report` |
| 7 | interfaces | Entry points | `__main__` (CLI), `mcp_server` (the `scout-mcp` entry point), `mcp_tools/` (the MCP tools, one module per group: devices, cases, blocks, runs, review, qc, accounts, sandbox, design, session; `app` holds the server object and shared helpers), `local_server` |

A layer is assigned to a top-level module or folder; every module in a folder shares its layer.

Known exception: `runner/capabilities.diagnose()` reaches into the application layer to
report dashboard and job health. It is listed in `ALLOWED_UPWARD` and should move
to the application layer.

## The run pipeline

`Agent` is the **run session**. It owns the device, credentials and redaction,
evidence, checkpoint verdicts, and result writing. The run itself is a
`Pipeline` of nodes in three stages:

```
setup     device_lease → account_role → sandbox → app_installed → lifecycle_prepare → launch_app
          → starting_conditions → initial_checkpoints → emulator_guard_initial
          → deterministic_execution → verification_only → compose_goal

step      stop_request → time_limit → foreground → loading_wait → credential_prompt → app_boundary
(loop)    → date_gate → cycle_detector → tutorial_guard
          → decide                                  ← decision agent slot
          → tutorial_gesture → authorize_gesture → record_decision → done → blocked
          → ios_alert_guard → consent_guard → consequential_control_guard → repeat_guard
          → evidence_barrier → ground_target → focus_field → resolve_text → perform_action
          → settle → app_failure_watch → accessibility_audit → step_checkpoints → report_progress → emulator_guard

teardown  evidence_drain → lifecycle_restore → execution_evidence → sandbox_stop → device_close
          → pipeline_report → device_lease_release
```

`loading_wait` holds the step for up to 30 s while the app shows no text and no controls (a loading overlay
hides the whole tree), or shows progress text such as "Creating Mio's face…", "Refining…" or "Usually a few seconds",
so the decision agent neither gives up on a spinner nor taps Back while the app is still working.

`done` refuses a DONE below 0.5 confidence while required checkpoints are still unseen and steps remain, at most twice
a run; the refusal's note names the open checks so the decision agent keeps going instead of ending Inconclusive early.

Run `scout nodes` to print the pipeline that is actually assembled, including
installed plugins and disabled nodes.

### Node contract

```python
from scout_mobile.engine import Node, NEXT_STEP

class MyNode(Node):
    name = 'my_node'           # unique across the pipeline
    stage = 'step'             # setup | step | teardown
    role = 'verification'      # resource | perception | guard | decision | action | verification | reporting
    summary = 'One line shown by `scout nodes`.'
    requires = ('next_screen',)  # context fields read; checked when the pipeline is assembled
    provides = ()                # context fields set

    def run(self, ctx):
        ...                    # return None to continue,
                               # NEXT_STEP to end this loop iteration (step stage only),
                               # ctx.finish(status, reason) to end the run.
```

`ctx` is a `RunContext`. Run-wide services live on `ctx.agent` (`device`,
`history`, `redact`, `screenshot`, `write_result`, and others). Per-step state
lives on the context itself (`screen`, `step`, `decision`, `op`, `selected`,
`target`, `entry`, `phases`, `next_screen`, and others). Plugin state belongs in
`ctx.extras[node_name]`.

A node can also be a generator. Anything it yields goes to the host, and the
host's reply is sent back into the node. `resolve_text` uses this to pause for
MCP host text (`awaiting_input`).

### Evidence capture and settle timing

`settle` starts the step screenshot in a background thread so the capture overlaps
checkpoint evaluation and the next decision. The locked `evidence_barrier` waits for
it before the next step touches the device. The date-gate and credential-prompt
handlers also wait before they tap. A failed capture stops the run as an execution
error. If the run is already finishing, the failure is added to the result notes
instead. Files are written to `NNN.png.part` and renamed, so live viewers never see
a partial image. After a credential has been used, capture is synchronous again.

`settle` waits up to 4 s for a change after taps, typing and back. After swipes it
waits up to 1.5 s, because a swipe that changes nothing has reached the end of its
content. The last poll is returned without an extra observation after the deadline.

### App health: crashes, ANRs and accessibility

`launch_app` notes the device clock before launching (Android). From then on, `app_failure_watch` reads the app's
crashes and ANRs from logcat. It does so after a step only when the app is no longer in front, or when a system crash or
ANR dialog shows (about 0.1 s for one `logcat -d -b events -b crash -T <epoch>` read). The failures go on the step as
`app_failures`. `accessibility_audit` lints the settled screen (`scout_mobile/a11y.py`, pure, no device call besides
reading the density once). It records findings on the step when they differ from the last screen's.

`Agent.write_result` covers every mode: Jev runs, typed paths and driver sessions. It reads all failures since the
launch, so a crash the app recovered from by restarting is not missed. It writes them as `result.json`
`app_failures`, adds one sentence to `notes`, and appends their log lines to `app_logs`. The per-PID log tail misses
a crashed process, because it no longer exists. The run-level `accessibility` summary merges each step's findings with
the final screen's.

Both are evidence only and never change the verdict. iOS crash logs are not read (a capability gap), and Web has no
native tree to lint. Disable either node with `SCOUT_DISABLED_NODES=app_failure_watch,accessibility_audit`.

### Fixed-step pacing on Android

Typed (fixed-step) actions run in `execution_runtime.Protocol`, not in the nodes above. On Android each step's
evidence is still the first read after the action, as before. The step screenshot is then taken in the
background (ADB `screencap -p`, about 0.28 s on a Galaxy S22 against about 1.1 s for Appium's screenshot, and it does
not occupy UiAutomator2) while
Scout reads the screen until two consecutive reads match (0.15 s apart, within the device's 1 s settle budget).
The next action grounds on that settled read instead of reading again, and the screenshot is flushed before its
input is sent. A screen that has not changed after an action is watched for the whole budget. If a reused read
lacks the next target, Scout reads again for up to 1 s before failing closed. iOS keeps synchronous pacing.

`evidence_level` (run option or `SCOUT_EVIDENCE_LEVEL`): `standard` (default) captures every step; `minimal`
captures only steps that decide a checkpoint, failed waits, unmet prerequisites and the final screen.

A suite (`run_test_suite`) hands its Appium session from one Android case to the next instead of creating a new
one (2.4 s per case on a Galaxy S22). The parked session is checked with one command before reuse and quit after
60 s, at the end of the suite, or at exit.

### Locked nodes

Some nodes enforce safety or own resources: the consent, purchase/transfer,
credential, app-boundary, and stale-target guards, plus the lease, sandbox, and
lifecycle nodes. These are `locked`. `remove`, `replace`, and
`SCOUT_DISABLED_NODES` refuse them. A plugin can add checks around a locked node
but cannot bypass it.

`reveal_named_control` (after `app_boundary`) and the final look in `Agent.write_result` share
`engine/look_around.py`: scroll each scrollable area, record and check every new view, and stop where a control the
case's steps name appears. See "Looking around before giving up" in mcp.md.

The one switch for guards is `SCOUT_GUARDS` (run option `guards`; `off` by default, so test runs are not blocked). With `off`, four guards stop
refusing actions while their nodes stay in place: the store sheet's real-card refusal, the ticket spend limit
(`consequential_control_guard`), the credential-typing refusals (`check_text_entry` and the password check in
`check_action`, and driver `mobile_type` text), and the app boundary (`app_boundary`, the saved path's `Boundary`, and
the driver's in-app and System UI checks). Consent, purchase, deletion and transfer keep their own `allow_*` flags. The
no-progress guard and credential redaction are unchanged. `result.json` records `guards`, and its notes say when they were off.

The `decide` node is the replaceable **decision agent** slot. A replacement must
set `decision`, `op`, `selected`, `public`, and `loop_started`. The decision dict
carries `operation`, `target`, `confidence`, `model`, `latency_ms`, and `jev` (the
audit payload). The guards that follow still apply to whatever the replacement
chooses.

## Plugging nodes in and out

A plugin is a callable that edits the pipeline:

```python
# my_package/scout_plugin.py
from scout_mobile.engine import Node

class SlowScreenDetector(Node):
    name = 'slow_screen_detector'
    role = 'verification'
    summary = 'Flag steps whose settle wait exceeded 3 s.'
    requires = ('phases',)
    def run(self, ctx):
        if ctx.phases.get('wait_for_change_ms', 0) > 3000:
            ctx.entry['slow_screen'] = True

def install(pipeline):
    pipeline.insert(SlowScreenDetector(), before='step_checkpoints')
```

Install it in one of two ways:

- **Package entry point** (persistent): in the plugin package's `pyproject.toml`
  ```toml
  [project.entry-points."scout.pipeline"]
  slow-screen = "my_package.scout_plugin:install"
  ```
- **Environment** (local and ad hoc): `SCOUT_PIPELINE_PLUGINS=my_package.scout_plugin:install`

To remove unlocked nodes, set `SCOUT_DISABLED_NODES=cycle_detector,date_gate`.

The editing API is `insert(node, before=|after=)`, `replace(name, node)`,
`remove(name)`, `append(node)`, `get(name)`, `nodes(stage)`, and `describe()`.
Plugin errors, duplicate names, edits to locked nodes, and unmet `requires` fail
when the pipeline is assembled, before a device is touched.

## Inspecting a run, node by node

Every run writes `runner-output/<run>/pipeline.json`, which contains:

- `nodes`: the exact graph used, with each node's source class
- `trace`: one entry per node execution, with `stage`, `step`, `node`, `outcome`
  (`next`, `next_step`, `finish`, or `error:<Type>`), and `duration_ms`

`pipeline.json` is local only. It is not part of the evidence inventory that is
synced to the dashboard.

From MCP:

- `get_runner_pipeline()` returns the layers and the assembled pipeline
- `get_runner_pipeline(run_id=...)` returns that run's graph and node trace
- `get_runner_pipeline(run_id=..., node="decide")` returns one node's executions
