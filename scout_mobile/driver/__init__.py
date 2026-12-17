"""Driver mode: the MCP host agent drives the device one action at a time; Scout runs no model.

The outer agent observes with `snapshot`, acts on a snapshot-qualified ref such as `@s1a2b3c4d:e3`, and reads the
returned snapshot. Scout keeps the hands and the safety: every action holds the device lease, re-observes before it
touches the device, resolves its ref strictly (fail closed, never guessed) and passes the same locked guards as the
run pipeline (app boundary, consent, consequential controls, credentials, iOS alerts, swipe instructions, repeats).

Ref resolution never uses bounds as identity:
  1. `@<snapshot>:eN` must parse and name a snapshot of this session (INVALID_ARGS / SNAPSHOT_NOT_FOUND / STALE_REF).
  2. When the fresh screen is identical to the snapshot (same fingerprint), the ref is the element at the same index.
  3. Otherwise a ref resolves only if it was unique at capture (AMBIGUOUS_TARGET) and exactly one fresh element has
     the same role, class, resource ID and label (STALE_REF when none, AMBIGUOUS_TARGET when several). Values,
     checked state and bounds are never identity.

Each session writes a normal run folder (`runner-output/<run_id>`): per-action screenshots, `trace.json`, and on
`end` a `result.json` with status Inconclusive (reason code `exploration_only`), plus a typed-path draft to review.
"""
from __future__ import annotations

import atexit
import time
from concurrent.futures import TimeoutError as FutureTimeout
from threading import Lock
from typing import Any, Callable
from ..devices.device import DeviceError
from .common import *  # noqa: F401,F403  (the old driver module's names)
from .common import _SYNC_POOL, _block_state_path, _brief_check, _brief_dashboard, _read_block_state, _write_block_state  # noqa: F401
from .session import DriverSession
from .actions import ActionsMixin
from .checks import ChecksMixin
from .batch import BatchMixin


_SESSIONS: dict[str, DriverSession] = {}


# Set by the MCP server: saves an ended session to the dashboard and returns where (or why not).
on_session_end: Callable[[str], dict[str, Any]] | None = None


_REGISTRY = Lock()


def _expire() -> None:
    now = time.monotonic()
    with _REGISTRY:
        idle = [s for s in _SESSIONS.values() if now - s.last_used > IDLE_SECONDS]
    for session in idle:
        with session.lock:session.close(f'Ended after {IDLE_SECONDS // 60} idle minutes.')
        with _REGISTRY:_SESSIONS.pop(session.id, None)
        if on_session_end:_SYNC_POOL.submit(on_session_end, session.run_id)  # not on the caller's reply


def start(platform: str, package: str, serial: str, adb: str = 'adb', title: str = '', allow_consent: bool = True, launch: bool = True,
          allowed_packages: list[str] | None = None, project: str = 'General', ticket_key: str = '', account: str = '',
          test_email: str = '', test_password: str = '', reply_detail: str = 'full', covers: list[dict[str, Any]] | None = None,
          allow_purchase: bool = True, allow_delete_account: bool = True, allow_transfer: bool = True,
          allow_store_checkout: bool = True, guards: str = '', workspace_id: str = '') -> dict[str, Any]:
    _expire()
    try:
        session = DriverSession(platform, package, serial, adb, title, allow_consent, allowed_packages=allowed_packages,
                                project=project, ticket_key=ticket_key, account=account, test_email=test_email, test_password=test_password,
                                reply_detail=reply_detail, covers=covers, allow_purchase=allow_purchase,
                                allow_delete_account=allow_delete_account, allow_transfer=allow_transfer,
                                allow_store_checkout=allow_store_checkout, guards=guards)
        session.workspace_id = workspace_id  # its blocks, actors and resume state are this workspace's (scope.py)
        snapshot = session.start(launch)
    except DriverError as exc:
        return exc.envelope('session_start')
    except (DeviceError, ValueError, OSError) as exc:
        hint = ('Check that agent-browser is installed (docs/web-agent-browser.md).' if platform == 'Web'
                else 'Check the device and Appium setup (docs/appium-trial.md, docs/ios-appium.md).')
        return DriverError('DEVICE_ERROR', str(exc)[:500], hint, retry='never').envelope('session_start')
    session.tree_reads += 1
    with _REGISTRY:_SESSIONS[session.id] = session
    return ok('session_start', {'session_id': session.id, 'run_id': session.run_id, 'platform': platform, 'package': session.package, 'device': session.serial,
                                **({'start_url': session.start_url} if session.start_url else {}), 'allow_consent': allow_consent, 'allow_purchase': allow_purchase, 'allow_delete_account': allow_delete_account, 'allow_transfer': allow_transfer, 'allow_store_checkout': allow_store_checkout, 'allowed_packages': session.allowed_packages, 'account': session.account or ('from prompt' if session.account_source == 'prompt' else 'default'), 'reply_detail': session.reply_detail, 'guards': session.agent.guards, 'device_clock': session.clock,
                                **({'covered_cases': [{'case_id': case['id'], 'title': case['title'], 'revision': case['revision'],
                                                       'checkpoints': case['checkpoints']} for case in session.covers.values()]} if session.covers else {}),
                                **({'workspace_id': workspace_id} if workspace_id else {}), 'snapshot': snapshot})


