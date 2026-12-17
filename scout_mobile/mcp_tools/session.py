"""MCP tools: driver mode, where the host drives the device one action at a time."""
from __future__ import annotations

from typing import Any, Literal
from mcp.server.fastmcp.utilities.types import Image
from ..core.config import load_local_env, getenv
from .app import _covered_cases, _library_dashboard, _select_device, mcp


@mcp.tool()
def mobile_session_start(package: str, platform: Literal['Android', 'iOS', 'Web'] = 'Android', serial: str | None = None,
                         title: str = '', launch: bool = True, allow_consent: bool = True, allowed_packages: list[str] | None = None,
                         allow_purchase: bool = True, allow_delete_account: bool = True, allow_transfer: bool = True, allow_store_checkout: bool = True,
                         project: str = 'General', ticket_key: str = '', account: str = '', test_email: str = '', test_password: str = '',
                         reply_detail: Literal['full', 'changes'] = 'changes', adb: str | None = None,
                         case_ids: list[str] | None = None, guards: Literal['on', 'off'] | None = None, workspace_id: str = '') -> dict[str, Any]:
    """Start a driver-mode session, the default way to explore and verify on a device: you choose every action, Scout
runs no model and judges each mobile_check. Holds the device lease until mobile_session_end (or 15 idle minutes).

Loop: read the snapshot, act on one of its refs (`@s1a2b3c4d5:e3`, valid for that snapshot), read the snapshot the
action returns. STALE_REF or AMBIGUOUS_TARGET means take a fresh snapshot. Replies are `ok` then `data`, or `error`
with `code`, `suggestion` and `disposition.retry` (retry only when `safe`).
- reply_detail: 'changes' (default) lists only what changed since the last snapshot, or the full screen when that is
  smaller; unchanged controls keep their refs. 'full' sends the whole screen each time. mobile_snapshot is complete.
- case_ids: up to 6 saved cases this session covers; check their checkpoints with mobile_check(case_id=..., id=...).
- allow_consent, allow_purchase, allow_delete_account, allow_transfer, allow_store_checkout: true by default (test
  builds); false refuses that action. guards='on' turns on the real-card, credential-typing and app-boundary guards
  (off by default, SCOUT_GUARDS in .env). allowed_packages: up to 5 other apps the user approved.
- account picks a named .env test account; test_email/test_password pass one the user gave for this session only.
  Type them with mobile_type credential=email|password, never as text.
- project / ticket_key file the run on the dashboard; workspace_id picks the workspace (else the cases').
- platform='Web': `package` is the start URL, no serial (docs/web-agent-browser.md).
The reply carries `code_warning` when the Scout code changed after this server started: reload it before testing a fix.
Details: docs/mcp.md, "Driver mode"."""
    load_local_env()
    adb_path = adb or getenv("ADB_PATH") or "adb"
    try:
        device_serial = (serial or '') if platform == 'Web' else _select_device(adb_path, serial, platform)
    except ValueError as exc:
        return {'version': 1, 'ok': False, 'command': 'session_start', 'error': {'code': 'DEVICE_NOT_FOUND', 'message': str(exc), 'suggestion': 'List devices and pass serial explicitly.', 'disposition': {'delivery': 'not_delivered', 'retry': 'never'}}}
    from .. import driver
    try:
        app_id = (package or '').strip()
        if platform == 'Web':
            from ..devices.web_device import host_of, start_url
            app_id = host_of(start_url(app_id))
        covers = _covered_cases(case_ids, platform, app_id) if case_ids else None
        workspace_id = _session_workspace(workspace_id, covers, project)
    except ValueError as exc:
        return driver.DriverError('INVALID_ARGS', str(exc)[:500], 'Read the cases with get_test_case, or start without case_ids.', retry='never').envelope('session_start')
    reply = driver.start(platform, (package or '').strip(), device_serial, adb_path, title, allow_consent, launch, allowed_packages, project, ticket_key, account,
                         test_email, test_password, reply_detail, covers, allow_purchase, allow_delete_account, allow_transfer,
                         allow_store_checkout, guards or '', workspace_id)
    from ..core import code_version
    if reply.get('ok') and code_version.stale():
        # A fix pulled or merged after this server started does not apply to this session; say so before any check.
        reply['data']['code_warning'] = ('This Scout MCP server was started before the Scout code changed (a pull or merge), so this '
                                         'session runs the old code. End it, reload the Scout MCP server, and start again.')
    return reply


