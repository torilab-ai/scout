"""Appium Android backend; ADB remains the diagnostics transport.

Sessions are lazy, preserve app data, and use native context only. No command
falls back silently to ADB when Appium fails. The shared parser normalizes
UiAutomator2 XML into the same observed controls as the existing runner.
"""
from __future__ import annotations
from ..core.config import getenv

import atexit
import threading
import time
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

from .device import INPUT_LIMIT, AndroidDevice, DeviceError, Element, Screen, tap_point

# UiAutomator2 waits up to this long for the app to go idle before every command (SCOUT_APPIUM_IDLE_TIMEOUT_MS
# overrides it). Reads during an animation are slow either way (about 500 ms on a Galaxy S22), and an app that never
# goes idle paid the whole wait on every read, so Scout confirms the screen has settled itself (settle_budget_seconds).
# On the Twomi comment sheet a tap's wait went from 1178 ms (1000 ms idle, first changed read) to 1089 ms, with
# the settled screen returned in 8 of 8 transitions.
DEFAULT_IDLE_TIMEOUT_MS = 0


# A suite runs its cases one after another, each with its own runner. Creating a UiAutomator2 session took 2.4 s of
# every case's start on a Galaxy S22, so a runner that knows another case follows parks its session here instead of
# quitting it, and the next runner for the same device and server takes it over. A parked session nobody claims is
# quit after PARK_SECONDS, and at exit; a claimed one is checked with one cheap command before it is used.
PARK_SECONDS = 60.0
_PARKED: dict[tuple, tuple[object, float]] = {}
_PARK_LOCK = threading.Lock()


def _quit(driver) -> None:
    try:
        driver.quit()
    except Exception:
        pass  # The server also ends idle sessions (newCommandTimeout).


def _expire_parked(key: tuple, parked_at: float) -> None:
    with _PARK_LOCK:
        entry = _PARKED.get(key)
        if entry is None or entry[1] != parked_at:
            return
        del _PARKED[key]
    _quit(entry[0])


def release_parked(serial: str | None = None) -> None:
    """Quit parked sessions (for one device, or all). Suites call this when their last case ends."""
    with _PARK_LOCK:
        keys = [key for key in _PARKED if serial is None or key[0] == serial]
        drivers = [_PARKED.pop(key)[0] for key in keys]
    for driver in drivers:
        _quit(driver)


atexit.register(release_parked)


