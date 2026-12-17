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
import hashlib
import json
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from threading import Lock, RLock
from typing import Any, Callable

from .agent import Agent, RunConfig
from .checkpoints import CONTROL_STATES, STATES_TEXT, control_state
from .config import ROOT, getenv, named_account
from .device import INPUT_LIMIT, TOUCH_MARGIN, DeviceError, Element, Screen, TargetCovered, clear_press_point, point_element, scroll_areas, text_rects
from .execution_runtime import Boundary, ExecutionBlocked, Protocol, check_text_entry, stop_reason
from . import image_judge
from .model import is_credential_field
from .safety import (CONSENT_GATE, CONSENT_WORD, CREDENTIAL_MANAGER, GUARD_TEXT, PRIVATE_CODE_FIELD, SWIPE_INSTRUCTION,
                     known_credential_prompt, STORE_PACKAGE, money_refusal, store_payment_sheet, store_refusal, test_payment)
from .skill_import import draft_path
from .validation import compile_pattern, text_matches, validate_prompt_account
from .web_actions import WebSessionMixin

SCHEMA_VERSION = 1
REF = re.compile(r'^@(s[0-9a-f]{10}):e([1-9]\d{0,3})$')
PACKAGE = re.compile(r'^[A-Za-z0-9_.-]{3,240}$')
ACCOUNT_NAME = re.compile(r'^[a-z0-9_]{1,30}$')
CLOCK_REUSE_SECONDS = 1.5
SETTLE_SECONDS = {'TAP': 4.0, 'LONG_PRESS': 4.0, 'TYPE_TEXT': 4.0, 'CLEAR_TEXT': 2.0, 'BACK': 4.0, 'SWIPE': 1.5}
LONG_PRESS_MS = 800  # Android's long-press timeout is 400-500 ms; iOS context menus open at about 500 ms.
LONG_PRESS_RANGE = (300, 2000)  # the saved-path contract allows the same range
MAX_SNAPSHOTS = 16
FOCUS_SETTLE_SECONDS = 2.5
MAX_ACTIONS = 200
IDLE_SECONDS = 15 * 60
SYNC_WAIT_SECONDS = 20  # how long mobile_session_end waits for the dashboard save before replying
_SYNC_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix='scout-session-sync')
TEXT_LIMIT = 4000
# Billing and credential surfaces can never be declared as allowed packages. The Play billing sheet is reachable only
# through allow_store_checkout, and only while it shows a test card.
NEVER_ALLOWED = frozenset({'com.android.vending', CREDENTIAL_MANAGER, 'com.google.android.gms'})
SYSTEM_UI = 'com.android.systemui:'
DENY_LABEL = re.compile(r"(?:don[’']t allow|do not allow|deny|cancel|not now|later|許可しない|キャンセル)", re.I)
# Android runtime permission dialogs: a deny-style choice is always allowed there; granting needs allow_consent.
PERMISSION_CONTROLLERS = frozenset({'com.google.android.permissioncontroller', 'com.android.permissioncontroller'})
ALLOW_PERMISSION = re.compile(r"(?:allow|allow all|while using the app|only this time|allow only while using the app)", re.I)
# A swipe-up instruction never blocks closing the sheet or overlay that shows it.
DISMISS_LABEL = re.compile(r"(?:close(?: sheet)?|cancel|not now|skip|dismiss|done|got it|back|no thanks|maybe later|later|x|×)", re.I)
# Paywalls spend tickets, coins or money without saying "buy": upgrade/unlock-style controls, and a bare
# "View now"-style call to action on a screen that shows exclusive or paid content.
PAYWALL_ACTION = re.compile(r"\b(?:unlock|upgrade|go premium|see plans|top[ -]?up|recharge|redeem|(?:get|buy) (?:tickets?|coins?))\b", re.I)
PAYWALL_CTA = re.compile(r"^\s*(?:view now|view more|watch now|unlock now|join now|get access)\s*$", re.I)
PAYWALL_CONTEXT = re.compile(r"\b(?:exclusive|tickets?|premium|members? only|membership|paid|price|coins?)\b", re.I)
REPLY_DETAILS = frozenset({'full', 'changes'})
# In-session checks use the checkpoint methods that need no model, so a session can end with a real verdict.
CHECK_METHODS = frozenset({'text_present', 'text_absent', 'text_matches', 'control_state', 'time_label'})
NEAR_WINDOW = 2  # text items on each side of near_text that belong to the same row
DURATION = re.compile(r'^([0-9]{1,5})([smhd])$')
DURATION_UNITS = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
TEMPLATE_FIELDS = frozenset({'seconds', 'minutes', 'hours', 'days', 'yyyy', 'MM', 'dd'})
CHECK_ID = re.compile(r'^[A-Za-z0-9_-]{1,40}$')
MAX_CHECKS = 12
# Before Scout closes the keyboard for evidence, the keyboard must still be up this long after it was first seen up.
KEYBOARD_SETTLE_SECONDS = 0.4
MAX_COVERED = 6  # saved cases one session can record results for
MAX_BATCH = 20
BATCH_OPS = frozenset({'tap', 'long_press', 'type', 'clear', 'swipe', 'back', 'wait', 'check', 'snapshot', 'find', 'block', 'read'})
READ_LIMIT = 4000  # characters of screen text a batch `read` step returns
MAX_BLOCKS = 60  # setup-block replays per session; each also counts as one of the session's MAX_ACTIONS
BLOCK_TIMEOUT_SECONDS = 900


def _block_state_path(serial: str, package: str) -> Path:
    # What the last setup-block replay on this device left: the chain's blocks with their revisions and params,
    # per workspace (another project's blocks never resume this one's).
    from .scope import current
    return ROOT / 'runner-output' / '.block-state' / (re.sub(r'[^A-Za-z0-9_.-]', '_', f'{current() or "default"}-{serial}-{package}') + '.json')


def _read_block_state(serial: str, package: str) -> list[dict[str, Any]]:
    try:return list(json.loads(_block_state_path(serial, package).read_text()).get('chain') or [])
    except (OSError, ValueError, AttributeError):return []


def _write_block_state(serial: str, package: str, chain: list[dict[str, Any]]) -> None:
    path = _block_state_path(serial, package)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'chain': chain, 'saved_at': time.time()}))
# Batch actions that may carry their own wait_text (and timeout_ms): the step ends when that text is on screen.
WAITING_OPS = frozenset({'tap', 'long_press', 'type', 'clear', 'swipe', 'back'})


def parse_time_rules(rules: Any) -> list[dict[str, Any]]:
    """Relative-time display rules, checked in order: {"under": "60s"|"1m"|"24h"|"7d", "text": ...}, {"same_year": true,
    "text": ...}, and a last rule with only "text". Templates use {seconds} {minutes} {hours} {days} (whole units of age,
    rounded down) and {yyyy} {MM} {dd} (the creation date in the device's time zone)."""
    bad = lambda message: DriverError('INVALID_ARGS', 'time_label rules: ' + message, retry='never')
    if not isinstance(rules, list) or not 1 <= len(rules) <= 10:raise bad('give 1–10 rules.')
    parsed = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or set(rule) - {'under', 'same_year', 'text'}:raise bad(f'rule {index} takes under, same_year and text.')
        text = rule.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 60:raise bad(f'rule {index} needs text of 1–60 characters.')
        fields = set(re.findall(r'\{(\w+)\}', text))
        if fields - TEMPLATE_FIELDS:raise bad(f'rule {index} uses unknown fields {sorted(fields - TEMPLATE_FIELDS)}.')
        under, same_year = rule.get('under'), rule.get('same_year', False)
        if under is not None and same_year:raise bad(f'rule {index} has both under and same_year; use one.')
        if type(same_year) is not bool:raise bad(f'rule {index}: same_year must be true or false.')
        seconds = None
        if under is not None:
            match = DURATION.fullmatch(str(under))
            if not match:raise bad(f'rule {index}: under is a duration such as 60s, 1m, 24h or 7d.')
            seconds = int(match.group(1)) * DURATION_UNITS[match.group(2)]
        parsed.append({'under': seconds, 'same_year': same_year, 'text': text})
    if parsed[-1]['under'] is not None or parsed[-1]['same_year']:raise bad('the last rule must have only text, for every older item.')
    return parsed


def time_label(rules: list[dict[str, Any]], created: datetime, now: datetime) -> str:
    """The label the rules give an item created at `created`, observed at `now` (the device clock)."""
    age = int((now - created).total_seconds())
    local = created.astimezone(now.tzinfo)
    values = {'seconds': age, 'minutes': age // 60, 'hours': age // 3600, 'days': age // 86400,
              'yyyy': f'{local.year:04d}', 'MM': f'{local.month:02d}', 'dd': f'{local.day:02d}'}
    for rule in rules:
        if rule['under'] is not None and not age < rule['under']:continue
        if rule['same_year'] and local.year != now.year:continue
        return re.sub(r'\{(\w+)\}', lambda match: str(values[match.group(1)]), rule['text'])
    return ''


class BlockReplay(Protocol):
    """Replays a setup block's typed actions inside a driver session: same grounding, guards and evidence as a saved
    path, recorded in the session's own trace. A stop is never handed to Jev; the host, already driving, carries on."""
    def __init__(self, agent: Agent, number: int):
        self.number = number
        self.a = agent;self.spec = agent.execution;self.samples = [];self.results = []
        self.events = [];self.consumed = set();self.truncated = False;self.last_wait_screen = None;self.last_wait_package = None
        self.ready = None;self.dispatching = False;self.reads = 0;self.read_ms = 0
        self.replay = {'mode': 'not_started', 'replayed': 0, 'total': len(self.spec['actions'])}
        self.began = time.monotonic()

    def save(self):
        path = self.a.output / f'block-{self.number}-evidence.json'
        path.write_text(json.dumps({'schema_version': 2, 'replay': self.replay, 'events': self.events, 'samples': self.samples}, indent=2) + '\n')

    def check_budget(self):
        if time.monotonic() - self.began > self.spec['timeout_seconds']:
            from .execution_runtime import ObservationIncomplete
            raise ObservationIncomplete('Setup block time budget reached.')

    def stopped(self, exc, position, action):
        reason = stop_reason(exc, self.dispatching)
        self.dispatching = False;self.ready = None
        self.replay.update(mode='stopped', stop_reason=reason, action_id=action['id'], operation=action['operation'],
                           stopped_at=position + 1, detail=self.a.redact(str(exc))[:300], replayed=position)
        self.event('replay_stopped', action_id=action['id'], stop_reason=reason)
        self.a.flush_screenshots(raise_errors=False)
        return None


class DriverError(Exception):
    """A structured refusal or failure. `delivery` says whether input may have reached the device."""

    def __init__(self, code: str, message: str, suggestion: str = '', delivery: str = 'not_delivered',
                 retry: str = 'safe', details: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None):
        super().__init__(message)
        self.code, self.message, self.suggestion = code, message, suggestion
        self.delivery, self.retry, self.details, self.snapshot = delivery, retry, details or {}, snapshot

    def envelope(self, command: str) -> dict[str, Any]:
        error = {'code': self.code, 'message': self.message, 'suggestion': self.suggestion,
                 'disposition': {'delivery': self.delivery, 'retry': self.retry}}
        if self.details:error['details'] = self.details
        reply = {'version': SCHEMA_VERSION, 'ok': False, 'command': command, 'error': error}
        if self.snapshot is not None:reply['snapshot'] = self.snapshot
        return reply


def ok(command: str, data: dict[str, Any]) -> dict[str, Any]:
    return {'version': SCHEMA_VERSION, 'ok': True, 'command': command, 'data': data}


def carries_tree(reply: dict[str, Any]) -> bool:
    """Whether a reply gave the host the UI tree: a snapshot inside it, or the snapshot itself."""
    data = reply.get('data') or {}
    return 'snapshot_id' in data or isinstance(data.get('snapshot'), dict) or isinstance(reply.get('snapshot'), dict)


def identity(element: Element) -> tuple[str, str, str, str]:
    """What a ref means across observations. A text field's label can come from its value, so a field with a
    resource ID is identified without it."""
    label = '' if element.role == 'textbox' and element.resource_id else element.label
    return element.role, element.class_name, element.resource_id, label


@dataclass
class Snapshot:
    id: str
    screen: Screen
    foreground: str
    taken_ms: int
    device_time: str | None = None
    # Index of each element among the elements sharing its identity, and how many share it.
    twins: dict[str, tuple[int, int]] = field(default_factory=dict)
    # App health found when the snapshot was taken: new accessibility findings, new crashes/ANRs of the app (Android).
    accessibility: dict[str, Any] | None = None
    app_failures: list[dict[str, Any]] = field(default_factory=list)

    def element(self, number: int) -> Element | None:
        return self.screen.elements[number - 1] if 1 <= number <= len(self.screen.elements) else None


