"""Driver-mode building blocks: limits, errors, snapshots, time labels and block replay state."""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from ..runner.agent import Agent
from ..core.config import ROOT
from ..devices.device import Element, Screen
from ..runner.execution_runtime import Protocol, stop_reason
from ..contracts.safety import CREDENTIAL_MANAGER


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
    from ..core.scope import current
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
            from ..runner.execution_runtime import ObservationIncomplete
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