def _session_workspace(given: str, covers: list[dict[str, Any]] | None, project: str) -> str:
    """The workspace whose blocks and accounts a driver session uses: the one named, else its cases', else the one
    holding its project on the dashboard; '' when none can be told (scope.py then decides or refuses)."""
    found = {case['workspace_id'] for case in covers or [] if case.get('workspace_id')}
    if given:
        if found and found != {given}:raise ValueError('The cases belong to another workspace than workspace_id.')
        return given
    if len(found) > 1:raise ValueError('The cases belong to different workspaces: start one session per workspace.')
    if found:return found.pop()
    if project and project not in {'General', 'Setup blocks'}:
        try:
            from ..jobs.dashboard_client import _workspace_for
            return _workspace_for(_library_dashboard(), project) or ''
        except Exception:
            return ''
    return ''


@mcp.tool()
def mobile_snapshot(session_id: str, include_bounds: bool = False) -> dict[str, Any]:
    """Observe the current screen: interactive controls with refs, page text and the foreground app."""
    from .. import driver
    return driver.call(session_id, 'snapshot', 'snapshot', include_bounds)


@mcp.tool()
def mobile_find(session_id: str, query: str) -> dict[str, Any]:
    """Take a snapshot and return the controls whose label or resource ID contains `query` (case-insensitive)."""
    from .. import driver
    return driver.call(session_id, 'find', 'find', query)


@mcp.tool()
def mobile_tap(session_id: str, ref: str) -> dict[str, Any]:
    """Tap the control `ref` names. Returns the settled screen as a new snapshot."""
    from .. import driver
    return driver.call(session_id, 'tap', 'tap', ref)


@mcp.tool()
def mobile_long_press(session_id: str, ref: str | None = None, text: str | None = None, hold_ms: int = 800) -> dict[str, Any]:
    """Press and hold a control (`ref`) or a unique piece of visible text (`text`, an exact match), for actions that
    open on a long press such as a comment's Edit/Delete sheet. hold_ms is 300–2000. The tap guards apply; text that
    appears more than once is refused (AMBIGUOUS_TARGET) instead of guessed. Returns the settled screen."""
    from .. import driver
    return driver.call(session_id, 'long_press', 'long_press', ref, text, hold_ms)


@mcp.tool()
def mobile_type(session_id: str, ref: str, text: str | None = None, credential: Literal['email', 'password'] | None = None,
                keep_keyboard: bool = False) -> dict[str, Any]:
    """Replace a text field's content. Pass ordinary `text` the user asked for, or `credential` to type the local
    SCOUT_TEST_EMAIL / SCOUT_TEST_PASSWORD from .env (never pass credential values as text). The keyboard is closed
    afterwards; pass keep_keyboard=true when the app shows its send control only while the keyboard is open."""
    from .. import driver
    return driver.call(session_id, 'type', 'type', ref, text, credential, keep_keyboard)


@mcp.tool()
def mobile_clear(session_id: str, ref: str) -> dict[str, Any]:
    """Empty a text field."""
    from .. import driver
    return driver.call(session_id, 'clear', 'clear', ref)


@mcp.tool()
def mobile_swipe(session_id: str, direction: Literal['up', 'down', 'left', 'right'], ref: str | None = None,
                 text: str | None = None) -> dict[str, Any]:
    """Swipe across the screen, inside the control `ref` names (a pager or carousel), or inside the scrollable area that
    contains the visible `text` (exact match), such as a chat whose messages are not controls. `up` scrolls content up."""
    from .. import driver
    return driver.call(session_id, 'swipe', 'swipe', direction, ref, text)


@mcp.tool()
def mobile_back(session_id: str) -> dict[str, Any]:
    """Android: system Back. iOS: taps the screen's single Back button, or refuses. Web: the browser's Back."""
    from .. import driver
    return driver.call(session_id, 'back', 'back')