class AppiumAndroidDevice(AndroidDevice):
    backend = 'appium'
    # UiAutomator2 reads do not wait for idle by default (DEFAULT_IDLE_TIMEOUT_MS), so confirm a changed screen
    # has stopped changing before returning it.
    settle_budget_seconds = 1.0

    def __init__(self, serial: str, adb: str = 'adb', server_url: str = 'http://127.0.0.1:4723', idle_timeout_ms: int | None = None):
        super().__init__(serial, adb)
        url = urlparse(server_url)
        if url.scheme != 'http' or url.hostname not in {'localhost', '127.0.0.1', '::1'} or url.username or url.password or url.query or url.fragment:
            raise ValueError('The Appium trial requires a local HTTP server URL without credentials.')
        self.server_url = server_url.rstrip('/')
        configured = getenv('SCOUT_APPIUM_IDLE_TIMEOUT_MS', '')
        self.idle_timeout_ms = idle_timeout_ms if idle_timeout_ms is not None else int(configured) if configured else DEFAULT_IDLE_TIMEOUT_MS
        if self.idle_timeout_ms is not None and (type(self.idle_timeout_ms) is not int or not 0 <= self.idle_timeout_ms <= 10000):
            raise ValueError('Appium idle timeout must be 0–10000 milliseconds.')
        if self.idle_timeout_ms >= 1000:
            # UiAutomator2's own idle wait already settles the screen; confirming again only added a read
            # (1504 ms against 1178 ms per tap with a 1000 ms idle wait). Keep the earlier first-change behaviour.
            self.settle_budget_seconds = 0.0
        self._driver = None
        self.session_start_ms = 0
        self.session_reused = False
        # Set by a suite runner when another case will follow on this device: close() then parks the session.
        self.park_on_close = False
        self._system_bars: list[tuple[int, int, int, int]] | None = None

    @property
    def driver(self):
        if self._driver is None:
            try:
                from appium import webdriver
                from appium.options.android import UiAutomator2Options
            except ImportError:
                raise DeviceError('Install the project dependencies: uv sync') from None
            from .appium_runtime import ensure_appium
            started = time.perf_counter()
            parked = self._claim_parked()
            if parked is not None:
                self._driver = parked
                self.session_reused = True
                self.session_start_ms = round((time.perf_counter() - started) * 1000)
                return self._driver
            ensure_appium(self.server_url)
            options = UiAutomator2Options().load_capabilities({
                'platformName': 'Android', 'appium:automationName': 'UiAutomator2',
                'appium:udid': self.serial, 'appium:noReset': True,
                'appium:fullReset': False, 'appium:autoLaunch': False,
                'appium:newCommandTimeout': 1800,
                'appium:printPageSourceOnFindFailure': False,
            })
            if self.idle_timeout_ms is not None:
                options.set_capability('appium:settings[waitForIdleTimeout]', self.idle_timeout_ms)
            started = time.perf_counter()
            try:
                self._driver = webdriver.Remote(self.server_url, options=options)
                self._driver.implicitly_wait(0)
            except Exception as exc:
                self.close()
                # Driver messages can include page source or typed credentials.
                raise DeviceError(f'Appium session could not start ({type(exc).__name__}). Check the local server and UiAutomator2 doctor.') from None
            self.session_start_ms = round((time.perf_counter() - started) * 1000)
        return self._driver

    def _call(self, action):
        try:
            return action(self.driver)
        except DeviceError:
            raise
        except Exception as exc:
            raise DeviceError(f'Appium command failed ({type(exc).__name__}); no ADB fallback was attempted.') from None

    def _park_key(self) -> tuple:
        return (self.serial, self.server_url, self.idle_timeout_ms)

    def _claim_parked(self):
        with _PARK_LOCK:
            entry = _PARKED.pop(self._park_key(), None)
        if entry is None:
            return None
        driver, parked_at = entry
        if time.monotonic() - parked_at > PARK_SECONDS:
            _quit(driver)
            return None
        try:
            # One cheap command proves the session is still alive (another controller may have replaced it).
            driver.current_package
            driver.implicitly_wait(0)
        except Exception:
            _quit(driver)
            return None
        return driver

    def close(self) -> None:
        driver, self._driver = self._driver, None
        if driver is None:
            return
        if self.park_on_close:
            parked_at = time.monotonic()
            with _PARK_LOCK:
                previous = _PARKED.pop(self._park_key(), None)
                _PARKED[self._park_key()] = (driver, parked_at)
            if previous is not None:
                _quit(previous[0])
            timer = threading.Timer(PARK_SECONDS, _expire_parked, (self._park_key(), parked_at))
            timer.daemon = True
            timer.start()
            return
        _quit(driver)  # Preserve the original outcome; server also has an idle timeout.

    def launch(self, package: str) -> None:
        self._call(lambda driver: driver.activate_app(package))

    def foreground(self) -> str:
        return self._call(lambda driver: driver.current_package)

    def size(self) -> tuple[int, int]:
        started = time.perf_counter()
        if self._screen_size is None or time.monotonic() - self._screen_size_read_at >= self.screen_size_cache_seconds:
            size = self._call(lambda driver: driver.get_window_size())
            self._screen_size = (int(size['width']), int(size['height']))
            self._screen_size_read_at = time.monotonic()
        self.last_size_lookup_ms = round((time.perf_counter() - started) * 1000)
        return self._screen_size

    def observe(self, retries: int = 2) -> Screen:
        started = time.perf_counter()
        raw = self._call(lambda driver: driver.page_source)
        source_ms = round((time.perf_counter() - started) * 1000)
        try:
            root = ET.fromstring(raw)
            for node in root.iter():
                if node is not root:
                    node.set('class', node.get('class', node.tag))
                    node.tag = 'node'
            normalized = ET.tostring(root, encoding='unicode')
            screen = self._parse(root, normalized)
        except (ET.ParseError, TypeError, ValueError):
            raise DeviceError('Appium returned an invalid Android hierarchy.') from None
        self.last_observation_timings = {'page_source_ms': source_ms, 'screen_size_lookup_ms': self.last_size_lookup_ms, 'total_ms': round((time.perf_counter() - started) * 1000)}
        return screen

    def screenshot(self, path: Path) -> None:
        """Capture with ADB `screencap -p`; Appium's screenshot is the fallback.

        On a Galaxy S22 over USB, Appium's screenshot took about 1.1 s and holds UiAutomator2, which runs one command
        at a time, so a tree read queued behind it waited for it. `screencap -p` took about 0.28 s for the same screen
        and does not touch UiAutomator2, so it can run beside the next reads. (A raw frame encoded on the host was
        slower: 10 MB over USB took 0.6–0.9 s.)
        """
        started = time.perf_counter()
        data, source = None, 'adb'
        if self.platform == 'Android':
            try:
                result = self.command('exec-out', 'screencap', '-p', timeout=15, check=False)
                if not result.returncode and result.stdout.startswith(b'\x89PNG'):
                    data = result.stdout
            except (DeviceError, OSError, subprocess.SubprocessError):
                data = None
        if data is None:
            data, source = self._call(lambda driver: driver.get_screenshot_as_png()), 'appium'
        if not data.startswith(b'\x89PNG'):
            raise DeviceError('Appium screenshot was not a PNG.')
        path.write_bytes(data)
        self.last_screenshot_timings = {'total_ms': round((time.perf_counter() - started) * 1000), 'source': source}

    def _element(self, element: Element):
        # Match a fresh native element by observed attributes and bounds. A
        # missing or duplicate match is an error rather than a guessed target.
        def literal(value):
            if "'" not in value:return "'" + value + "'"
            if '"' not in value:return '"' + value + '"'
            return 'concat(' + ', "\'", '.join("'" + part + "'" for part in value.split("'")) + ')'
        left, top, right, bottom = element.bounds
        bounds = f'[{left},{top}][{right},{bottom}]'
        predicates = [f'@class={literal(element.class_name)}', f'@bounds={literal(bounds)}']
        predicates.append("(@clickable='true' or @checkable='true' or @editable='true' or contains(@class,'EditText') or contains(@class,'AutoCompleteTextView'))")
        if element.resource_id:predicates.append(f'@resource-id={literal(element.resource_id)}')
        query = '//*[' + ' and '.join(predicates) + ']'
        # One snapshot lookup avoids stale candidates during multiple rect calls. A screen still settling (a sheet
        # sliding in, a row scrolling) can briefly have no match, so look again for up to about a second.
        for attempt in range(4):
            matches = self._call(lambda driver: driver.find_elements('xpath', query))
            if matches:
                break
            if attempt < 3:
                time.sleep(.3)
        if len(matches) != 1:
            raise DeviceError('The observed Appium target is missing or ambiguous; re-observe before acting.')
        return matches[0]

    def system_bars(self) -> list[tuple[int, int, int, int]]:
        """Visible status/navigation bar rectangles; edge-to-edge apps draw content underneath them.

        Taken from the window manager's visible insets (what the bars really occupy). Appium's getSystemBars
        reports the bar *windows*, and on large screens the taskbar window is far taller than its inset
        (e.g. 339 px for a 64 px navigation bar), which would mark controls above it as covered.
        """
        if self._system_bars is None:
            insets = self._inset_bars()
            if insets:
                self._system_bars = insets
                return self._system_bars
            try:
                bars = self._call(lambda driver: driver.execute_script('mobile: getSystemBars')) or {}
                self._system_bars = [(int(bar['x']), int(bar['y']), int(bar['x']) + int(bar['width']), int(bar['y']) + int(bar['height']))
                                     for bar in (bars.get('statusBar'), bars.get('navigationBar'))
                                     if isinstance(bar, dict) and bar.get('visible') and int(bar.get('height', 0)) > 0]
            except (DeviceError, KeyError, TypeError, ValueError):
                self._system_bars = []
        return self._system_bars

    _INSET = re.compile(r'InsetsSource id=\S+ type=(statusBars|navigationBars) frame=\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\] visible=true')

    def _inset_bars(self) -> list[tuple[int, int, int, int]]:
        """Visible status/navigation bar insets from `dumpsys window`; [] when unavailable."""
        try:
            result = self.command('shell', 'dumpsys', 'window', timeout=10, check=False)
        except (DeviceError, OSError, subprocess.SubprocessError):
            return []
        if getattr(result, 'returncode', 1):
            return []
        text = result.stdout.decode(errors='replace') if isinstance(result.stdout, bytes) else str(result.stdout or '')
        bars: list[tuple[int, int, int, int]] = []
        for match in self._INSET.finditer(text):
            rect = tuple(int(value) for value in match.groups()[1:])
            if rect[2] > rect[0] and rect[3] > rect[1] and rect not in bars:
                bars.append(rect)
        return bars

    def tap(self, element: Element, screen: Screen | None = None) -> None:
        """Tap the control with one native click at the point a tap would reach.

        With the screen just read (the runner and driver mode re-observe before every tap), the control's bounds are
        current, so finding it again by XPath only added a second hierarchy dump (about 200 ms on a Galaxy S22)
        before the click. UiAutomator's element click is itself a click at the element's visible centre, so a
        coordinate click on the observed bounds is the same touch. Without a screen, the XPath lookup still
        confirms the observed control is there before it is clicked.
        """
        if screen is None:
            target = self._element(element)
            self._call(lambda _: target.click())
            return
        # Uncovered controls keep their centre; a covered centre (floating bar, system navigation) moves to a free point.
        self._click_at(*tap_point(element, screen, self.system_bars()))

    def _press_point(self, element: Element, screen: Screen | None) -> tuple[int, int]:
        return tap_point(element, screen, self.system_bars()) if screen is not None else element.center

    def long_press(self, element: Element, screen: Screen | None, hold_ms: int) -> None:
        """Press and hold one point (context menus, long-press actions) with UiAutomator2's native long click.

        A W3C pointer sequence with a pause reached a Compose comment row as a plain tap on a Galaxy S22 (it opened
        the author's profile instead of the comment's actions); the native gesture holds as a finger does.
        """
        x, y = self._press_point(element, screen)
        self._call(lambda driver: driver.execute_script('mobile: longClickGesture', {'x': int(x), 'y': int(y), 'duration': int(hold_ms)}))

    def _click_at(self, x: int, y: int) -> None:
        # One UiAutomator2 click gesture: about 40 ms, against about 105 ms for an equivalent W3C pointer sequence.
        self._call(lambda driver: driver.execute_script('mobile: clickGesture', {'x': int(x), 'y': int(y)}))

    def type_text(self, element: Element, value: str) -> None:
        if not value or len(value) > INPUT_LIMIT:
            raise DeviceError(f'Input text must be 1–{INPUT_LIMIT} characters.')
        if element.value and self._shows_hint(element):
            # The observed value is the field's placeholder: the field is empty and clearing could never remove it.
            self.last_text_entry = {'clear': 'hint only'}
        elif element.value:
            # The hint was just ruled out; clear_text() would look the field up again to ask the same question.
            self.last_text_entry = {'clear': self._clear_value(element)}
            # Clearing can move or relabel the field, so act on what is on screen now.
            boxes = [item for item in self.observe().elements if item.role == 'textbox']
            element = boxes[0] if len(boxes) == 1 else element
        else:
            self.last_text_entry = {'clear': 'not needed'}
        try:
            target = self._element(element)
        except DeviceError:
            # Focusing a field can resize it or scroll it above the keyboard, so its observed bounds go stale. Use the
            # focused field (or the only one) on the screen now; anything less certain stays an error.
            boxes = [item for item in self.observe().elements if item.role == 'textbox']
            focused = [item for item in boxes if item.focused]
            moved = focused[0] if len(focused) == 1 else boxes[0] if len(boxes) == 1 else None
            if moved is None or moved.class_name != element.class_name:
                raise
            element, target = moved, self._element(moved)
        self._call(lambda _: target.send_keys(value))
        if element.password or not value.strip():
            # Spaces alone may show as an empty field or its hint, so the screen cannot confirm them.
            return
        deadline = time.monotonic() + 5
        wanted = value.strip()
        while True:
            screen = self.observe()
            boxes = [item for item in screen.elements if item.role == 'textbox']
            if any(item.value == wanted for item in boxes):  # Observed values are trimmed.
                return
            # A field with a length limit keeps only the start of a longer value: that is the field working, and the
            # length it kept is recorded for the case's checks (a 300-character limit test types more than 300).
            cut = [item for item in boxes if item.value and len(item.value) < len(wanted) and wanted.startswith(item.value)]
            if cut and len(cut[0].value) >= 20:
                self.last_text_entry = {**(self.last_text_entry or {}), 'kept_characters': len(cut[0].value), 'typed_characters': len(wanted)}
                return
            held = None
            if not boxes:
                # A tip bubble or the keyboard can cover the field, dropping it from the visible tree, and the field
                # may be redrawn as a new element. Read every text field the app has, covered or not.
                held = self._covered_field_text(target, wanted)
                if held == wanted or (held and len(held) < len(wanted) and wanted.startswith(held) and len(held) >= 20):
                    return
            # Some fields show their text in a separate view once typed (Compose draws it outside the EditText).
            shown = ' '.join(screen.text.split())
            if wanted in shown or (len(wanted) > 200 and wanted[:200] in shown):
                return
            if time.monotonic() >= deadline:
                # Lengths and kinds only: an error must not repeat what was typed.
                seen = f'the field held {[len(item.value) for item in boxes]}' if boxes else (
                    f'no text field was on screen and the app\'s text fields held {len(held) if held else 0} characters')
                raise DeviceError(f'Appium text entry did not settle to the requested {len(wanted)} characters; {seen}.')
            time.sleep(.2)

    def _covered_field_text(self, target, wanted: str) -> str | None:
        """The text of the field that took the entry, read from the field itself rather than the visible tree: the one
        just typed into, else any text field holding the typed value (or the start a length limit kept)."""
        texts = []
        try:
            texts.append(self._call(lambda _: target.get_attribute('text')))
        except DeviceError:
            pass
        try:
            fields = self._call(lambda driver: driver.find_elements('xpath', '//android.widget.EditText'))
            for field in fields[:10]:
                try:
                    texts.append(self._call(lambda _: field.get_attribute('text')))
                except DeviceError:
                    continue
        except DeviceError:
            pass
        held = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
        return next((t for t in held if t == wanted), next((t for t in held if wanted.startswith(t)), held[0] if held else None))

    def _shows_hint(self, element: Element) -> bool:
        """True when the field's reported text is only its hint. Page source has no hint, so ask the element."""
        try:
            target = self._element(element)
            hint = self._call(lambda _: target.get_attribute('hint'))
            return bool(hint) and hint == self._call(lambda _: target.get_attribute('text'))
        except Exception:
            return False  # Best effort: an unreadable hint means the observed value is treated as real text.

    def clear_text(self, element: Element) -> str:
        """Compose fields can silently ignore a driver clear, so confirm it and finish with key events if needed."""
        if element.value and self._shows_hint(element):
            return 'hint only'
        return self._clear_value(element)

    def _clear_value(self, element: Element) -> str:
        for _ in range(2):
            target = self._element(element)
            self._call(lambda _: target.clear())
            deadline = time.monotonic() + 1.5
            while True:
                if not self._field_holds(element.value):
                    return 'appium'
                if time.monotonic() >= deadline:
                    break
                time.sleep(.2)
        self.tap(element)
        self._clear_focused_field(len(element.value) + 4)
        time.sleep(.3)
        if self._field_holds(element.value):
            raise DeviceError('The text field kept its previous text after clearing; nothing was typed.')
        return 'adb'

    def _field_holds(self, value: str) -> bool:
        return any(item.role == 'textbox' and item.value == value for item in self.observe().elements)

    def press_enter(self) -> None:
        self._call(lambda driver: driver.press_keycode(66))

    def swipe_coordinates(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        self._call(lambda driver: driver.swipe(x1, y1, x2, y2, duration_ms))

    def _pointer_sequence(self, actions: list[dict]) -> None:
        from selenium.webdriver.remote.command import Command
        self._call(lambda driver: driver.execute(Command.W3C_ACTIONS, {'actions': [{'type': 'pointer', 'id': 'scout-touch', 'parameters': {'pointerType': 'touch'}, 'actions': actions}]}))

    def drag_coordinates(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int, hold_ms: int) -> None:
        self._pointer_sequence([{'type':'pointerMove','duration':0,'x':x1,'y':y1,'origin':'viewport'}, {'type':'pointerDown','button':0}, {'type':'pause','duration':hold_ms}, {'type':'pointerMove','duration':duration_ms,'x':x2,'y':y2,'origin':'viewport'}, {'type':'pointerUp','button':0}])

    def tap_burst(self, element: Element, count: int, interval_ms: int) -> dict:
        # All taps are one native sequence; host/model turns cannot stretch the interval.
        if not 2 <= count <= 5 or not 50 <= interval_ms <= 1000:
            raise DeviceError('Invalid bounded tap burst.')
        x,y=element.center
        actions=[{'type':'pointerMove','duration':0,'x':x,'y':y,'origin':'viewport'}]
        for index in range(count):
            if index:actions.append({'type':'pause','duration':interval_ms})
            actions.extend([{'type':'pointerDown','button':0},{'type':'pointerUp','button':0}])
        start=time.monotonic_ns();self._pointer_sequence(actions);end=time.monotonic_ns()
        return {'count':count,'interval_ms':interval_ms,'requested_offsets_ms':[i*interval_ms for i in range(count)],'dispatch_duration_ms':round((end-start)/1_000_000),'timing_source':'native_requested_offsets','delivery_timestamps_verified':False}

    def background_app(self, package: str, milliseconds: int) -> None:
        # Appium sends the app to the background and restores it after the given time (Android: Home, then resume).
        self._call(lambda driver: driver.background_app(milliseconds / 1000))
        if self.foreground() != package:
            self.launch(package)

    def back(self) -> None:
        self._call(lambda driver: driver.back())