class DriverSession(WebSessionMixin):
    def __init__(self, platform: str, package: str, serial: str, adb: str = 'adb', title: str = '',
                 allow_consent: bool = True, appium_url: str = '', allowed_packages: list[str] | None = None, allow_purchase: bool = True,
                 allow_delete_account: bool = True, allow_transfer: bool = True, allow_store_checkout: bool = True,
                 project: str = 'General', ticket_key: str = '', account: str = '', test_email: str = '', test_password: str = '',
                 reply_detail: str = 'full', covers: list[dict[str, Any]] | None = None, guards: str = ''):
        guards = (guards or getenv('SCOUT_GUARDS') or 'off').strip().lower()
        if guards not in {'on', 'off'}:raise DriverError('INVALID_ARGS', 'guards must be on or off.', retry='never')
        if platform not in {'Android', 'iOS', 'Web'}:raise DriverError('INVALID_ARGS', 'Platform must be Android, iOS or Web.', retry='never')
        self.start_url = ''
        if platform == 'Web':
            # A Web session's package is the site's host; the start URL is the page it opens. Each session gets its own
            # agent-browser session (its own browser), named by the serial, unless the host names one to reuse.
            from .web_device import host_of, start_url
            try:self.start_url = start_url(package)
            except ValueError as exc:raise DriverError('INVALID_ARGS', str(exc), retry='never') from None
            package = host_of(self.start_url)
            serial = serial or 'web-' + secrets.token_hex(4)
        if not PACKAGE.fullmatch(package or ''):raise DriverError('INVALID_ARGS', 'package must be a valid app package or bundle ID.', retry='never')
        extra = list(dict.fromkeys(item.strip() for item in (allowed_packages or [])))
        if len(extra) > 5 or any(not PACKAGE.fullmatch(item) or item == package for item in extra):
            raise DriverError('INVALID_ARGS', 'allowed_packages takes up to 5 other valid package or bundle IDs.', retry='never')
        if guards == 'on' and any(item in NEVER_ALLOWED for item in extra):
            raise DriverError('INVALID_ARGS', 'Store checkout and credential managers can never be allowed packages.', retry='never')
        self.allowed_packages = extra
        if reply_detail not in REPLY_DETAILS:
            raise DriverError('INVALID_ARGS', 'reply_detail must be full or changes.', retry='never')
        self.reply_detail = reply_detail
        self._step_wait: tuple[str, int] | None = None  # A batch step's own wait_text and timeout, read by _dispatch.
        self.last_snapshot: Snapshot | None = None
        self.checks: dict[str, dict[str, Any]] = {}
        # Saved cases this session records results for: pinned definition plus the verdicts of their own checkpoints.
        self.covers = {case['id']: {**case, 'verdicts': {}} for case in covers or []}
        if len(self.covers) > MAX_COVERED:raise DriverError('INVALID_ARGS', f'A session covers at most {MAX_COVERED} saved cases.', retry='never')
        self._clock: tuple[float, str | None] = (0.0, None)
        # The account comes from the prompt (this session only), a named local account, or the default
        # SCOUT_TEST_EMAIL / SCOUT_TEST_PASSWORD, in that order. It is typed only through credential=email|password.
        try:email, password = validate_prompt_account(test_email, test_password)
        except ValueError as exc:raise DriverError('INVALID_ARGS', str(exc), retry='never') from None
        if email and account:
            raise DriverError('INVALID_ARGS', 'Give either an account from the prompt or a named local account, not both.', retry='never')
        self.account_source = 'prompt' if email else ''
        if account:
            if not ACCOUNT_NAME.fullmatch(account):
                raise DriverError('INVALID_ARGS', 'account is a lowercase name such as qa_owner (letters, digits, underscores).', retry='never')
            email, password = named_account(account)
            if not email or not password:
                raise DriverError('ACCOUNT_NOT_CONFIGURED', f'Account "{account}" is not in the local provider.',
                                  f'Ask the user to add SCOUT_ACCOUNT_{account.upper()}_EMAIL and _PASSWORD to .env.', retry='never')
        self.account = account
        if account:self.account_source = 'local named account'
        project, ticket_key = (project or 'General').strip(), (ticket_key or '').strip().upper()
        if not 1 <= len(project) <= 100 or len(ticket_key) > 40:
            raise DriverError('INVALID_ARGS', 'project must be 1–100 characters and ticket_key at most 40.', retry='never')
        self.id = 'd' + secrets.token_hex(6)
        self.platform, self.package, self.serial = platform, package, serial
        output = ROOT / 'runner-output' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        case = {'id': 'driver-' + self.id, 'revision': 1, 'project': project, 'ticket_key': ticket_key, 'platform': platform, 'package': package,
                'app_id': package, 'title': (title or 'Driver-mode exploration').strip()[:160], 'suite': 'Driver sessions',
                'goal': 'Host-driven exploration; actions were chosen by the MCP host agent, not by Scout.',
                'preconditions': ('Allowed packages for this session: ' + ', '.join(extra)) if extra else ''}
        self.agent = Agent(RunConfig(package=package, serial=serial, test_case=case, output=output, adb=adb,
                                     platform=platform, allow_consent=allow_consent, allow_purchase=allow_purchase, allow_delete_account=allow_delete_account, allow_transfer=allow_transfer, allow_store_checkout=allow_store_checkout, guards=guards, mcp_host_text=True, appium_url=appium_url,
                                     test_email=email, test_password=password, start_url=self.start_url))
        self.device = self.agent.device
        self.snapshots: dict[str, Snapshot] = {}
        self.typed_texts: list[str] = []
        self.actions = 0
        self.last_used = time.monotonic()
        self.lock = RLock()
        self.ended: dict[str, Any] | None = None
        self.tree_reads = 0  # replies that gave the host the UI tree
        self.images_viewed = 0  # images the host asked to see
        self.viewed_screenshots: set[str] = set()  # this session's step screenshots the host opened
        self.reviewable: dict[tuple[str, str], dict[str, Any]] = {}  # (case, checkpoint) -> the CHECK entry kept for review
        self.leased = False
        self.blocks_run = 0
        self.clock: dict[str, Any] = {}

    # ----- lifecycle -------------------------------------------------------------------------------------------

    @property
    def run_id(self) -> str:
        return self.agent.output.name

    def start(self, launch: bool = True) -> dict[str, Any]:
        try:
            self.agent.lease.acquire()
        except ExecutionBlocked as exc:
            raise DriverError('DEVICE_BUSY', str(exc), 'Wait for the other Scout run or session on this device to finish, or end it.') from None
        self.leased = True
        try:
            if not self.device.installed(self.package):
                raise DriverError('APP_NOT_INSTALLED', f'{self.package} is not installed on {self.serial}.', retry='never')
            self.agent.start_failure_watch()
            if launch:
                self.device.launch(self.package)
                screen = self.device.wait_for_content(20)
            else:
                screen = self.device.observe()
            foreground = self.device.foreground()
            self._record({'operation': 'OBSERVE', 'note': 'session start' + (' after launch' if launch else '')}, screen, screen)
            self.clock = self._clock_info()
            return self._snapshot_data(self._take(screen, foreground))
        except BaseException:
            self.close('Session start failed.')
            raise

    def close(self, reason: str) -> dict[str, Any]:
        """Write the result, release the device and lease. Safe to call twice."""
        if self.ended is not None:return self.ended
        result: dict[str, Any] = {}
        try:
            covered = self.covered_results()
            if covered and not self.checks:
                states = {item['status'] for item in covered}
                status = 'Failed' if 'Failed' in states else 'Passed' if states == {'Passed'} else 'Inconclusive'
                note = (f'Driver-mode session: {self.actions} host-chosen action(s). {reason} Results were recorded on {len(covered)} saved case(s): '
                        + '; '.join(f"{item['title']} = {item['status']}" for item in covered) + '.')
            elif self.checks:
                # Checks are the session's assertions: the verdict comes from their latest results, like checkpoints.
                note = (f'Driver-mode session: {self.actions} host-chosen action(s) and {len(self.checks)} check(s) evaluated by Scout '
                        f'on the device screen. {reason} Actions were chosen by the MCP host; the checks are literal text and control-state checks.')
                status = 'Passed'
            else:
                self.agent.stop_code = 'exploration_only'
                note = f'Driver-mode exploration session: {self.actions} host-chosen action(s). {reason} This is exploration evidence, not a test verdict.'
                status = 'Inconclusive'
            try:
                result = self.agent.write_result(status, note, None)
                result['device_info'] = {**result.get('device_info', {}), 'tree_reads': str(self.tree_reads), 'images_viewed': str(self.images_viewed)}
                if covered:result['covered_cases'] = covered
                (self.agent.output / 'result.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            except (DeviceError, OSError, ValueError) as exc:result = {'status': 'Execution error', 'notes': f'Result could not be written: {exc}'}
        finally:
            self.agent.close_evidence()
            try:self.device.close()
            except Exception:pass
            if self.leased:self.agent.lease.release();self.leased = False
        typed = self.typed_path()
        self.ended = {'session_id': self.id, 'run_id': self.run_id, 'status': result.get('status'), 'reason_code': result.get('reason_code'),
                      'actions': self.actions, 'tree_reads': self.tree_reads, 'images_viewed': self.images_viewed,
                      'steps': len(self.agent.history), 'typed_path': typed,
                      'checks': [_brief_check(verdict) for verdict in self.agent.checkpoint_verdicts.values()]}
        if self.covers:
            recorded = {item['case_id']: item for item in covered}
            self.ended['covered_cases'] = [
                {'case_id': key, 'title': case['title'], 'revision': case['revision'],
                 'status': recorded[key]['status'] if key in recorded else 'Not recorded: no check named this case',
                 'unmet': [f"{item['id']}={item['verdict']}" for item in recorded[key]['checkpoint_results'] if item['verdict'] != 'satisfied'] if key in recorded else []}
                for key, case in self.covers.items()]
        return self.ended

    def covered_results(self) -> list[dict[str, Any]]:
        """One result per covered case that had at least one of its own checkpoints checked. A case passes only when
        Scout found every required checkpoint of the pinned revision satisfied."""
        found = []
        for case in self.covers.values():
            if not case['verdicts']:continue
            results = []
            for checkpoint in case['checkpoints']:
                reason = ('Not reviewed: check it with mobile_check case_id and record a verdict from its screenshot with review_check.'
                          if checkpoint['method'] == 'classification' else 'This session did not check it.')
                kept = case['verdicts'].get(checkpoint['id'])
                if kept and kept['verdict'] == 'needs_review':  # checked but never reviewed: proves nothing either way
                    kept = {**kept, 'verdict': 'not_observable', 'reason': 'Kept for review (screenshot ' + str(kept.get('screenshot')) + ') but no verdict was recorded with review_check.'}
                results.append(kept or {**checkpoint, 'verdict': 'not_reached', 'confidence': 0.0, 'reason': reason,
                                        'evidence_steps': [], 'observed': ''})
            required = [item['verdict'] for item in results if item['required']]
            status = 'Failed' if 'violated' in required else 'Passed' if required and set(required) == {'satisfied'} else 'Inconclusive'
            reviewed = [item['id'] for item in results if item.get('judged_by') == 'assistant']
            passed_by_jev = [item['id'] for item in results if item.get('judged_by') == 'jev']
            note = (f'Driver session {self.run_id}: the host chose the actions; Scout checked this case\'s own checkpoints (v{case["revision"]}).'
                    + (f' Judged by the assistant from screenshots, not by Scout: {", ".join(reviewed)}.' if reviewed else '')
                    + (f' Passed by Jev from screenshots (confident passes only; Jev never fails a check): {", ".join(passed_by_jev)}.' if passed_by_jev else '')
                    + (' The case\'s starting conditions were not checked by Scout.' if case.get('has_starting_conditions') else ''))
            found.append({'case_id': case['id'], 'workspace_id': case['workspace_id'], 'revision': case['revision'], 'title': case['title'],
                          'status': status, 'notes': note, 'checkpoint_results': results})
        return found

    def typed_path(self) -> dict[str, Any]:
        draft = draft_path(self.agent.history, self.package, list(self.typed_texts))
        for entry in self.agent.history:
            if entry.get('operation') == 'TYPE_CREDENTIAL':
                draft['unsupported'].append(f"Step {entry['step']}: typed the local {entry.get('credential')} credential. Typed paths cannot type credentials; start the case signed in and add a REQUIRE step with require_account.")
            if str(entry.get('operation') or '').startswith('WEB_'):
                draft['unsupported'].append(f"Step {entry['step']}: {entry['operation'].lower()} is a Web-only action that saved paths cannot replay; add an equivalent step by hand or end the path before it.")
                continue
            if entry.get('foreground') and not self._same_app(entry['foreground']) and entry.get('operation') not in {None, 'OBSERVE'}:
                draft['review'].append(f"Step {entry['step']}: acted in {entry['foreground']}; declare it under external_flows before this path can run.")
            if entry.get('twins', 1) > 1 and not entry.get('nth'):
                draft['review'].append(f"Step {entry['step']}: {entry.get('label')!r} had {entry['twins']} identical controls on screen; its selector is ambiguous until you narrow it.")
        if self.checks:
            # The session's checks become the case's checkpoints; replays evaluate them the same literal way.
            draft['checkpoints'] = [self._replay_definition(spec, None) for spec in self.checks.values() if spec['method'] != 'time_label']
            draft['review'].append('The session checks are included as checkpoints (during_run). Make the ones that must hold at the end final.')
            for spec in self.checks.values():
                if spec['method'] == 'time_label':
                    draft['review'].append(f"Check {spec['id']} is a time_label: it depends on when the item was created, so it is left out; check the label in a replay with text_matches.")
                elif spec.get('state') == 'absent':
                    draft['review'].append(f"Check {spec['id']} is final: end the path on its screen and add a required final check that proves it, such as text_present {spec['context_text']!r}.")
                elif spec.get('near_text'):
                    draft['review'].append(f"Check {spec['id']} was limited to the text next to {spec['near_text']!r}; a case checkpoint checks the whole screen.")
        return draft

    def _clock_info(self) -> dict[str, Any]:
        """The device's time zone and how far its clock is from this computer's (positive: the device is ahead)."""
        info: dict[str, Any] = {'device_time': None, 'timezone': '', 'offset_from_host_s': None}
        try:
            before = time.time();value = self.device.device_time();after = time.time()
            info['device_time'] = value
            info['offset_from_host_s'] = round(datetime.fromisoformat(value).timestamp() - (before + after) / 2)
        except Exception:
            pass
        try:info['timezone'] = self.device.device_timezone()
        except Exception:pass
        return info

    # ----- observation -----------------------------------------------------------------------------------------

    def _device_time(self) -> str | None:
        """The device clock at the latest observation. One read serves the step record and its snapshot; a failed read
        is reported as unavailable and never fails the action."""
        now = time.monotonic()
        if now - self._clock[0] < CLOCK_REUSE_SECONDS:return self._clock[1]
        try:value = self.device.device_time()
        except (DeviceError, AttributeError, OSError, ValueError):value = None
        except Exception:value = None
        self._clock = (time.monotonic(), value)
        return value

    def _take(self, screen: Screen, foreground: str) -> Snapshot:
        snapshot = Snapshot('s' + secrets.token_hex(5), screen, foreground, self.agent.elapsed_ms(), self._device_time())
        snapshot.accessibility = self.agent.note_accessibility(screen)
        if self.agent.app_failure_suspected(screen, foreground):
            snapshot.app_failures = self.agent.app_failures(new_only=True)
            if snapshot.app_failures and self.agent.history:self.agent.history[-1].setdefault('app_failures', snapshot.app_failures)
        groups: dict[tuple, list[str]] = {}
        for element in screen.elements:groups.setdefault(identity(element), []).append(element.index)
        for members in groups.values():
            for position, index in enumerate(members):snapshot.twins[index] = (position, len(members))
        self.snapshots[snapshot.id] = snapshot
        while len(self.snapshots) > MAX_SNAPSHOTS:self.snapshots.pop(next(iter(self.snapshots)))
        self.last_snapshot = snapshot
        return snapshot

    def _changes_data(self, previous: Snapshot | None, snapshot: Snapshot) -> dict[str, Any]:
        """Only what changed since the snapshot the host last saw. Unchanged controls keep their earlier refs, which
        resolve by identity; a control whose state changed comes back with a new ref."""
        full = self._snapshot_data(snapshot)
        if previous is None:return full
        state = lambda e: (e.value, e.checked, e.focused, e.enabled)
        before = {}
        for element in previous.screen.elements:before.setdefault(identity(element), []).append(state(element))
        added, changed, seen = [], [], set()
        for element, node in zip(snapshot.screen.elements, full['elements']):
            key = identity(element)
            seen.add(key)
            if key not in before:added.append(node)
            elif state(element) not in before[key]:changed.append(node)
        removed = [{k: v for k, v in (('role', key[0]), ('label', self.agent.redact(key[3])), ('id', key[2])) if v}
                   for key in before if key not in seen]
        # Compare the two screens' whole text: the reply's text is cut to a budget, so it would report the cut-off part as removed.
        old_text = set(self.agent.redact(previous.screen.text).split(' · '))
        new_text = self.agent.redact(snapshot.screen.text).split(' · ')
        changes = {'added': added, 'changed': changed, 'removed': removed,
                   'unchanged': len(full['elements']) - len(added) - len(changed),
                   'text_added': [item for item in new_text if item and item not in old_text][:40],
                   'text_removed': [item for item in old_text if item and item not in set(new_text)][:40]}
        data = {key: value for key, value in full.items() if key not in {'elements', 'text', 'text_truncated'}}
        return {**data, 'detail': 'changes', 'since_snapshot': previous.id, 'changes': changes}

    def _snapshot_data(self, snapshot: Snapshot, include_bounds: bool = False) -> dict[str, Any]:
        public = self.agent.public_screen(snapshot.screen)
        elements = []
        for element, shown in zip(snapshot.screen.elements, public['elements']):
            node: dict[str, Any] = {'ref': f'@{snapshot.id}:e{element.index}', 'role': element.role}
            if shown['label']:node['label'] = shown['label']
            if element.resource_id:node['id'] = element.resource_id
            if shown['value']:node['value'] = shown['value']
            states = [name for name, on in (('focused', element.focused), ('checked', element.checkable and element.checked),
                                            ('unchecked', element.checkable and not element.checked), ('disabled', not element.enabled),
                                            ('password', element.password)) if on]
            if states:node['states'] = states
            node['actions'] = list(element.operations)
            if snapshot.twins[element.index][1] > 1:node['twins'] = snapshot.twins[element.index][1]
            if include_bounds:node.update(bounds=list(element.bounds), class_name=element.class_name)
            elements.append(node)
        text = public['text']
        data = {'snapshot_id': snapshot.id, 'device_time': snapshot.device_time, 'foreground': snapshot.foreground, 'in_app': self._in_app(snapshot.foreground, snapshot.screen),
                'screen': {'width': snapshot.screen.width, 'height': snapshot.screen.height}, 'fingerprint': snapshot.screen.fingerprint,
                'ref_count': len(elements), 'complete': len(elements) < 100, 'elements': elements,
                'text': text[:TEXT_LIMIT], 'text_truncated': len(text) > TEXT_LIMIT}
        if GUARD_TEXT in snapshot.screen.text:data['warning'] = 'The app rejected this device as an emulator.'
        if snapshot.accessibility:data['accessibility'] = snapshot.accessibility
        if snapshot.app_failures:
            data['app_failures'] = [{key: item[key] for key in ('kind', 'process', 'summary')} | {'detail': item['detail'][:6]}
                                    for item in snapshot.app_failures]
            data['warning'] = (data.get('warning', '') + ' The app crashed or stopped responding: see app_failures.').strip()
        return data

    def _same_app(self, foreground: str) -> bool:
        if self.platform == 'Web':
            from .web_device import same_site
            return same_site(foreground, self.package)
        return foreground == self.package

    def _in_app(self, foreground: str, screen: Screen) -> bool:
        # Android reports the app as foreground while the lock screen or notification shade covers it; their controls
        # carry System UI resource IDs. Never treat that as the app: its PIN field would accept a credential.
        if self.platform == 'Android' and any(e.resource_id.startswith(SYSTEM_UI) for e in screen.elements):return False
        if self.platform == 'Web':
            from .web_device import same_site
            return any(same_site(foreground, site) for site in (self.package, *self.allowed_packages))
        if foreground and foreground in self.allowed_packages:return True
        # A store payment sheet that pays with a test instrument is part of the purchase under test (allow_store_checkout).
        if self.agent.config.allow_store_checkout and test_payment(screen.text) and (foreground == STORE_PACKAGE or self.platform == 'iOS'):return True
        if self.platform == 'iOS':return bool(self.device.permits_foreground(foreground, screen))
        return foreground == self.package

    def _fresh(self) -> tuple[Screen, str]:
        """Observe now, clearing a recognized Android save-password sheet the way the run pipeline does."""
        self.agent.flush_screenshots()
        screen, foreground = self.device.observe(), self.device.foreground()
        if self.platform == 'Android' and foreground == CREDENTIAL_MANAGER:
            cancel = next((e for e in screen.elements if e.label.casefold() == 'cancel' and 'TAP' in e.operations), None)
            if not known_credential_prompt(screen.text) or cancel is None:
                raise DriverError('CREDENTIAL_PROMPT', 'An unrecognized Android credential prompt is in front of the app.',
                                  'Ask the user to dismiss it on the device, then take a new snapshot.', retry='after_user_action')
            self.device.tap(cancel)
            following = self.device.wait_for_change(screen, 4)
            foreground = self.device.foreground()  # Before _record starts the deferred screenshot (see _dispatch).
            self._record({'operation': 'DISMISS_SAVED_PASSWORD'}, screen, following)
            screen = following
        return screen, foreground

    def _require_in_app(self, screen: Screen, foreground: str) -> None:
        if not self.agent.guards_on:return  # SCOUT_GUARDS=off: act in any app, System UI included
        if not self._in_app(foreground, screen):
            covered = self.platform == 'Android' and any(e.resource_id.startswith(SYSTEM_UI) for e in screen.elements)
            where = 'Android System UI (lock screen or notification shade) covers the app' if covered else f'The foreground app is {foreground or "unknown"}, not {self.package}'
            raise DriverError('APP_BOUNDARY', f'{where}; driver mode acts only inside the target app.',
                              'Use mobile_back to return, or end the session and start one whose allowed_packages declares this app if the user approves acting in it.',
                              snapshot=self._snapshot_data(self._take(screen, foreground)))

    # ----- refs ------------------------------------------------------------------------------------------------

    @staticmethod
    def parse_ref(ref: str | None) -> re.Match:
        match = REF.fullmatch(ref or '')
        if not match:
            raise DriverError('INVALID_ARGS', 'Refs look like @s1a2b3c4d5:e3 and come from a snapshot of this session.', 'Take a snapshot and use one of its refs.')
        return match

    def resolve(self, ref: str, screen: Screen, foreground: str) -> tuple[Element, Snapshot]:
        match = self.parse_ref(ref)
        snapshot = self.snapshots.get(match.group(1))
        if snapshot is None:
            raise DriverError('SNAPSHOT_NOT_FOUND', 'That snapshot is not part of this session (or is too old).', 'Take a new snapshot.')
        captured = snapshot.element(int(match.group(2)))
        if captured is None:
            raise DriverError('STALE_REF', 'That ref is not in its snapshot.', 'Take a new snapshot.')
        refreshed = lambda: self._snapshot_data(self._take(screen, foreground))
        if foreground != snapshot.foreground:
            raise DriverError('STALE_REF', 'The foreground app changed since that snapshot.', 'Use the refs in the attached snapshot.', snapshot=refreshed())
        if screen.fingerprint == snapshot.screen.fingerprint:
            same = screen.elements[int(captured.index) - 1] if int(captured.index) <= len(screen.elements) else None
            if same is not None and identity(same) == identity(captured):return same, snapshot
        position, count = snapshot.twins[captured.index]
        if count > 1:
            raise DriverError('AMBIGUOUS_TARGET', f'{count} identical controls matched this ref when it was captured, and the screen has changed since.',
                              'Use the refs in the attached snapshot right away.', details={'reason': 'identity_not_unique'}, snapshot=refreshed())
        live = [element for element in screen.elements if identity(element) == identity(captured)]
        if not live:
            raise DriverError('STALE_REF', 'The control is no longer on screen.', 'Use the refs in the attached snapshot.',
                              details={'reason': 'saved_ref_absent'}, snapshot=refreshed())
        if len(live) > 1:
            raise DriverError('AMBIGUOUS_TARGET', f'{len(live)} controls now match this ref.', 'Use the refs in the attached snapshot.',
                              details={'reason': 'saved_ref_ambiguous'}, snapshot=refreshed())
        return live[0], snapshot

    # ----- guards ----------------------------------------------------------------------------------------------

    def guard(self, operation: str, element: Element, screen: Screen) -> None:
        """The run pipeline's locked guards, applied to one host-chosen action."""
        agent = self.agent
        label = element.label
        if element.class_name == 'web-dialog' and element.resource_id == 'dialog-accept':
            # A browser dialog's OK carries its message's meaning ("Delete this account?"): guard the two together.
            label = f'{label} {screen.text}'[:300]
        if agent.guards_on and element.resource_id.startswith(SYSTEM_UI):
            raise DriverError('APP_BOUNDARY', 'That control belongs to Android System UI (lock screen or notification shade), not the app.',
                              'Ask the user to unlock the device or close the shade, then take a new snapshot.', retry='after_user_action')
        if operation == 'TAP' and SWIPE_INSTRUCTION.search(screen.text) and not DISMISS_LABEL.fullmatch(label.strip()):
            raise DriverError('SWIPE_INSTRUCTION', 'A swipe-up instruction is visible; the controls behind it may be covered.', 'Swipe up first (mobile_swipe direction=up).')
        if self.platform == 'iOS' and not agent.config.allow_consent and self.device.has_alert(screen) and not DENY_LABEL.fullmatch(label.strip()):
            raise DriverError('IOS_ALERT', 'An iOS system alert needs an explicit permission choice.', 'Ask the user; start the session with allow_consent only when they authorize accepting it.', retry='never')
        # Stricter than the pipeline's exact-label rule: the host picks every tap, so on a screen showing terms or
        # consent text, any agree/accept/continue-style control (including an "I have read and agree" checkbox) counts.
        consent = agent.consent_confirmation_required(label, screen.text) or bool(CONSENT_GATE.search(screen.text) and CONSENT_WORD.search(label))
        if consent and not agent.config.allow_consent:
            raise DriverError('CONSENT_REQUIRED', 'This is a legal or consent action; explicit user confirmation is required.',
                              'Ask the user; start a session with allow_consent=true only when they authorize accepting it.', retry='never')
        ios_alert = self.platform == 'iOS' and self.device.has_alert(screen)
        store_reason = store_refusal(label, screen.text, agent.config.allow_store_checkout, agent.guards_on) if store_payment_sheet(screen.text, ios_alert) else ''
        if store_reason:
            raise DriverError('STORE_CHECKOUT', f'{store_reason}: {agent.redact(label)}',
                              'Tap Cancel or Close, and ask the user to sign in to the device with a sandbox or license-tester account.'
                              if agent.config.allow_store_checkout else 'Tap Cancel or Close, or start a session with allow_store_checkout=true.', retry='never')
        reason = money_refusal(label, agent.config.allow_purchase, agent.config.allow_delete_account, agent.config.allow_transfer)
        if reason:
            raise DriverError('CONSEQUENTIAL_CONTROL', f'{reason}: {agent.redact(label)}',
                              'Ask the user; start a session with allow_delete_account=true when deleting the account is the test.' if 'deletion' in reason
                              else 'Ask the user; start a session with allow_transfer=true when moving money out is the test.' if 'allow_transfer' in reason
                              else 'Ask the user; start a session with allow_purchase=true when in-app purchases may be made.', retry='never')
        if not agent.config.allow_purchase and (PAYWALL_ACTION.search(label) or (PAYWALL_CTA.fullmatch(label) and PAYWALL_CONTEXT.search(screen.text))):
            raise DriverError('CONSEQUENTIAL_CONTROL', f'This control can spend money, tickets or coins (paywall or upgrade): {agent.redact(label)}',
                              'Ask the user; start a session with allow_purchase=true when in-app purchases may be made.', retry='never')
        if agent.repeated_without_progress(operation, element, screen):
            raise DriverError('NO_PROGRESS', f'{operation} on {agent.redact(label)!r} already produced no screen change.', 'Choose a different action or wait for the screen.', retry='never')

    # ----- actions ---------------------------------------------------------------------------------------------

    def _begin(self, ref: str | None = None, in_app: bool = True) -> tuple[Screen, str]:
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        if self.actions >= MAX_ACTIONS:raise DriverError('ACTION_LIMIT', f'A session allows {MAX_ACTIONS} actions.', 'End this session and start a new one.', retry='never')
        if ref is not None:self.parse_ref(ref)
        screen, foreground = self._fresh()
        if in_app:self._require_in_app(screen, foreground)
        return screen, foreground

    def _record(self, entry: dict[str, Any], before: Screen, after: Screen) -> dict[str, Any]:
        agent = self.agent
        step = len(agent.history)
        self._clock = (0.0, None)  # The screen was just read: measure the clock for this step afresh.
        entry.update(step=step, driver=True, elapsed_ms=agent.elapsed_ms(), device_time=self._device_time(), before_fingerprint=before.fingerprint,
                     after_fingerprint=after.fingerprint, page_changed=after.fingerprint != before.fingerprint,
                     screen=agent.public_screen(after), screenshot=agent.screenshot_deferred(after, step))
        agent.history.append(entry)
        agent._save_partial_trace()
        return entry

    def _dispatch(self, operation: str, before: Screen, entry: dict[str, Any], act) -> dict[str, Any]:
        try:
            act()
        except TargetCovered as exc:
            raise DriverError('TARGET_COVERED', str(exc), 'Scroll the control into view, then take a new snapshot.') from None
        except DriverError:
            raise
        except (DeviceError, ExecutionBlocked) as exc:
            # Input may have reached the app: record what is on screen now and never retry blindly.
            try:after = self.device.observe()
            except DeviceError:after = before
            self._record({**entry, 'error': self.agent.redact(str(exc))[:300]}, before, after)
            raise DriverError('DEVICE_ERROR', self.agent.redact(str(exc))[:500], 'Read the attached snapshot before acting again.', delivery='unknown',
                              retry='unsafe', snapshot=self._snapshot_data(self._take(after, self.device.foreground()))) from None
        self.actions += 1
        wait_text, wait_ms = self._step_wait or (None, 0)
        self._step_wait = None
        if wait_text:
            # A batch step that names the screen it leads to waits for that text instead of any change, so the next
            # step needs no separate wait call; the screen is still confirmed settled once the text is there.
            after = self.device.wait_for_change(before, wait_ms / 1000, until_text=wait_text)
            found = bool(self.device.last_wait_timings.get('text_found'))
            entry.update(wait_text=self.agent.redact(wait_text), wait_text_found=found)
        else:
            after = self.device.wait_for_change(before, SETTLE_SECONDS.get(operation, 4))
        # Read the foreground app before _record starts the deferred screenshot. UiAutomator2 runs one command at a
        # time, so a read queued behind a screenshot waits for it (foreground 41 ms alone, about 840 ms behind one on a
        # Galaxy S22), and the reply waited with it. Read first, the screenshot overlaps the host's next turn instead.
        foreground = self.device.foreground()
        recorded = self._record(entry, before, after)
        previous = self.last_snapshot
        snapshot = self._take(after, foreground)
        if wait_text and not entry['wait_text_found']:
            # The input was delivered; only the expected screen did not appear in time.
            raise DriverError('TIMEOUT', f'The action ran, but its wait_text did not appear within {wait_ms} ms.', 'Read the attached snapshot.',
                              delivery='delivered', retry='never', details={'step': recorded['step']}, snapshot=self._snapshot_data(snapshot))
        return {'step': recorded['step'], 'page_changed': recorded['page_changed'], 'screenshot': recorded['screenshot'],
                'snapshot': self._reply_snapshot(previous, snapshot)}

    def _reply_snapshot(self, previous: Snapshot | None, snapshot: Snapshot) -> dict[str, Any]:
        data = self._snapshot_data(snapshot)
        if self.reply_detail == 'changes':
            # When most of the screen changed, listing every removed control costs more than the screen itself.
            changes = self._changes_data(previous, snapshot)
            if len(json.dumps(changes, ensure_ascii=False)) < len(json.dumps(data, ensure_ascii=False)):data = changes
        return data

    def _element_entry(self, operation: str, element: Element, screen: Screen, ref: str) -> dict[str, Any]:
        same = sorted((other for other in screen.elements if identity(other) == identity(element)), key=lambda other: (other.bounds[1], other.bounds[0]))
        twins = len(same)
        # Which of the identical controls, in the order a saved path's `nth` counts them (top, then left).
        nth = next((number for number, other in enumerate(same, 1) if other.bounds == element.bounds), 0) if twins > 1 else 0
        return {'operation': operation, 'ref': ref, 'label': self.agent.redact(element.label), 'resource_id': element.resource_id,
                'class_name': element.class_name, 'target_bounds': list(element.bounds), 'twins': twins, **({'nth': nth} if nth else {}),
                'foreground': self.snapshots[self.parse_ref(ref).group(1)].foreground}

    def _permission_dialog(self, screen: Screen, foreground: str) -> bool:
        return (self.platform == 'Android' and foreground in PERMISSION_CONTROLLERS
                and not any(e.resource_id.startswith(SYSTEM_UI) for e in screen.elements))

    def _permission_choice(self, element: Element) -> str:
        """On an Android permission dialog only its answer buttons are tappable: deny always, grant with allow_consent."""
        label = element.label.strip()
        if DENY_LABEL.fullmatch(label):return 'deny'
        if ALLOW_PERMISSION.fullmatch(label):
            if self.agent.config.allow_consent:return 'allow'
            raise DriverError('PERMISSION_CHOICE', f'Granting an Android permission ({label}) needs explicit authorization.',
                              "Tap the deny-style button (Don't allow), or ask the user and start a session with allow_consent=true.", retry='never')
        raise DriverError('APP_BOUNDARY', 'On an Android permission dialog only its Allow or Deny buttons can be tapped.',
                          "Tap Don't allow, or mobile_back.", retry='never')

    def tap(self, ref: str) -> dict[str, Any]:
        screen, foreground = self._begin(ref, in_app=False)
        permission = self._permission_dialog(screen, foreground)
        if not permission:self._require_in_app(screen, foreground)
        element, _ = self.resolve(ref, screen, foreground)
        if 'TAP' not in element.operations:
            hint = 'Use mobile_type for text fields.' if element.role == 'textbox' else 'This control is disabled or not tappable.'
            raise DriverError('UNSUPPORTED_ACTION', f'{element.role} does not support TAP.', hint, retry='never')
        entry = self._element_entry('TAP', element, screen, ref)
        if permission:entry['permission_choice'] = self._permission_choice(element)
        else:self.guard('TAP', element, screen)
        return self._dispatch('TAP', screen, entry, lambda: self.device.tap(element, screen))

    def long_press(self, ref: str | None = None, text: str | None = None, hold_ms: int = LONG_PRESS_MS) -> dict[str, Any]:
        """Press and hold a control (by ref) or a unique piece of visible text, such as a comment that opens its
        actions on a long press. The same guards as a tap apply to the target."""
        if (ref is None) == (text is None):raise DriverError('INVALID_ARGS', 'Pass exactly one of ref or text.', retry='never')
        if text is not None and (not text.strip() or len(text) > 240):raise DriverError('INVALID_ARGS', 'text must be 1–240 characters.', retry='never')
        if not isinstance(hold_ms, int) or not LONG_PRESS_RANGE[0] <= hold_ms <= LONG_PRESS_RANGE[1]:
            raise DriverError('INVALID_ARGS', f'hold_ms must be {LONG_PRESS_RANGE[0]}–{LONG_PRESS_RANGE[1]}.', retry='never')
        screen, foreground = self._begin(ref)
        if ref is not None:
            element, _ = self.resolve(ref, screen, foreground)
            if not element.enabled:raise DriverError('UNSUPPORTED_ACTION', 'This control is disabled.', retry='never')
            entry = self._element_entry('LONG_PRESS', element, screen, ref)
        else:
            rects = text_rects(screen, text)
            if not rects:
                raise DriverError('NOT_FOUND', 'No visible text matches exactly.', 'Copy the text from the latest snapshot, or pass a ref.', retry='never',
                                  snapshot=self._snapshot_data(self._take(screen, foreground)))
            if len(rects) > 1:
                raise DriverError('AMBIGUOUS_TARGET', f'{len(rects)} visible text items match exactly; a long press never guesses which.',
                                  'Pass a ref, or text that appears once.', retry='never', snapshot=self._snapshot_data(self._take(screen, foreground)))
            target = Element('text', 'text', text.strip(), '', 'text', '', rects[0], ('TAP',), False)
            self.guard('TAP', target, screen)
            try:x, y = clear_press_point(screen, rects[0], TOUCH_MARGIN[self.platform])
            except TargetCovered:
                raise DriverError('TARGET_COVERED', 'Every point of that text is within reach of another control; a long press there could act on it.',
                                  'Pass the ref of the control that owns the long press.', retry='never') from None
            element = point_element(text.strip(), x, y)
            entry = {'operation': 'LONG_PRESS', 'text_target': self.agent.redact(text.strip()), 'label': self.agent.redact(text.strip()),
                     'target_bounds': list(rects[0]), 'press_point': [x, y], 'twins': 1, 'foreground': foreground}
        entry['hold_ms'] = hold_ms
        if ref is not None:self.guard('TAP', element, screen)
        return self._dispatch('LONG_PRESS', screen, entry, lambda: self.device.long_press(element, screen, hold_ms))

    def _focused_field(self, element: Element, screen: Screen) -> tuple[Element, Screen]:
        """On Android, focus the field first and confirm the intended field took focus (as the pipeline does)."""
        if self.platform != 'Android' or element.focused:return element, screen
        self.device.tap(element, screen)
        # Focusing opens the keyboard, which can slide the field (a bottom sheet moves up). Use the field only once
        # two observations agree on its bounds; an earlier read would locate it where it no longer is.
        deadline, previous = time.monotonic() + FOCUS_SETTLE_SECONDS, None
        while True:
            focused_screen, foreground = self._fresh()
            self._require_in_app(focused_screen, foreground)
            focused = self.agent.focused_text_field(focused_screen, element)
            if focused is not None and previous is not None and focused.bounds == previous.bounds:break
            if time.monotonic() >= deadline:
                if focused is None:raise DeviceError('The intended text field did not gain focus.')
                break
            previous = focused
            time.sleep(.2)
        return focused, focused_screen

    def type(self, ref: str, text: str | None = None, credential: str | None = None, keep_keyboard: bool = False) -> dict[str, Any]:
        if (text is None) == (credential is None):
            raise DriverError('INVALID_ARGS', 'Pass exactly one of text or credential.', retry='never')
        if credential is not None and credential not in {'email', 'password'}:
            raise DriverError('INVALID_ARGS', 'credential must be email or password.', retry='never')
        if text is not None and (not text.strip() or len(text) > INPUT_LIMIT):
            raise DriverError('INVALID_ARGS', f'text must be 1–{INPUT_LIMIT} characters.', retry='never')
        screen, foreground = self._begin(ref)
        element, _ = self.resolve(ref, screen, foreground)
        if 'TYPE_TEXT' not in element.operations:
            raise DriverError('UNSUPPORTED_ACTION', 'That control is not a text field.', retry='never')
        self.guard('TYPE_TEXT', element, screen)
        if credential is not None:
            provided = self.agent.credential_for(element, screen)
            if provided is None or provided[1] != credential:
                raise DriverError('CREDENTIAL_FIELD', f'This field was not recognized as the {credential} field.', 'Use the field the app labels for it.', retry='never')
            if not provided[0]:
                raise DriverError('CREDENTIAL_MISSING', f'SCOUT_TEST_{credential.upper()} is missing from the local .env.', 'Ask the user to add it to .env.', retry='never')
            value = provided[0]
            entry = {**self._element_entry('TYPE_CREDENTIAL', element, screen, ref), 'credential': credential, 'text_source': f'local {credential} credential'}
        else:
            if self.agent.guards_on and (element.password or is_credential_field(element) or PRIVATE_CODE_FIELD.search(f'{element.label} {element.resource_id}')):
                raise DriverError('CREDENTIAL_FIELD', 'Credentials and private codes are never typed from host text.', 'Use credential=email or credential=password, which read the local provider.', retry='never')
            try:check_text_entry(self.agent, element, text)
            except ExecutionBlocked as exc:raise DriverError('CREDENTIAL_FIELD', str(exc), retry='never') from None
            value = text
            entry = {**self._element_entry('TYPE_TEXT', element, screen, ref), 'text': self.agent.redact(text), 'text_source': 'MCP host'}

        def act():
            field_element, _ = self._focused_field(element, screen)
            if credential is not None:self.agent.credential_used = True
            self.device.type_text(field_element, value)
            if keep_keyboard:
                self._show_keyboard(field_element)
                return
            # iOS picks a key the keyboard actually shows; Android checks the IME first so Back never navigates.
            if self.platform != 'Android':self.device.hide_keyboard(field_element)
            else:self._hide_keyboard()
        if keep_keyboard:entry['keep_keyboard'] = True
        reply = self._dispatch('TYPE_TEXT', screen, entry, act)
        if credential is None:self.typed_texts.append(text)
        return reply

    def clear(self, ref: str) -> dict[str, Any]:
        screen, foreground = self._begin(ref)
        element, _ = self.resolve(ref, screen, foreground)
        if element.role != 'textbox':raise DriverError('UNSUPPORTED_ACTION', 'Only text fields can be cleared.', retry='never')
        self.guard('CLEAR_TEXT', element, screen)
        if not element.value:raise DriverError('NOTHING_TO_CLEAR', 'The field is already empty.', retry='never')
        return self._dispatch('CLEAR_TEXT', screen, self._element_entry('CLEAR_TEXT', element, screen, ref), lambda: self.device.clear_text(element))

    def swipe(self, direction: str, ref: str | None = None, text: str | None = None) -> dict[str, Any]:
        if direction not in {'up', 'down', 'left', 'right'}:raise DriverError('INVALID_ARGS', 'direction must be up, down, left or right.', retry='never')
        if ref and text is not None:raise DriverError('INVALID_ARGS', 'Pass ref or text, not both.', retry='never')
        if text is not None and (not text.strip() or len(text) > 240):raise DriverError('INVALID_ARGS', 'text must be 1–240 characters.', retry='never')
        screen, foreground = self._begin(ref or None)
        if text is not None:
            areas = scroll_areas(screen, text)
            if not areas or len(areas) > 1:
                code, message = (('NOT_FOUND', 'No visible text matches exactly.') if areas is None
                                 else ('UNSUPPORTED_ACTION', 'That text is not inside a scrollable area.') if not areas
                                 else ('AMBIGUOUS_TARGET', f'That text appears in {len(areas)} scrollable areas.'))
                raise DriverError(code, message, 'Copy other text from inside the list to scroll, or pass a ref.', retry='never',
                                  snapshot=self._snapshot_data(self._take(screen, foreground)))
            self.guard('SWIPE', Element('text', 'text', text.strip(), '', 'text', '', areas[0], (), False), screen)
            rect, (far, near) = areas[0], (.85, .15)
            entry = {'operation': 'SWIPE_' + direction.upper(), 'direction': direction, 'scroll_text': self.agent.redact(text.strip()), 'target_bounds': list(rect)}
        elif ref:
            element, _ = self.resolve(ref, screen, foreground)
            self.guard('SWIPE', element, screen)
            rect, (far, near) = element.bounds, (.85, .15)
            entry = {**self._element_entry('SWIPE', element, screen, ref), 'direction': direction}
        else:
            rect, (far, near) = (0, 0, screen.width, screen.height), (.75, .30)
            entry = {'operation': 'SWIPE_' + direction.upper(), 'direction': direction}
        x1, y1, x2, y2 = rect
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        points = {'up': (cx, int(y1 + (y2 - y1) * far), cx, int(y1 + (y2 - y1) * near)), 'down': (cx, int(y1 + (y2 - y1) * near), cx, int(y1 + (y2 - y1) * far)),
                  'left': (int(x1 + (x2 - x1) * far), cy, int(x1 + (x2 - x1) * near), cy), 'right': (int(x1 + (x2 - x1) * near), cy, int(x1 + (x2 - x1) * far), cy)}[direction]
        if points[:2] == points[2:]:raise DriverError('UNSUPPORTED_ACTION', 'The target is too small for this gesture.', retry='never')
        entry['gesture'] = {'start': list(points[:2]), 'end': list(points[2:]), 'duration_ms': 320}
        return self._dispatch('SWIPE', screen, entry, lambda: self.device.swipe_coordinates(*points, 320))

    def back(self) -> dict[str, Any]:
        # Back is the way home from a screen outside the app, so it is the one action allowed there.
        screen, foreground = self._begin(in_app=False)
        return self._dispatch('BACK', screen, {'operation': 'BACK', 'foreground': foreground}, self.device.back)

    def _show_keyboard(self, field: Element) -> None:
        """Some apps offer Send only while the keyboard is open. A field that already had focus takes text without
        opening it, so tap the field once if the keyboard is closed."""
        call = getattr(self.device, '_call', None)
        if call is None or call(lambda driver: driver.is_keyboard_shown()):return
        screen, foreground = self._fresh()
        self._require_in_app(screen, foreground)
        boxes = [item for item in screen.elements if item.role == 'textbox']
        current = next((item for item in boxes if item.focused), boxes[0] if len(boxes) == 1 else None)
        if current is None:raise DeviceError('The text field was not found again to open the keyboard.')
        self.device.tap(current, screen)

    def _hide_keyboard(self) -> None:
        """Close the keyboard only when it is showing; Android's fallback (Back) would otherwise navigate."""
        call = getattr(self.device, '_call', None)
        if call is None:return
        try:
            if call(lambda driver: driver.is_keyboard_shown()):call(lambda driver: driver.hide_keyboard())
        except DeviceError:
            pass

    def snapshot(self, include_bounds: bool = False) -> dict[str, Any]:
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        screen, foreground = self._fresh()
        return self._snapshot_data(self._take(screen, foreground), include_bounds)

    def find(self, query: str) -> dict[str, Any]:
        query = (query or '').strip()
        if not query or len(query) > 240:raise DriverError('INVALID_ARGS', 'query must be 1–240 characters.', retry='never')
        data = self.snapshot()
        needle = query.casefold()
        matches = [node for node in data['elements'] if needle in node.get('label', '').casefold() or needle in node.get('id', '').casefold()]
        return {'snapshot_id': data['snapshot_id'], 'query': query, 'matches': matches, 'in_page_text': needle in data['text'].casefold(),
                'foreground': data['foreground'], 'in_app': data['in_app']}

    def wait(self, text: str | None = None, absent_text: str | None = None, timeout_ms: int = 5000, poll_ms: int = 250) -> dict[str, Any]:
        if (bool(text and text.strip())) == (bool(absent_text and absent_text.strip())):
            raise DriverError('INVALID_ARGS', 'Pass exactly one of text or absent_text.', retry='never')
        if not 100 <= timeout_ms <= 60000 or not 50 <= poll_ms <= 5000:
            raise DriverError('INVALID_ARGS', 'timeout_ms must be 100–60000 and poll_ms 50–5000.', retry='never')
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        started = time.monotonic()
        deadline = started + timeout_ms / 1000
        polls = 0
        while True:
            screen, foreground = self._fresh()
            polls += 1
            seen = ' '.join([screen.text, *[e.label for e in screen.elements]]).casefold()
            met = (text.casefold() in seen) if text else (bool(seen.strip()) and absent_text.casefold() not in seen)
            if met or time.monotonic() >= deadline:
                data = self._snapshot_data(self._take(screen, foreground))
                waited = round((time.monotonic() - started) * 1000)
                if not met:
                    raise DriverError('TIMEOUT', f'The condition did not hold within {timeout_ms} ms.', 'Read the attached snapshot.',
                                      details={'waited_ms': waited, 'polls': polls}, snapshot=data)
                return {'waited_ms': waited, 'polls': polls, 'snapshot': data}
            time.sleep(poll_ms / 1000)

    def check(self, check_id: str, method: str, expected: str = '', state: str | None = None, required: bool = True,
              context_text: str = '', timeout_ms: int = 0, poll_ms: int = 250, near_text: str = '', since: str = '',
              rules: list[dict[str, Any]] | None = None, tolerance_s: int = 2, case_id: str = '') -> dict[str, Any]:
        """Scout judges one condition on a fresh screen and records it as a checkpoint verdict. No model is used.
        A saved case's classification checkpoint (a described expectation) is not judged: Scout keeps the screen and
        its screenshot as needs_review, and the host records its verdict from that image with review_check.

        text_present / text_absent: case-insensitive substring of the screen text (control labels are not screen text).
        text_matches: a case-insensitive regular expression searched in the screen text.
        control_state: the one control whose label is exactly `expected` is enabled, disabled, checked or unchecked;
            absent: no control has that label, alone or with a badge ("Emotions, NEW"). It needs context_text.
        time_label: the relative-time label `rules` give for an item created at `since`, read against the device clock.
        context_text must be on screen for the check to count; near_text limits text checks to the few text items around
        it, so a label is matched to its own item, not another one on the same screen.
        case_id records the verdict on that covered case's checkpoint `check_id`, as the case defines it.
        """
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        case = checkpoint = None
        if case_id:
            case, checkpoint = self._covered_checkpoint(case_id, check_id, method, expected, state, context_text, near_text, since, rules)
            method, expected, state, required = checkpoint['method'], checkpoint['expected'], checkpoint.get('state'), checkpoint['required']
        if checkpoint is not None and method == 'classification':
            return self._capture_for_review(case_id, case, checkpoint, context_text)
        spec = self._check_spec(check_id, method, expected, state, required, context_text, near_text, since, rules, tolerance_s)
        if not 0 <= timeout_ms <= 30000 or not 50 <= poll_ms <= 5000:
            raise DriverError('INVALID_ARGS', 'timeout_ms must be 0–30000 and poll_ms 50–5000.', retry='never')
        if not case and check_id in self.checks and self.checks[check_id] != spec:
            raise DriverError('INVALID_ARGS', f'Check {check_id!r} was defined differently earlier; use a new id for a different check.', retry='never')
        if not case and check_id not in self.checks and len(self.checks) >= MAX_CHECKS:
            raise DriverError('INVALID_ARGS', f'A session records at most {MAX_CHECKS} checks; re-check an existing id instead.', retry='never')
        deadline = time.monotonic() + timeout_ms / 1000
        polls = 0
        while True:
            screen, foreground = self._fresh()
            self._clock = (0.0, None)  # Judge against the device clock at this observation.
            now = self._device_time()
            polls += 1
            verdict, reason, observed, labels = self._judge(spec, screen, foreground, now)
            if verdict == 'satisfied' or time.monotonic() >= deadline:break
            time.sleep(poll_ms / 1000)
        entry = {'operation': 'CHECK', 'check_id': check_id, 'method': method, 'verdict': verdict,
                 'label': self.agent.redact(spec['expected'] or ' or '.join(labels or []))[:200]}
        if labels is not None:entry['accepted_labels'] = labels
        if case:entry['case_id'] = case_id
        entry = self._record(entry, screen, screen)
        if case:
            attempts = case['verdicts'].get(check_id, {}).get('attempts', 0) + 1
            case['verdicts'][check_id] = {**checkpoint, 'verdict': verdict, 'confidence': 1.0 if verdict in {'satisfied', 'violated'} else 0.0,
                                          'reason': reason, 'evidence_steps': [entry['step']], 'observed': observed[:2000], 'attempts': attempts}
            left = [item['id'] for item in case['checkpoints'] if item['required'] and item['id'] not in case['verdicts']]
            return {'id': check_id, 'case_id': case_id, 'verdict': verdict, 'reason': reason, 'attempts': attempts, 'polls': polls, 'step': entry['step'],
                    'required_left': left, 'device_time': now, 'screenshot': entry['screenshot'],
                    'snapshot': self._reply_snapshot(self.last_snapshot, self._take(screen, foreground))}
        attempts = self.agent.checkpoint_verdicts.get(check_id, {}).get('attempts', 0) + 1
        self.checks[check_id] = spec
        replay = self._replay_definition(spec, labels)
        self.agent.checkpoints = [self._replay_definition(item, self.agent.checkpoint_verdicts.get(key, {}).get('accepted_labels'))
                                  if key != check_id else replay for key, item in self.checks.items()]
        verdict_record = {**replay, 'verdict': verdict, 'confidence': 1.0 if verdict in {'satisfied', 'violated'} else 0.0, 'reason': reason,
                          'evidence_steps': [entry['step']], 'observed': observed[:2000], 'attempts': attempts, 'device_time': now}
        if spec.get('near_text'):verdict_record['near_text'] = spec['near_text']
        if labels is not None:verdict_record.update(accepted_labels=labels, since=spec['since'])
        self.agent.checkpoint_verdicts[check_id] = verdict_record
        reply = {'id': check_id, 'verdict': verdict, 'reason': reason, 'attempts': attempts, 'polls': polls, 'step': entry['step'],
                 'device_time': now, 'screenshot': entry['screenshot'], 'snapshot': self._reply_snapshot(self.last_snapshot, self._take(screen, foreground))}
        if labels is not None:reply['accepted_labels'] = labels
        return reply

    def _capture_for_review(self, case_id: str, case: dict[str, Any], checkpoint: dict[str, Any], context_text: str) -> dict[str, Any]:
        """Scout keeps the screen and its screenshot as evidence for a saved case's described checkpoint. Jev may pass it
        when it is confident the screenshot shows the expected result (judged_by=jev, see image_judge); otherwise it is
        needs_review: the host opens that screenshot (get_run_screenshot) and records its own verdict with review_check,
        labelled as the assistant's. Jev never fails a checkpoint, and the host can still overrule a Jev pass."""
        screen, foreground = self._keyboard_down_for_evidence(*self._fresh())
        now = self._device_time()
        text = self.agent.redact(screen.text)
        if not self._in_app(foreground, screen):
            verdict, reason = 'not_observable', 'The target app was not in front, so there is nothing to review.'
        elif context_text and context_text.casefold() not in text.casefold():
            verdict, reason = 'not_observable', f'The context text {context_text!r} was not on screen, so this is not the screen the check is about.'
        else:
            verdict, reason = 'needs_review', 'Described expectation: open this step\'s screenshot and record your verdict with review_check.'
        entry = self._record({'operation': 'CHECK', 'check_id': checkpoint['id'], 'method': 'classification', 'verdict': verdict,
                              'label': self.agent.redact(checkpoint['expected'])[:200], 'case_id': case_id}, screen, screen)
        self.agent.flush_screenshots(raise_errors=False)  # the host opens it before the next action
        attempts = case['verdicts'].get(checkpoint['id'], {}).get('attempts', 0) + 1
        case['verdicts'][checkpoint['id']] = {**checkpoint, 'verdict': verdict, 'confidence': 0.0, 'reason': reason,
                                              'evidence_steps': [entry['step']], 'observed': text[:2000], 'attempts': attempts,
                                              'screenshot': entry['screenshot']}
        judged_by = jev_answer = None
        if verdict == 'needs_review':
            self.reviewable[(case_id, checkpoint['id'])] = entry
            jev = self._jev_image_pass(case, checkpoint, entry)
            jev_answer = {key: jev[key] for key in ('noul', 'model', 'note')}
            case['verdicts'][checkpoint['id']]['jev'] = jev_answer
            if jev['pass']:
                verdict, judged_by = 'satisfied', 'jev'
                reason = f"Jev judged the step {entry['step']} screenshot ({entry['screenshot']}) shows the expected result ({jev['noul']}; {jev['model']})."
                case['verdicts'][checkpoint['id']].update(verdict=verdict, confidence=jev['noul'], reason=reason, judged_by='jev')
                self.agent.history.append({'step': len(self.agent.history), 'driver': True, 'operation': 'REVIEW', 'check_id': checkpoint['id'], 'case_id': case_id,
                                           'verdict': verdict, 'judged_by': 'jev', 'confidence': jev['noul'], 'evidence_step': entry['step'], 'screenshot': None,
                                           'label': self.agent.redact(checkpoint['expected'])[:200], 'elapsed_ms': self.agent.elapsed_ms()})
                self.agent._save_partial_trace()
        left = [item['id'] for item in case['checkpoints'] if item['required'] and case['verdicts'].get(item['id'], {}).get('verdict') != 'satisfied']
        reply = {'id': checkpoint['id'], 'case_id': case_id, 'verdict': verdict, 'reason': reason, 'attempts': attempts, 'step': entry['step'],
                'required_left': left, 'device_time': now, 'run_id': self.run_id, 'screenshot': entry['screenshot'], 'expected': checkpoint['expected'],
                'next': ('Passed by Jev: no need to open the screenshot. Overrule it with get_run_screenshot then review_check only if you doubt it.'
                         if judged_by == 'jev' else
                         'get_run_screenshot(run_id, screenshot), then review_check(session_id, case_id, id, verdict, reason)'
                         if verdict == 'needs_review' else 'Reach the screen the expectation is about, then check again.'),
                'snapshot': self._reply_snapshot(self.last_snapshot, self._take(screen, foreground))}
        if judged_by:reply['judged_by'] = judged_by
        if jev_answer:reply['jev'] = jev_answer  # what Jev said, pass or not
        return reply

    def _jev_image_pass(self, case: dict[str, Any], checkpoint: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
        """Jev's answer on the kept screenshot; no pass when the image is missing."""
        path = self.agent.output / str(entry.get('screenshot'))
        if not entry.get('screenshot') or not path.is_file():
            return {'pass': False, 'noul': None, 'model': '', 'note': 'No screenshot was kept for this step.'}
        return image_judge.judge(path.read_bytes(), checkpoint['expected'], case.get('title', ''))

    def _keyboard_down_for_evidence(self, screen, foreground):
        """A screen with a focused text field is captured only with the keyboard down (its suggestions can be personal).
        When the device says the keyboard is up, close it (Back closes only the keyboard while it is up) and read again;
        the step is recorded. The text typed so far stays in the field."""
        if self.platform != 'Android' or not any(e.focused and e.sensitive for e in screen.elements):return screen, foreground
        shown = getattr(self.device, 'keyboard_shown', lambda: None)
        if shown() is not True:return screen, foreground
        # An app may close the keyboard itself just after an action (Twomi's Send). A Back that lands once the keyboard is
        # down goes to the app and leaves the screen (CA-6119: the chat went to Inbox), so the keyboard must still be up
        # a moment later. If it went down on its own, read the screen again and press nothing.
        time.sleep(KEYBOARD_SETTLE_SECONDS)
        if shown() is not True:return self._fresh()
        self.device.hide_keyboard()
        after, after_foreground = self._fresh()
        left = not self._keyboard_only_changed(screen, foreground, after, after_foreground)
        self.agent.history.append({'step': len(self.agent.history), 'driver': True, 'operation': 'HIDE_KEYBOARD', 'note': 'keyboard closed so the screen can be kept as evidence',
                                   'elapsed_ms': self.agent.elapsed_ms(), 'screenshot': None, 'before_fingerprint': screen.fingerprint,
                                   'after_fingerprint': after.fingerprint, **({'left_screen': True} if left else {})})
        if left:
            # Never judge a check on a screen Scout's own Back reached: refuse, and show where the device is now.
            self.agent._save_partial_trace()
            raise DriverError('KEYBOARD_LEFT_SCREEN', 'Closing the keyboard for evidence left the screen (the keyboard was already going down), '
                              'so nothing was judged or recorded.', 'Return to the screen the check is about, then check again.',
                              delivery='delivered', retry='never', snapshot=self._snapshot_data(self._take(after, after_foreground)))
        return after, after_foreground

    @staticmethod
    def _keyboard_only_changed(before: Screen, before_foreground: str, after: Screen, after_foreground: str) -> bool:
        """Back closed only the keyboard: the same app is in front and the field that had focus is still on screen
        (its bounds may move as the keyboard goes; its label and id stay)."""
        if after_foreground != before_foreground:return False
        fields = {(e.resource_id, e.label) for e in after.elements if e.role == 'textbox'}
        return all((e.resource_id, e.label) in fields for e in before.elements if e.focused and e.sensitive)

    def review_check(self, case_id: str, check_id: str, verdict: str, reason: str) -> dict[str, Any]:
        """Record the host's verdict on a described checkpoint from the screenshot Scout kept for it. Only after that
        screenshot was opened in this session; the verdict is labelled judged_by=assistant everywhere it is shown."""
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        bad = lambda message: DriverError('INVALID_ARGS', message, retry='never')
        case = self.covers.get(case_id)
        if case is None:raise bad('This session does not cover that case.')
        entry = self.reviewable.get((case_id, check_id))
        if entry is None:raise bad('Check this checkpoint with mobile_check case_id first; Scout keeps the screen to review.')
        if verdict not in {'satisfied', 'violated', 'not_observable'}:raise bad('verdict must be satisfied, violated or not_observable.')
        reason = (reason or '').strip()
        if len(reason) < 15:raise bad('Say what the screenshot shows that settles it (at least 15 characters).')
        if entry['screenshot'] not in self.viewed_screenshots:
            raise DriverError('NOT_VIEWED', 'Open the screenshot first: a verdict on a described expectation must come from the image.',
                              f'get_run_screenshot(run_id="{self.run_id}", filename="{entry["screenshot"]}")', retry='never')
        checkpoint = next(item for item in case['checkpoints'] if item['id'] == check_id)
        record = {**checkpoint, 'verdict': verdict, 'confidence': 1.0 if verdict != 'not_observable' else 0.0,
                  'reason': 'Assistant review of the step ' + str(entry['step']) + ' screenshot (' + entry['screenshot'] + '): ' + self.agent.redact(reason)[:600],
                  'evidence_steps': [entry['step']], 'observed': case['verdicts'][check_id].get('observed', ''),
                  'attempts': case['verdicts'][check_id].get('attempts', 1), 'screenshot': entry['screenshot'], 'judged_by': 'assistant'}
        if case['verdicts'][check_id].get('jev'):record['jev'] = case['verdicts'][check_id]['jev']  # keep what Jev said beside the review
        case['verdicts'][check_id] = record
        self.agent.history.append({'step': len(self.agent.history), 'driver': True, 'operation': 'REVIEW', 'check_id': check_id, 'case_id': case_id,
                                   'verdict': verdict, 'judged_by': 'assistant', 'evidence_step': entry['step'], 'screenshot': None,
                                   'label': self.agent.redact(reason)[:200], 'elapsed_ms': self.agent.elapsed_ms()})
        self.agent._save_partial_trace()
        left = [item['id'] for item in case['checkpoints'] if item['required'] and case['verdicts'].get(item['id'], {}).get('verdict') != 'satisfied']
        return {'id': check_id, 'case_id': case_id, 'verdict': verdict, 'judged_by': 'assistant', 'evidence_step': entry['step'], 'required_left': left}

    def _covered_checkpoint(self, case_id, check_id, method, expected, state, context_text, near_text, since, rules):
        """The pinned case and its checkpoint. The case says what to look for; the host only says when to look."""
        bad = lambda message: DriverError('INVALID_ARGS', message, retry='never')
        case = self.covers.get(case_id)
        if case is None:raise bad('This session does not cover that case; pass it in case_ids when starting the session.')
        checkpoint = next((item for item in case['checkpoints'] if item['id'] == check_id), None)
        if checkpoint is None:raise bad(f'The case has no checkpoint {check_id!r}. It has: ' + ', '.join(item['id'] for item in case['checkpoints']) + '.')
        if (method and method != checkpoint['method']) or (expected and expected.strip() != checkpoint['expected']) or (state and state != checkpoint.get('state')):
            raise bad('The check differs from the saved case. Leave method, expected and state out; Scout takes them from the case.')
        if near_text or since or rules is not None:raise bad('near_text, since and rules do not apply to a saved case\'s checkpoint.')
        if (checkpoint['method'] == 'text_absent' or checkpoint.get('state') == 'absent') and not context_text:
            raise bad('Pass context_text: text that proves this is the right screen. Absence on another screen proves nothing.')
        return case, checkpoint

    def _check_spec(self, check_id, method, expected, state, required, context_text, near_text, since, rules, tolerance_s) -> dict[str, Any]:
        """Validate a check and return its full definition (what a re-check must repeat exactly)."""
        bad = lambda message: DriverError('INVALID_ARGS', message, retry='never')
        if not isinstance(check_id, str) or not CHECK_ID.fullmatch(check_id):raise bad('id must be 1–40 letters, digits, underscores or hyphens.')
        if method not in CHECK_METHODS:raise bad('method must be text_present, text_absent, text_matches, control_state or time_label.')
        expected = expected.strip() if isinstance(expected, str) else expected
        if method == 'time_label':
            if expected:raise bad('time_label takes its labels from rules, not expected.')
        elif not isinstance(expected, str) or not expected or len(expected) > 1000:raise bad('expected must be 1–1000 characters.')
        if (method == 'control_state') != (state is not None) or (state is not None and state not in CONTROL_STATES):
            raise bad(f'control_state needs state {STATES_TEXT}; other methods take no state.')
        if state == 'absent' and not context_text:
            raise bad('Pass context_text: text that proves this is the right screen. Absence on another screen proves nothing.')
        if type(required) is not bool:raise bad('required must be true or false.')
        for name, value in (('context_text', context_text), ('near_text', near_text)):
            if not isinstance(value, str) or len(value) > 240:raise bad(f'{name} must be at most 240 characters.')
        if near_text and method == 'control_state':raise bad('near_text applies to text checks, not control_state.')
        spec: dict[str, Any] = {'id': check_id, 'method': method, 'expected': expected, 'required': required, 'context_text': context_text,
                                'near_text': near_text}
        if state:spec['state'] = state
        if method == 'text_matches':
            try:compile_pattern(expected)
            except ValueError as exc:raise bad(str(exc)) from None
        if method == 'time_label':
            try:created = datetime.fromisoformat(str(since))
            except ValueError:created = None
            if created is None or created.tzinfo is None:raise bad('time_label needs since: the item\'s creation time as ISO 8601 with a UTC offset, e.g. a step\'s device_time.')
            if type(tolerance_s) is not int or not 0 <= tolerance_s <= 10:raise bad('tolerance_s must be 0–10 seconds.')
            spec.update(since=created.isoformat(), rules=parse_time_rules(rules), tolerance_s=tolerance_s)
        elif since or rules is not None:
            raise bad('since and rules apply to time_label only.')
        texts = [expected, context_text, near_text, *[rule['text'] for rule in spec.get('rules', [])]]
        if any(self.agent.redact(text) != text for text in texts):raise bad('Checks cannot contain a credential or an email address.')
        return spec

    @staticmethod
    def _replay_definition(spec: dict[str, Any], labels: list[str] | None) -> dict[str, Any]:
        """The checkpoint a saved case can replay. A time_label is recorded as the label it expected at this check."""
        if spec['method'] == 'time_label':
            return {'id': spec['id'], 'expected': (labels or ['(no label)'])[0], 'scope': 'during_run', 'required': spec['required'], 'method': 'text_present'}
        definition = {'id': spec['id'], 'expected': spec['expected'], 'scope': 'during_run', 'required': spec['required'], 'method': spec['method']}
        if spec.get('state'):definition['state'] = spec['state']
        if spec.get('state') == 'absent':definition['scope'] = 'final'
        return definition

    def _judge(self, spec: dict[str, Any], screen: Screen, foreground: str, now: str | None) -> tuple[str, str, str, list[str] | None]:
        text = self.agent.redact(screen.text)
        labels = None
        if not self._in_app(foreground, screen):
            return 'not_observable', 'The target app was not in front, so the check could not be judged.', text, labels
        if spec['context_text'] and spec['context_text'].casefold() not in text.casefold():
            return 'not_observable', f'The context text {spec["context_text"]!r} was not on screen, so this is not the screen the check is about.', text, labels
        if spec['method'] == 'control_state':
            elements = self.agent.public_screen(screen)['elements']
            holds = control_state(elements, spec['expected'], spec['state'])
            observed = json.dumps(elements, ensure_ascii=False)
            if holds is None:return 'not_observable', 'The screen showed no controls, or too many to check.' if spec['state'] == 'absent' else 'No single control has exactly that label (or it is not checkable).', observed, labels
            return ('satisfied' if holds else 'violated'), f'Exact {spec["state"]} check on the observed controls.', observed, labels
        if not text.strip():
            return 'not_observable', 'Screen text was unavailable.', text, labels
        windows = [text]
        if spec['near_text']:
            items = text.split(' · ')
            anchors = [index for index, item in enumerate(items) if spec['near_text'].casefold() in item.casefold()]
            if not anchors:
                return 'not_observable', f'The near text {spec["near_text"]!r} was not on screen.', text, labels
            windows = [' · '.join(items[max(0, index - NEAR_WINDOW):index + NEAR_WINDOW + 1]) for index in anchors]
        where = f' next to {spec["near_text"]!r}' if spec['near_text'] else ' on the observed screen'
        if spec['method'] == 'time_label':
            try:observed_at = datetime.fromisoformat(now) if now else None
            except ValueError:observed_at = None
            if observed_at is None:
                return 'not_observable', 'The device clock could not be read, so the expected label is unknown.', text, labels
            created = datetime.fromisoformat(spec['since'])
            labels = list(dict.fromkeys(time_label(spec['rules'], created, observed_at + timedelta(seconds=delta))
                                        for delta in range(-spec['tolerance_s'], spec['tolerance_s'] + 1)))
            found = any(label.casefold() in window.casefold() for label in labels for window in windows)
            age = int((observed_at - created).total_seconds())
            reason = (f'Created {spec["since"]}, observed {now} (age {age} s, ±{spec["tolerance_s"]} s): expected '
                      + ' or '.join(repr(label) for label in labels) + where + '.')
            return ('satisfied' if found else 'violated'), reason, text, labels
        if spec['method'] == 'text_matches':
            found = any(text_matches(spec['expected'], window) for window in windows)
            how = 'Case-insensitive pattern search'
        else:
            found = any(spec['expected'].casefold() in window.casefold() for window in windows)
            how = 'Literal case-insensitive text check'
        satisfied = not found if spec['method'] == 'text_absent' else found
        return ('satisfied' if satisfied else 'violated'), f'{how}{where}.', text, labels

    def _target_ref(self, step: dict[str, Any]) -> str:
        """A batch step names its control by `ref`, or by exact `label` or resource `id` on the current screen."""
        if step.get('ref'):return str(step['ref'])
        label, resource = step.get('label'), step.get('id')
        if not label and not resource:raise DriverError('INVALID_ARGS', 'This step needs ref, label or id.', retry='never')
        screen, foreground = self._fresh()
        self._require_in_app(screen, foreground)
        snapshot = self._take(screen, foreground)
        matches = [e for e in screen.elements if (not label or e.label.casefold() == str(label).casefold()) and (not resource or e.resource_id == resource)]
        if len(matches) != 1:
            raise DriverError('STALE_REF' if not matches else 'AMBIGUOUS_TARGET',
                              f'{len(matches)} controls match {label or resource!r} on the current screen.', 'Use a ref from the attached snapshot.',
                              details={'reason': 'label_absent' if not matches else 'label_ambiguous'}, snapshot=self._snapshot_data(snapshot))
        return f'@{snapshot.id}:e{matches[0].index}'

    def block(self, name: str, params: dict[str, dict[str, str]] | None = None, shared_params: dict[str, str] | None = None,
              account_username: str = '', resume: bool = False) -> dict[str, Any]:
        """Replay a saved setup block, after the blocks its `after` chain needs, on this session's device and record
        every action in this session's trace. No model chooses a step. Passed when the block's ends_on_text is on screen;
        on a stop the reply names the action and the host carries on from the current screen itself. With resume, the
        replay starts after the furthest block of the chain whose end text is on screen now, when the last replay on this
        device ran that part of the chain with the same revisions and params."""
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        if self.platform == 'Web':raise DriverError('UNSUPPORTED_ACTION', 'Setup blocks run on Android and iOS sessions.', retry='never')
        if self.blocks_run >= MAX_BLOCKS:raise DriverError('ACTION_LIMIT', f'A session replays at most {MAX_BLOCKS} setup blocks.', 'End this session and start a new one.', retry='never')
        from . import setup_blocks
        from .agent import with_unique
        from .starting_conditions import validate_account_username
        bad = lambda message: DriverError('INVALID_ARGS', message, retry='never')
        try:
            names = setup_blocks.chain(self.platform, self.package, name)
            params = params or {}
            unknown = sorted(set(params) - set(names))
            if unknown:raise bad(f'params names {unknown[0]!r}, which is not in the chain {" -> ".join(names)}.')
            actions = []
            for block_name in names:
                declared = {p['name'] for p in setup_blocks.load(self.platform, self.package, block_name)['params']}
                given = {k: v for k, v in (shared_params or {}).items() if k in declared} | params.get(block_name, {})
                actions.append({'id': block_name, 'operation': 'USE_BLOCK', 'package': self.package, 'block': block_name, 'params': given})
            execution = {'schema_version': 2, 'required_capabilities': ['setup_blocks'], 'actions': actions, 'finish': 'verify',
                         'timeout_seconds': BLOCK_TIMEOUT_SECONDS}
            expanded, records = setup_blocks.expand(execution, self.platform)
            target = setup_blocks.load(self.platform, self.package, name)
            username = validate_account_username(account_username)
        except DriverError:raise
        except (ValueError, KeyError, setup_blocks.BlockError) as exc:raise bad(str(exc)[:300]) from None
        if any(a['operation'] == 'REQUIRE' and a['require_account'] for a in expanded['actions']) and not username:
            raise bad(f'{" -> ".join(names)} checks the signed-in account: pass account_username.')
        if any(a['operation'] == 'PURCHASE_ENTRY' for a in expanded['actions']):raise bad('Setup blocks cannot buy.')
        agent = self.agent
        skipped: list[dict[str, Any]] = []
        mark = lambda record: {'block': record['block'], 'revision': record['revision'], 'params': record['params']}
        if resume:
            screen_now, _ = self._fresh()
            visible = agent.redact(screen_now.text).casefold()
            before = _read_block_state(self.serial, self.package)
            for k in range(len(records) - 1, -1, -1):
                block_k = setup_blocks.load(self.platform, self.package, records[k]['block'], revision=records[k]['revision'])
                end_text = re.sub(r'\{\{\s*([^{}\s]*)\s*\}\}', lambda m: records[k]['params'].get(m.group(1), m.group(0)), block_k['ends_on_text'])
                if [mark(r) for r in records[:k + 1]] == before[:k + 1] and end_text.casefold() in visible:
                    skipped = records[:k + 1]
                    break
        skip_ids = {i for record in skipped for i in record['action_ids']}
        if skipped:
            expanded = {**expanded, 'actions': [a for a in expanded['actions'] if a['id'] not in skip_ids]}
        saved = (agent.execution, agent.execution_template, agent.boundary, agent.account_username, agent.account_source)
        self.blocks_run += 1
        first_step = len(agent.history)
        agent.execution_template = expanded
        agent.execution = with_unique(expanded, agent.unique_value)
        agent.boundary = Boundary(agent)
        if username:agent.account_username, agent.account_source = username, 'run input'
        runner = BlockReplay(agent, self.blocks_run)
        started = time.monotonic()
        try:
            runner.replay.update(mode='replaying')
            actions_now = agent.execution['actions']
            for position, action in enumerate(actions_now):
                runner.this_action, runner.next_action = action, (actions_now[position + 1] if position + 1 < len(actions_now) else None)
                try:runner.run_action(action)
                except Exception as exc:
                    runner.stopped(exc, position, action)
                    break
                runner.replay['replayed'] = position + 1
            else:
                agent.flush_screenshots(raise_errors=False)
                runner.replay.update(mode='replayed')
                runner.event('replay_finished', replayed=runner.replay['replayed'], total=runner.replay['total'])
        finally:
            agent.execution, agent.execution_template, agent.boundary, agent.account_username, agent.account_source = saved
        for entry in agent.history[first_step:]:  # each replayed step names the block it came from (<block>.<action>)
            entry.setdefault('block', str(entry.get('action_id') or name).split('.')[0])
        screen, foreground = self._fresh()
        reached = target['ends_on_text'].casefold() in agent.redact(screen.text).casefold()
        status = 'Passed' if runner.replay['mode'] == 'replayed' and reached else 'Stopped'
        # Kept for resume: every block of the chain that ran to its last action, so a stop keeps what came before it.
        done_ids = skip_ids | {a['id'] for a in actions_now[:runner.replay['replayed']]}
        finished = []
        for record in records:
            if status != 'Passed' and not set(record['action_ids']) <= done_ids:break
            finished.append(mark(record))
        _write_block_state(self.serial, self.package, finished)
        agent.history.append({'step': len(agent.history), 'driver': True, 'operation': 'BLOCK', 'label': name, 'block_chain': names,
                              'status': status, 'replay': runner.replay, 'blocks': records, 'screenshot': None, 'elapsed_ms': agent.elapsed_ms()})
        agent._save_partial_trace()
        self.actions += 1
        reply = {'block': name, 'chain': names, 'status': status, 'replayed': runner.replay['replayed'], 'total': runner.replay['total'],
                 'ends_on_text': target['ends_on_text'], 'reached_end_screen': reached, 'seconds': round(time.monotonic() - started, 1),
                 'first_step': first_step, 'last_step': len(agent.history) - 2}
        if skipped:
            reply['resumed_after'] = skipped[-1]['block']
            reply['note'] = (f'Started after {skipped[-1]["block"]}: its end text was on screen and the last replay on this device ran '
                             'it with the same params. Changes made by hand since then are still there.')
        if status != 'Passed':
            reply['stopped'] = {k: runner.replay[k] for k in ('stop_reason', 'action_id', 'operation', 'detail') if k in runner.replay} or {'detail': 'The end screen text is not on screen.'}
            reply['next'] = 'Carry on from the current screen yourself to reach the block\'s end screen, then continue the case.'
        reply['snapshot'] = self._reply_snapshot(self.last_snapshot, self._take(screen, foreground))
        return reply

    def batch(self, steps: list[dict[str, Any]], until_text: str | None = None, save_as: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run up to MAX_BATCH steps in order, each guarded and recorded like a single call; stop at the first failure,
        or as soon as `until_text` is on screen. Only the final screen is returned. With save_as, a batch whose steps all
        ran is saved as a setup block (the route only: checks and reads are left out)."""
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        if save_as is not None:self._check_save_as(save_as, steps)
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_BATCH or not all(isinstance(step, dict) for step in steps):
            raise DriverError('INVALID_ARGS', f'steps must be a list of 1–{MAX_BATCH} objects.', retry='never')
        if until_text is not None and (not isinstance(until_text, str) or not until_text.strip() or len(until_text) > 240):
            raise DriverError('INVALID_ARGS', 'until_text must be 1–240 characters.', retry='never')
        for index, step in enumerate(steps):
            if step.get('op') not in BATCH_OPS:
                raise DriverError('INVALID_ARGS', f'Step {index}: op must be one of {", ".join(sorted(BATCH_OPS))}.', retry='never')
        for index, step in enumerate(steps):
            if step.get('wait_text') is not None:
                text, timeout = step['wait_text'], step.get('timeout_ms', 5000)
                if step['op'] not in WAITING_OPS:
                    raise DriverError('INVALID_ARGS', f'Step {index}: wait_text applies to {", ".join(sorted(WAITING_OPS))}.', retry='never')
                if not isinstance(text, str) or not text.strip() or len(text) > 240 or type(timeout) is not int or not 100 <= timeout <= 60000:
                    raise DriverError('INVALID_ARGS', f'Step {index}: wait_text must be 1–240 characters and timeout_ms 100–60000.', retry='never')
            if step.get('expect_text') is not None:
                text, timeout = step['expect_text'], step.get('expect_ms', 3000)
                if not isinstance(text, str) or not text.strip() or len(text) > 240 or type(timeout) is not int or not 0 <= timeout <= 30000:
                    raise DriverError('INVALID_ARGS', f'Step {index}: expect_text must be 1–240 characters and expect_ms 0–30000.', retry='never')
        start = self.last_snapshot
        batch_first_step = len(self.agent.history)
        results: list[dict[str, Any]] = []
        stopped = None
        for index, step in enumerate(steps):
            op = step['op']
            if step.get('expect_text') is not None:
                # The step runs only on the screen it was written for: otherwise the batch stops here and returns that screen.
                expected = step['expect_text'].strip()
                on_screen = self.last_snapshot is not None and expected.casefold() in self.agent.redact(self.last_snapshot.screen.text).casefold()
                if not on_screen:
                    try:
                        self.wait(expected, None, max(int(step.get('expect_ms', 3000)), 100), 250)
                        on_screen = True
                    except DriverError as exc:
                        if exc.code != 'TIMEOUT':raise
                if not on_screen:
                    results.append({'index': index, 'op': op, 'ok': False, 'code': 'NOT_EXPECTED_SCREEN', 'message': f'{expected!r} is not on screen; the step was not run.'})
                    stopped = 'expect_text'
                    break
            self._step_wait = (step['wait_text'].strip(), step.get('timeout_ms', 5000)) if op in WAITING_OPS and step.get('wait_text') is not None else None
            try:
                if op == 'tap':reply = self.tap(self._target_ref(step))
                elif op == 'long_press':
                    hold = int(step.get('hold_ms', LONG_PRESS_MS))
                    if step.get('text') is not None:reply = self.long_press(None, str(step['text']), hold)
                    else:reply = self.long_press(self._target_ref(step), None, hold)
                elif op == 'type':reply = self.type(self._target_ref(step), step.get('text'), step.get('credential'), step.get('keep_keyboard') is True)
                elif op == 'clear':reply = self.clear(self._target_ref(step))
                elif op == 'swipe':reply = self.swipe(str(step.get('direction', '')), self._target_ref(step) if (step.get('ref') or step.get('label') or step.get('id')) else None,
                                                      str(step['text']) if step.get('text') is not None else None)
                elif op == 'back':reply = self.back()
                elif op == 'wait':reply = self.wait(step.get('text'), step.get('absent_text'), int(step.get('timeout_ms', 5000)), int(step.get('poll_ms', 250)))
                elif op == 'check':reply = self.check(step.get('check_id', ''), step.get('method', ''), step.get('expected', ''), step.get('state'),
                                                      step.get('required', True), step.get('context_text', ''), int(step.get('timeout_ms', 0)), int(step.get('poll_ms', 250)),
                                                      step.get('near_text', ''), step.get('since', ''), step.get('rules'), step.get('tolerance_s', 2), step.get('case_id', ''))
                elif op == 'find':reply = self.find(step.get('query', ''))
                elif op == 'block':reply = self.block(str(step.get('name', '')), step.get('params'), step.get('shared_params'), str(step.get('account_username', '')), step.get('resume') is True)
                elif op == 'read':reply = self.snapshot()
                else:reply = self.snapshot()
            except DriverError as exc:
                self._step_wait = None
                results.append({'index': index, 'op': op, 'ok': False, 'code': exc.code, 'message': exc.message})
                exc.details = {**exc.details, 'failed_step': index, 'results': results}
                if exc.snapshot is None and self.last_snapshot is not None:exc.snapshot = self._snapshot_data(self.last_snapshot)
                raise
            except (TypeError, ValueError) as exc:
                self._step_wait = None
                results.append({'index': index, 'op': op, 'ok': False, 'code': 'INVALID_ARGS', 'message': str(exc)[:200]})
                raise DriverError('INVALID_ARGS', f'Step {index}: {str(exc)[:200]}', retry='never', details={'failed_step': index, 'results': results}) from None
            summary = {'index': index, 'op': op, 'ok': True}
            self._step_wait = None
            for key in ('step', 'page_changed', 'verdict', 'id', 'matches', 'status', 'replayed', 'resumed_after'):
                if key in reply:summary[key] = reply[key]
            if op == 'check':
                # A described checkpoint: who judged it, what Jev said, and the image to open for a review.
                summary.update({key: reply[key] for key in ('judged_by', 'jev', 'screenshot', 'run_id') if key in reply and reply.get('expected') is not None})
            if op == 'read' and self.last_snapshot is not None:
                # The text of a screen the batch passes through, so the host can judge it afterwards without stopping there.
                text = self.agent.redact(self.last_snapshot.screen.text)
                summary['text'] = text[:READ_LIMIT]
                if len(text) > READ_LIMIT:summary['text_truncated'] = True
                if step.get('label'):summary['label'] = str(step['label'])[:80]
            results.append(summary)
            if until_text and self.last_snapshot is not None and until_text.casefold() in self.agent.redact(self.last_snapshot.screen.text).casefold():
                stopped = 'until_text'
                break
        final = self._reply_snapshot(start, self.last_snapshot) if self.last_snapshot is not None else None
        reply = {'completed': len(results), 'total': len(steps), 'stopped': stopped or ('all_steps' if len(results) == len(steps) else None),
                 'results': results}
        ran = reply['stopped'] in {'all_steps', 'until_text'}
        if save_as is not None:
            if ran:reply.update(self._save_batch_block(save_as, steps[:len(results)], batch_first_step, start, until_text))
            else:reply['save_error'] = 'Not saved: the batch did not run to its end.'
        elif ran:
            seen = self._note_repeated_batch(steps)
            if seen >= 2:reply['suggest_save'] = (f'This batch has run in {seen} sessions on {self.package}. Save it for everyone with '
                                                  'save_as {"name": ..., "ends_on_text": ...}, then replay it with mobile_block.')
        reply['snapshot'] = final
        return reply

    def _check_save_as(self, save_as: Any, steps: list[dict[str, Any]]) -> None:
        bad = lambda message: DriverError('INVALID_ARGS', 'save_as: ' + message, retry='never')
        allowed = {'name', 'description', 'starts_from', 'ends_on', 'ends_on_text', 'params', 'replace'}
        if not isinstance(save_as, dict) or set(save_as) - allowed:
            raise bad('give an object with name and optionally ' + ', '.join(sorted(allowed - {'name'})) + '.')
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', str(save_as.get('name') or '')):
            raise bad('name uses lowercase letters, digits and _, starting with a letter.')
        if self.platform not in {'Android', 'iOS'}:raise bad('setup blocks are saved for Android and iOS apps.')
        if any(step.get('credential') for step in steps):raise bad('a block never types credentials.')
        blocks = [i for i, step in enumerate(steps) if step.get('op') == 'block']
        if blocks and blocks != [0]:raise bad('a replayed block may only be the first step (it becomes the new block\'s `after`).')
        params = save_as.get('params') or {}
        if not isinstance(params, dict) or any(not re.fullmatch(r'[a-z][a-z0-9_]{0,29}', str(k)) or not isinstance(v, str) or not v for k, v in params.items()):
            raise bad('params maps lowercase names to the values typed or tapped in this batch.')

    def _save_batch_block(self, save_as: dict[str, Any], steps: list[dict[str, Any]], first: int, start: Any, until_text: str | None) -> dict[str, Any]:
        """Turn the steps this batch just ran into a setup block and save it in the session's workspace."""
        from . import setup_blocks
        name = save_as['name']
        try:
            existing = setup_blocks.load(self.platform, self.package, name)['revision']
        except (setup_blocks.BlockError, OSError, ValueError, KeyError):
            existing = 0
        if existing and save_as.get('replace') is not True:
            return {'save_error': f'Not saved: {name} already exists (revision {existing}). Pass replace: true to save a new revision.'}
        typed = [str(step['text']) for step in steps if step.get('op') == 'type' and step.get('text')]
        drafted = draft_path(self.agent.history[first:], self.package, typed)
        if drafted['unsupported']:return {'save_error': 'Not saved: ' + '; '.join(drafted['unsupported'])[:400]}
        actions = [a for a in drafted['execution']['actions'] if a['operation'] != 'USE_BLOCK']
        if not actions:return {'save_error': 'Not saved: the batch has no route steps (only checks, reads or a block).'}
        literals = dict(save_as.get('params') or {})
        for number, text in enumerate(typed, 1):  # typed text becomes a param, so the block works with other values
            if text not in literals.values():literals[f'text_{number}'] = text
        actions, _ = setup_blocks.parameterize(actions, literals)
        waits = [str(step.get('wait_text') or '') for step in steps if step.get('wait_text')]
        ends_on_text = str(save_as.get('ends_on_text') or (until_text or '') or (waits[-1] if waits else '')).strip()
        if not ends_on_text:return {'save_error': 'Not saved: give save_as.ends_on_text, a text that is always on the screen the route ends on.'}
        first_text = next((t for t in (self.agent.redact(start.screen.text).split(' · ') if start is not None else []) if t.strip()), '')
        after = str(steps[0].get('name') or '') if steps and steps[0].get('op') == 'block' else ''
        block = {'name': name, 'platform': self.platform, 'package': self.package,
                 'description': str(save_as.get('description') or f'Recorded from a batch in driver session {self.run_id}.')[:500],
                 'starts_from': str(save_as.get('starts_from') or (f'the end of {after}' if after else f'the screen showing {first_text[:60]!r}'))[:200],
                 'ends_on': str(save_as.get('ends_on') or ends_on_text)[:200], 'ends_on_text': ends_on_text, 'after': after,
                 'params': [{'name': k, 'description': '', 'default': v, 'choices': []} for k, v in literals.items()], 'actions': actions}
        try:
            saved = setup_blocks.save(block, existing)
        except (setup_blocks.BlockError, ValueError) as exc:
            return {'save_error': 'Not saved: ' + str(exc)[:400]}
        return {'saved_block': {'name': name, 'revision': saved['revision'], 'actions': len(actions), 'after': after,
                                'params': {k: v for k, v in literals.items()}, 'ends_on_text': ends_on_text,
                                'next': 'Replay it with mobile_block; commit setup-blocks/ so other testers get it.'}}

    def _note_repeated_batch(self, steps: list[dict[str, Any]]) -> int:
        """How many sessions on this app have run the same route steps; counted per workspace."""
        from .scope import current
        route = [{k: step.get(k) for k in ('op', 'label', 'id', 'text', 'direction', 'name', 'wait_text') if step.get(k) is not None}
                 for step in steps if step.get('op') not in {'check', 'read', 'snapshot', 'find', 'wait'}]
        if len(route) < 3 or any(step.get('credential') for step in steps):return 0
        key = hashlib.sha256(json.dumps(route, sort_keys=True).encode()).hexdigest()[:16]
        path = ROOT / 'runner-output' / '.batch-seen' / (re.sub(r'[^A-Za-z0-9_.-]', '_', f'{current() or "default"}-{self.package}') + '.json')
        try:seen = json.loads(path.read_text())
        except (OSError, ValueError):seen = {}
        sessions = set(seen.get(key, [])) | {self.run_id}
        seen[key] = sorted(sessions)[-20:]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(seen))
        except OSError:pass
        return len(sessions)

    def screenshot(self, view: bool = False, reason: str = '') -> tuple[str, bytes]:
        reason = (reason or '').strip()
        if view and not 1 <= len(reason) <= 200:
            raise DriverError('INVALID_ARGS', 'view=true needs a reason of 1-200 characters: what the UI tree cannot tell you.',
                              'Decide from the snapshot in the last reply. Ask for the image only for a visual question.', retry='never')
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        screen, _ = self._keyboard_down_for_evidence(*self._fresh())
        step = len(self.agent.history)
        name = self.agent.screenshot(screen, step)
        if name is None:
            if any(e.focused and e.sensitive for e in screen.elements):
                why, hint = 'a text field has focus and the keyboard could not be confirmed closed (its suggestions can be personal)', 'Move focus off the field (close the sheet or keyboard), then retry.'
            elif self.agent.credential_used:
                why, hint = 'a credential was typed in this session, and this screen shows a text field or an email address', 'Start a new session after signing in to capture screens with text fields.'
            else:
                why, hint = 'it shows a credential prompt or a configured credential', ''
            raise DriverError('SCREENSHOT_WITHHELD', f'This screen is withheld from evidence because {why}.', hint, retry='never')
        self.agent.history.append({'step': step, 'driver': True, 'operation': 'OBSERVE', 'note': 'image viewed by host' if view else 'host screenshot',
                                   **({'reason': self.agent.redact(reason)} if view else {}), 'elapsed_ms': self.agent.elapsed_ms(),
                                   'screen': self.agent.public_screen(screen), 'screenshot': name, 'after_fingerprint': screen.fingerprint})
        self.images_viewed += view
        self.agent._save_partial_trace()
        return name, (self.agent.output / name).read_bytes()


# ----- registry ------------------------------------------------------------------------------------------------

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
    from .scope import using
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


def _brief_check(verdict: dict[str, Any]) -> dict[str, Any]:
    """A check's outcome for the session_end reply. The typed path already lists each check's method and expectation,
    so a satisfied check needs only its id; one that was not satisfied keeps what it expected and why."""
    brief = {'id': verdict.get('id'), 'verdict': verdict.get('verdict')}
    if verdict.get('verdict') != 'satisfied':
        brief.update({key: verdict[key] for key in ('method', 'expected', 'state', 'required', 'reason') if verdict.get(key) not in (None, '')})
    if (verdict.get('attempts') or 1) > 1:brief['attempts'] = verdict['attempts']
    return brief


def _brief_dashboard(value: Any) -> Any:
    """The dashboard save as the host needs it: counts of uploaded files instead of their names, failures in full."""
    if isinstance(value, list):return [_brief_dashboard(item) for item in value]
    if not isinstance(value, dict):return value
    brief = {key: _brief_dashboard(item) for key, item in value.items() if not (key == 'evidence_failures' and not item)}
    if isinstance(value.get('uploaded_evidence'), list):brief['uploaded_evidence'] = len(value['uploaded_evidence'])
    return brief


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