def call(session_id: str, command: str, method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    _expire()
    with _REGISTRY:session = _SESSIONS.get(session_id)
    if session is None:
        return DriverError('SESSION_NOT_FOUND', 'No active driver session has that ID.', 'Start a session with mobile_session_start.', retry='never').envelope(command)
    from ..core.scope import using
    with session.lock, using(getattr(session, 'workspace_id', '')):
        session.last_used = time.monotonic()
        try:
            reply = ok(command, getattr(session, method)(*args, **kwargs))
        except DriverError as exc:
            reply = exc.envelope(command)
        except (DeviceError, OSError, ValueError) as exc:
            reply = DriverError('DEVICE_ERROR', session.agent.redact(str(exc))[:500], 'Take a new snapshot before acting again.', delivery='unknown', retry='unsafe').envelope(command)
        session.tree_reads += carries_tree(reply)
    return reply


def screenshot(session_id: str, view: bool = False, reason: str = '') -> tuple[str, bytes]:
    with _REGISTRY:session = _SESSIONS.get(session_id)
    if session is None:raise DriverError('SESSION_NOT_FOUND', 'No active driver session has that ID.', retry='never')
    with session.lock:
        session.last_used = time.monotonic()
        return session.screenshot(view, reason)


def note_image_viewed(run_id: str, filename: str = '') -> None:
    """Count an image of an open session that the host opened another way (get_run_screenshot)."""
    with _REGISTRY:session = next((s for s in _SESSIONS.values() if s.run_id == run_id), None)
    if session is not None:
        with session.lock:
            session.images_viewed += 1
            if filename:session.viewed_screenshots.add(filename)


def end(session_id: str) -> dict[str, Any]:
    with _REGISTRY:session = _SESSIONS.pop(session_id, None)
    if session is None:
        return DriverError('SESSION_NOT_FOUND', 'No active driver session has that ID.', retry='never').envelope('session_end')
    with session.lock:
        data = session.close('Ended by the host.')
    if not on_session_end:
        return ok('session_end', data)
    # Uploading every screenshot can take a while (or the dashboard may be starting); the session has already ended
    # and released the device, so do not hold the reply on it for long.
    saving = _SYNC_POOL.submit(on_session_end, session.run_id)
    try:
        dashboard = saving.result(timeout=SYNC_WAIT_SECONDS)
    except FutureTimeout:
        dashboard = {'saving': f'Still saving to the dashboard in the background after {SYNC_WAIT_SECONDS}s. '
                               f'The local result is complete; call sync_run_result with run_id {session.run_id} '
                               'later if the run does not appear.'}
    return ok('session_end', {**data, 'dashboard': _brief_dashboard(dashboard)})


def sessions() -> list[dict[str, Any]]:
    _expire()
    with _REGISTRY:
        return [{'session_id': s.id, 'run_id': s.run_id, 'platform': s.platform, 'package': s.package, 'device': s.serial, 'actions': s.actions,
                 'idle_seconds': round(time.monotonic() - s.last_used)} for s in _SESSIONS.values()]


@atexit.register
def _close_all() -> None:
    with _REGISTRY:
        pending = list(_SESSIONS.values());_SESSIONS.clear()
    for session in pending:
        try:session.close('The MCP server stopped.')
        except Exception:pass