@mcp.tool()
def web_act(session_id: str,
            action: Literal['navigate', 'reload', 'forward', 'pushstate', 'press_key', 'hover', 'focus', 'select', 'upload', 'drag',
                            'scroll_into_view', 'dblclick', 'dialog_accept', 'dialog_dismiss', 'tab_new', 'tab_switch', 'tab_close',
                            'frame', 'frame_main', 'wait_url', 'wait_load'],
            ref: str | None = None, target_ref: str | None = None, value: str | None = None, values: list[str] | None = None,
            files: list[str] | None = None, url: str | None = None, timeout_ms: int = 10000) -> dict[str, Any]:
    """Web sessions only: a browser action beyond tap/type/swipe/back. Same guards, step record and snapshot reply as mobile_tap.
    navigate / pushstate / tab_new take `url` (the session's host or one in allowed_packages). press_key takes `value`
    (Enter, Tab, Escape, ArrowDown, Control+a ...). hover, focus, scroll_into_view, dblclick, select (value or values:
    option labels or values), upload (files: local paths), drag (ref onto target_ref) and frame (the ref of an iframe;
    later snapshots and actions run inside it until frame_main) act on a ref. dialog_accept (value: prompt text) and
    dialog_dismiss answer an alert/confirm/prompt; accepting is guarded like tapping OK. tab_switch / tab_close take a
    tab id (value, from web_inspect tabs). wait_url waits for a URL pattern (value, e.g. **/checkout) and wait_load for
    load, domcontentloaded or networkidle (value)."""
    from .. import driver
    return driver.call(session_id, 'web_act', 'web_act', action, ref, target_ref, value, values, files, url, timeout_ms)


@mcp.tool()
def web_eval(session_id: str, script: str) -> dict[str, Any]:
    """Web sessions only: run JavaScript in the page and return its result (redacted, bounded). Recorded as a step,
    since a script can change the page. Prefer typed actions; use this for state a snapshot cannot show."""
    from .. import driver
    return driver.call(session_id, 'web_eval', 'web_eval', script)


@mcp.tool()
def web_inspect(session_id: str,
                what: Literal['console', 'errors', 'network_requests', 'network_request', 'cookies', 'storage_local', 'storage_session',
                              'tabs', 'dialog', 'title', 'url', 'vitals', 'a11y', 'diff_snapshot', 'html', 'text', 'value', 'attr',
                              'styles', 'box', 'count', 'visible', 'enabled', 'checked'],
                ref: str | None = None, value: str | None = None) -> dict[str, Any]:
    """Web sessions only: read without changing the page. console / errors: page logs and uncaught exceptions.
    network_requests (value: URL filter) and network_request (value: request id): the request log with bodies.
    cookies (values redacted), storage_local, storage_session, tabs, dialog, title, url. vitals: Core Web Vitals.
    a11y: an axe-core WCAG audit (value: tags such as wcag2a,wcag2aa). diff_snapshot: what changed since the last
    snapshot. html, text, value, attr (value: attribute name), styles, box, count, visible, enabled, checked: one ref.
    Password values are never read back. Findings here are evidence for you; record verdicts with mobile_check."""
    from .. import driver
    return driver.call(session_id, 'web_inspect', 'web_inspect', what, ref, value)


@mcp.tool()
def web_browser(session_id: str,
                command: Literal['viewport', 'device', 'geolocation', 'offline', 'headers', 'color_scheme', 'reduced_motion',
                                 'cookie_set', 'cookies_clear', 'storage_set', 'storage_clear', 'route', 'unroute', 'har_start',
                                 'har_stop', 'state_save', 'state_load', 'states', 'record_start', 'record_stop', 'trace_start',
                                 'trace_stop', 'pdf', 'screenshot_diff', 'console_clear', 'errors_clear', 'network_clear'],
                name: str | None = None, value: str | None = None, width: int | None = None, height: int | None = None,
                latitude: float | None = None, longitude: float | None = None, enabled: bool | None = None,
                url: str | None = None, body: Any = None, abort: bool = False) -> dict[str, Any]:
    """Web sessions only: set up the browser and capture artifacts. viewport (width, height), device (value, e.g.
    "iPhone 16 Pro" or "Pixel 9": viewport, user agent and touch; an unknown name lists the supported ones), geolocation (latitude, longitude), offline (enabled), headers
    (body: object; never Authorization or Cookie), color_scheme (value dark|light), reduced_motion. cookie_set (name,
    value, url), cookies_clear, storage_set (name, value; url="session" for sessionStorage), storage_clear. route (url
    pattern; abort=true or body to mock the response), unroute (url, or all). har_start / har_stop (name), trace_start /
    trace_stop (name), record_start (name, needs ffmpeg) / record_stop, pdf (name), screenshot_diff (name of a baseline
    PNG in the run folder or runner-output/web-baselines): files go to the run folder as web-<name>.<ext>. state_save / state_load (name)
    keep a signed-in browser state in runner-output/web-states; states lists them."""
    from .. import driver
    return driver.call(session_id, 'web_browser', 'web_browser', command, name, value, width, height, latitude, longitude,
                       enabled, url, body, abort)


