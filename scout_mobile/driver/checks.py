"""Checks of a driver session: Scout's verdicts, Jev's image pass and the assistant's review."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any
from ..judge.checkpoints import CONTROL_STATES, STATES_TEXT, control_state
from ..devices.device import Screen
from ..judge import image_judge
from ..contracts.validation import compile_pattern, text_matches
from .common import CHECK_ID, CHECK_METHODS, DriverError, KEYBOARD_SETTLE_SECONDS, MAX_CHECKS, NEAR_WINDOW, parse_time_rules, time_label


class ChecksMixin:
    """Checks of a driver session: Scout's verdicts, Jev's image pass and the assistant's review. Mixed into DriverSession (session.py)."""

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
