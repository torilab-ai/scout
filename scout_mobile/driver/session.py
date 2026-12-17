"""The driver session: start, close, refs, guards, dispatch and drafts; its actions, checks and batches come from mixins."""
from __future__ import annotations

import json
import re
import secrets
import time
from datetime import datetime
from threading import RLock
from typing import Any
from ..runner.agent import Agent, RunConfig
from ..core.config import ROOT, getenv, named_account
from ..devices.device import DeviceError, Element, Screen, TargetCovered
from ..runner.execution_runtime import ExecutionBlocked
from ..contracts.safety import CONSENT_GATE, CONSENT_WORD, CREDENTIAL_MANAGER, GUARD_TEXT, SWIPE_INSTRUCTION, known_credential_prompt, STORE_PACKAGE, money_refusal, store_payment_sheet, store_refusal, test_payment
from ..contracts.skill_import import draft_path
from ..contracts.validation import validate_prompt_account
from .common import ACCOUNT_NAME, ALLOW_PERMISSION, CLOCK_REUSE_SECONDS, DENY_LABEL, DISMISS_LABEL, DriverError, MAX_ACTIONS, MAX_COVERED, MAX_SNAPSHOTS, NEVER_ALLOWED, PACKAGE, PAYWALL_ACTION, PAYWALL_CONTEXT, PAYWALL_CTA, PERMISSION_CONTROLLERS, REF, REPLY_DETAILS, SETTLE_SECONDS, SYSTEM_UI, Snapshot, TEXT_LIMIT, _brief_check, identity
from .web_actions import WebSessionMixin
from .actions import ActionsMixin
from .checks import ChecksMixin
from .batch import BatchMixin


class DriverSession(ActionsMixin, ChecksMixin, BatchMixin, WebSessionMixin):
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
            from ..devices.web_device import host_of, start_url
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
            from ..devices.web_device import same_site
            return same_site(foreground, self.package)
        return foreground == self.package

    def _in_app(self, foreground: str, screen: Screen) -> bool:
        # Android reports the app as foreground while the lock screen or notification shade covers it; their controls
        # carry System UI resource IDs. Never treat that as the app: its PIN field would accept a credential.
        if self.platform == 'Android' and any(e.resource_id.startswith(SYSTEM_UI) for e in screen.elements):return False
        if self.platform == 'Web':
            from ..devices.web_device import same_site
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