@mcp.tool()
def mobile_wait(session_id: str, text: str | None = None, absent_text: str | None = None, timeout_ms: int = 5000, poll_ms: int = 250) -> dict[str, Any]:
    """Poll until `text` is visible or `absent_text` is gone (case-insensitive), up to timeout_ms. Use this instead of
    sleeping. A TIMEOUT error carries the last snapshot."""
    from .. import driver
    return driver.call(session_id, 'wait', 'wait', text, absent_text, timeout_ms, poll_ms)


@mcp.tool()
def mobile_check(session_id: str, id: str, method: Literal['text_present', 'text_absent', 'text_matches', 'control_state', 'time_label'] | None = None,
                 expected: str = '', state: Literal['enabled', 'disabled', 'checked', 'unchecked', 'absent'] | None = None, required: bool = True,
                 context_text: str = '', timeout_ms: int = 0, poll_ms: int = 250, near_text: str = '', since: str = '',
                 rules: list[dict[str, Any]] | None = None, tolerance_s: int = 2, case_id: str = '') -> dict[str, Any]:
    """Have Scout judge one condition on a fresh screen and record it as a checkpoint: satisfied, violated or
not_observable.
- text_present / text_absent: case-insensitive substring of the screen text (control labels are not screen text).
- text_matches: case-insensitive regular expression in `expected`, for values that vary (two digits, a dash, two digits).
- control_state: the one control labeled exactly `expected` is in `state`; absent (no control has that label, alone
  or with a badge) needs context_text.
- time_label: the relative-time label of an item created at `since` (ISO 8601), from `rules` against the device
  clock; see docs/mcp.md for the rule format and tolerance_s.
context_text must be on screen or the verdict is not_observable; near_text limits a text check to its own row;
timeout_ms polls until the condition holds. Re-checking an id records a new attempt; the latest counts. The session
ends Passed, Failed or Inconclusive from its required checks (at most 12).
case_id (one of the session's case_ids) checks that case's checkpoint `id` as the case defines it: leave method,
expected and state out. A described (classification) checkpoint goes to Jev with that step's screenshot: a confident
pass comes back satisfied with judged_by=jev; otherwise needs_review, with `jev` saying what Jev answered: open the
screenshot with get_run_screenshot and record your verdict with review_check (which can also overrule a Jev pass)."""
    from .. import driver
    return driver.call(session_id, 'check', 'check', id, method or '', expected, state, required, context_text, timeout_ms, poll_ms,
                       near_text, since, rules, tolerance_s, case_id)


@mcp.tool()
def review_check(session_id: str, case_id: str, id: str, verdict: Literal['satisfied', 'violated', 'not_observable'], reason: str) -> dict[str, Any]:
    """Record your verdict on a saved case's described (classification) checkpoint from the screenshot Scout kept when
    you checked it with mobile_check case_id (verdict needs_review). Open that screenshot with get_run_screenshot
    first, or this is refused (NOT_VIEWED). Say what the image shows that settles it. The verdict is labelled
    judged_by=assistant on the case, the dashboard and the result note, never as Scout's or a human's. Judge only
    what the image shows; choose not_observable when it cannot settle the expectation (a transition, a count over time)."""
    from .. import driver
    return driver.call(session_id, 'review_check', 'review_check', case_id, id, verdict, reason)


