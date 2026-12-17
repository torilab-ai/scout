"""Device actions of a driver session: tap, type, swipe, back, wait, find."""
from __future__ import annotations

import time
from typing import Any
from ..devices.device import INPUT_LIMIT, TOUCH_MARGIN, DeviceError, Element, Screen, TargetCovered, clear_press_point, point_element, scroll_areas, text_rects
from ..runner.execution_runtime import ExecutionBlocked, check_text_entry
from ..judge.model import is_credential_field
from ..contracts.safety import PRIVATE_CODE_FIELD
from .common import DriverError, FOCUS_SETTLE_SECONDS, LONG_PRESS_MS, LONG_PRESS_RANGE


class ActionsMixin:
    """Device actions of a driver session: tap, type, swipe, back, wait, find. Mixed into DriverSession (session.py)."""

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