@mcp.tool()
def mobile_block(session_id: str, name: str, params: dict[str, dict[str, str]] | None = None, shared_params: dict[str, str] | None = None,
                 account_username: str = '', resume: bool = False) -> dict[str, Any]:
    """Replay a saved setup block (list_setup_blocks) in this session, after the blocks its `after` chain needs, with no
model choosing steps; its actions are recorded in this session's run. Use it to reach a case's first step instead of
tapping through the route. params maps a block name to its params; shared_params goes to every block in the chain
that declares it; account_username when a block checks the account. Passed means its ends_on_text is on screen;
Stopped names the action that broke, and you carry on from that screen yourself. resume=true starts after the
furthest block of the chain whose end text is on screen now (when the last replay on this device used the same
params; reply: resumed_after). Also a mobile_batch step {"op": "block", ...}."""
    from .. import driver
    return driver.call(session_id, 'block', 'block', name, params, shared_params, account_username, resume)


@mcp.tool()
def mobile_batch(session_id: str, steps: list[dict[str, Any]], until_text: str | None = None, save_as: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run up to 20 steps in one call; only the final screen is returned, so end at a screen you still have to read.
Each step is {"op": ...} with that tool's arguments: tap / clear (ref, exact label or resource id), long_press
(target or text, hold_ms), type (text or credential, keep_keyboard), swipe (direction, optional target or text),
back, wait (text or absent_text, timeout_ms), check (check_id, method, expected, state, context_text, timeout_ms,
case_id), find (query), snapshot, block (as mobile_block), read (optional label: the result carries that screen's
text, to judge it afterwards).
- expect_text (expect_ms, default 3000) on any step: run it only once that text is on screen, else stop there
  (stopped "expect_text").
- wait_text (timeout_ms, default 5000) on tap, long_press, type, clear, swipe and back: the step ends once that text
  is on screen (TIMEOUT after the input was delivered if not).
- until_text stops the batch as soon as that text is on screen. The batch also stops at the first failure (ok false;
  error.details lists the results so far). A label or id must match exactly one control when its step runs.
save_as {"name", "ends_on_text", optional "description", "starts_from", "ends_on", "params", "replace"} saves the
route (checks and reads left out, typed text as params) as a setup block in the session's workspace; a replayed
block as the first step becomes its `after`. The reply says saved_block or save_error, and suggest_save when the
same route ran in two sessions."""
    from .. import driver
    return driver.call(session_id, 'batch', 'batch', steps, until_text, save_as)


@mcp.tool(structured_output=False)
def mobile_screenshot(session_id: str, view: bool = False, reason: str = '', full_size: bool = False) -> Any:
    """Save the current screen as evidence and return its filename, not its pixels. You rarely need it: every action
    already saves a screenshot and returns the settled UI tree, so choose the next step from that tree and do not call
    this after an action. Pass view=true with a short `reason` only for a question the tree cannot answer (how something
    looks, or a control with no label); the image is then returned at a reading size (full_size=true for small detail),
    and the session records it as viewed. Screens with credential fields or values are withheld."""
    from .. import driver
    try:
        name, data = driver.screenshot(session_id, view, reason)
    except driver.DriverError as exc:
        raise ValueError(f'{exc.code}: {exc.message}') from None
    if not view:return {'screenshot': name, 'image_returned': False}
    from ..contracts.reply_size import review_image
    data, image_format = review_image(data, full_size)
    return Image(data=data, format=image_format)


@mcp.tool()
def mobile_session_end(session_id: str) -> dict[str, Any]:
    """End the session: write result.json and trace.json, release the device and lease, and return a typed-path draft
    built from the actions (Android or iOS; iOS saved paths replay TAP, LONG_PRESS, BACK, SWIPE, OBSERVE, TYPE_TEXT,
    CLEAR_TEXT and REQUIRE). Review the draft, then save it with mark_generated_case_explored or a case."""
    from .. import driver
    return driver.end(session_id)


@mcp.tool()
def mobile_list_sessions() -> dict[str, Any]:
    """List active driver-mode sessions in this MCP server."""
    from .. import driver
    return {'sessions': driver.sessions()}
