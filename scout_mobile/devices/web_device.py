"""Web backend: drives a desktop browser through the agent-browser CLI (https://github.com/vercel-labs/agent-browser).

It gives the driver the same device interface Android and iOS have, so driver mode, checks and evidence work unchanged.
The "package" of a Web session is the site's host (example.com); the session opens its start URL. Each session runs in
its own agent-browser session (its own daemon and browser), named by the session's serial, so the device lease is per
browser and Web sessions never contend with phones.

Observation: one `snapshot -c` gives the accessibility tree with refs (@eN) and page text, then one batch reads each
ref's box (and a text field's type, to recognise password fields). Actions act on the agent-browser ref of the element
the driver resolved against a fresh observation, so they never guess coordinates; agent-browser refuses a click on a
hidden, disabled or covered element instead of clicking something else.
"""
from __future__ import annotations
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .device import AndroidDevice, DeviceError, Element, Screen

from ..core.config import ROOT

# The version scripts/setup.sh installs in tooling/agent-browser wins over one on PATH, so every teammate runs the same.
PINNED = ROOT / 'tooling' / 'agent-browser' / 'node_modules' / '.bin' / 'agent-browser'
BINARY = os.getenv('SCOUT_AGENT_BROWSER') or (str(PINNED) if PINNED.exists() else 'agent-browser')
MAX_ELEMENTS = 150
LINE = re.compile(r'^(?P<indent>\s*)- (?P<role>[\w-]+)(?: "(?P<name>(?:[^"\\]|\\.)*)")?(?: \[(?P<attrs>[^\]]*)\])?(?::\s?(?P<value>.*))?$')
TAP_ROLES = frozenset({'button', 'link', 'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'menuitemcheckbox', 'menuitemradio',
                       'option', 'treeitem', 'listbox', 'slider', 'spinbutton', 'gridcell', 'row', 'cell', 'img', 'summary'})
TEXT_ROLES = frozenset({'textbox', 'searchbox'})
CHECKABLE = frozenset({'checkbox', 'radio', 'switch', 'menuitemcheckbox', 'menuitemradio'})
TEXT_NODES = frozenset({'StaticText', 'text', 'heading', 'paragraph'})


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or '').lower()


def same_site(host: str, site: str) -> bool:
    """Whether a page's host belongs to a session's site: the same host, either with or without www., or a subdomain
    (youtube.com redirects to www.youtube.com; m.example.com belongs to example.com). Never a different domain."""
    strip = lambda value: (value or '').lower().rstrip('.').removeprefix('www.')
    host, site = strip(host), strip(site)
    return bool(host and site) and (host == site or host.endswith('.' + site))


def start_url(target: str) -> str:
    """A start URL from what the user gave: a full http(s) URL, or a bare host."""
    target = (target or '').strip()
    if re.match(r'^[a-z][a-z0-9+.-]*://', target, re.I) is None:target = 'https://' + target
    parts = urlsplit(target)
    if parts.scheme not in {'http', 'https'} or not parts.hostname:raise ValueError('A Web target is an http(s) URL or a host name.')
    return target


def case_target(app_id: str) -> tuple[str, str]:
    """(package, start URL) of a saved Web case, whose app_id is its start URL or host."""
    url = start_url(app_id)
    return host_of(url), url


def available() -> bool:
    return shutil.which(BINARY) is not None


class WebDevice(AndroidDevice):
    backend = 'agent-browser'
    platform = 'Web'

    def __init__(self, serial: str, url: str = '', headed: bool | None = None, viewport: tuple[int, int] | None = None):
        super().__init__(serial, 'adb')
        if not available():
            raise DeviceError('agent-browser is not installed. Run scripts/setup.sh (it installs the pinned version and its Chrome).')
        self.session = re.sub(r'[^A-Za-z0-9_-]', '-', serial)[:60]
        self.url = start_url(url) if url else ''
        self.headed = (os.getenv('SCOUT_WEB_HEADED', '') in {'1', 'true', 'yes'}) if headed is None else headed
        self.viewport = viewport
        self._refs: dict[str, str] = {}  # element index -> agent-browser ref
        self._current_url = ''
        self._dialog_open = False
        self._prompt_text = ''  # text typed into an open prompt() dialog, sent when OK is tapped
        self.session_start_ms = 0
        self.settle_budget_seconds = 0.6  # A DOM read does not wait for idle; confirm a changed page has settled.
        self.settle_poll_seconds = 0.15

    # ----- transport -------------------------------------------------------------------------------------------

    def _run(self, *args: str, timeout: float = 30, stdin: str | None = None) -> dict:
        command = [BINARY, '--session', self.session, '--json']
        if self.headed:command.append('--headed')
        try:
            result = subprocess.run([*command, *args], input=stdin, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise DeviceError(f'agent-browser {args[0]} timed out after {timeout:g} s.') from None
        try:reply = json.loads(result.stdout or 'null')
        except json.JSONDecodeError:
            raise DeviceError(f'agent-browser {args[0]} failed: {(result.stderr or result.stdout).strip()[:300]}') from None
        return reply

    def _cli(self, *args: str, timeout: float = 30) -> dict:
        reply = self._run(*args, timeout=timeout)
        if not isinstance(reply, dict) or not reply.get('success'):
            raise DeviceError(f'agent-browser {args[0]}: {(reply or {}).get("error") or "failed"}')
        return reply.get('data') or {}

    def _batch(self, commands: list[list[str]], timeout: float = 30) -> list[dict]:
        if not commands:return []
        reply = self._run('batch', '--omit-command', timeout=timeout, stdin=json.dumps(commands))
        if not isinstance(reply, list):raise DeviceError('agent-browser batch returned no results.')
        return [item.get('result') or {} if item.get('success') else {'error': item.get('error')} for item in reply]

    def command(self, *args: str, timeout: float = 15, check: bool = True):
        raise DeviceError('Shell commands are not available for Web sessions.')

    # ----- lifecycle -------------------------------------------------------------------------------------------

    def close(self) -> None:
        try:subprocess.run([BINARY, '--session', self.session, 'close'], capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):pass

    def installed(self, package: str) -> bool:
        return True

    def launch(self, package: str) -> None:
        started = time.perf_counter()
        if self.viewport:self._cli('set', 'viewport', str(self.viewport[0]), str(self.viewport[1]))
        data = self._cli('open', self.url or start_url(package), timeout=60)
        self._current_url = data.get('url', '')
        try:self._cli('wait', '--load', 'domcontentloaded', timeout=30)
        except DeviceError:pass
        self.session_start_ms = round((time.perf_counter() - started) * 1000)

    def restart_app(self, package: str) -> None:
        self._cli('reload', timeout=60)

    def terminate(self, package: str) -> None:
        self.close()

    def background_app(self, package: str, milliseconds: int) -> None:
        raise DeviceError('Backgrounding is not available for Web sessions.')

    def running(self, package: str) -> bool:
        return True

    def foreground(self) -> str:
        # Any page read hangs while a JavaScript dialog is open (and stalls the daemon): the dialog is on the last page.
        if self._dialog_open:return host_of(self._current_url)
        try:self._current_url = self._cli('get', 'url', timeout=10).get('url', '') or self._current_url
        except DeviceError:pass
        return host_of(self._current_url)

    def permits_foreground(self, foreground: str, screen: Screen) -> bool:
        return False

    @staticmethod
    def has_alert(screen: Screen) -> bool:
        return False

    @staticmethod
    def capture_safe(screen: Screen) -> bool:
        # Chrome cannot capture the page while an alert/confirm/prompt is open; the step's text records the dialog.
        return not any(element.class_name == 'web-dialog' for element in screen.elements)

    def app_logs(self, max_chars: int = 20000) -> str:
        if self._dialog_open:return ''
        try:
            data = self._cli('console', timeout=10)
            lines = [f"[{item.get('type', 'log')}] {item.get('text', '')}" for item in data.get('messages', []) if isinstance(item, dict)]
            return '\n'.join(lines)[-max_chars:]
        except DeviceError:
            return ''

    def device_time(self) -> str:
        return datetime.now().astimezone().replace(microsecond=0).isoformat()

    def device_timezone(self) -> str:
        return (time.tzname[time.daylight] if time.daylight else time.tzname[0])[:60]

    def metadata(self) -> dict[str, str]:
        info = {'package': host_of(self.url), 'start_url': self.url, 'automation_backend': self.backend,
                'session_start_ms': str(self.session_start_ms)}
        try:info['browser'] = subprocess.run([BINARY, '--version'], capture_output=True, text=True, timeout=10).stdout.strip()[:120]
        except (OSError, subprocess.TimeoutExpired):pass
        if self._screen_size:info['screen_size'] = f'{self._screen_size[0]}x{self._screen_size[1]}'
        return info

    def suppress_credential_prompts(self):
        from contextlib import nullcontext
        return nullcontext()

    def suppress_notification_prompt(self, package: str):
        from contextlib import nullcontext
        return nullcontext()

    def screen_recording(self, output: Path):
        from contextlib import nullcontext
        return nullcontext()

    # ----- observation -----------------------------------------------------------------------------------------

    def size(self) -> tuple[int, int]:
        return self._screen_size or (1280, 720)

    def _dialog(self) -> dict | None:
        """The open alert/confirm/prompt, if any. While one is open the page cannot be read at all."""
        try:status = self._cli('dialog', 'status', timeout=10)
        except DeviceError:return None
        return status if status.get('hasDialog') else None

    def _dialog_screen(self, dialog: dict) -> Screen:
        """An open dialog as its own screen: its message, and OK / Cancel controls a tap answers. A prompt also has a
        text field; what is typed there is sent with OK."""
        kind, message = str(dialog.get('type') or 'alert'), str(dialog.get('message') or '')
        width, height = self._screen_size or (1280, 720)
        cx, cy = width // 2, height // 2
        make = lambda index, role, label, rid, ops, x: Element(index=index, role=role, label=label, resource_id=rid, class_name='web-dialog',
                                                               value=self._prompt_text if role == 'textbox' else '', bounds=(x, cy, x + 80, cy + 30),
                                                               operations=ops, sensitive=False)
        elements = []
        if kind == 'prompt':elements.append(make('1', 'textbox', 'Dialog input', 'dialog-input', ('TYPE_TEXT',), cx - 120))
        elements.append(make(str(len(elements) + 1), 'button', 'OK', 'dialog-accept', ('TAP',), cx))
        if kind != 'alert':elements.append(make(str(len(elements) + 1), 'button', 'Cancel', 'dialog-dismiss', ('TAP',), cx + 100))
        self._refs = {e.index: e.resource_id for e in elements}
        text = ' · '.join(item for item in (f'Browser {kind} dialog', message) if item)
        fingerprint = hashlib.sha256(f'dialog\n{kind}\n{message}\n{self._prompt_text}'.encode()).hexdigest()[:16]
        return Screen(xml='', elements=elements, text=text, fingerprint=fingerprint, width=int(width), height=int(height))

    def observe(self, retries: int = 2) -> Screen:
        started = time.perf_counter()
        dialog = self._dialog()
        self._dialog_open = dialog is not None
        if dialog is not None:
            screen = self._dialog_screen(dialog)
            self.last_observation_timings = {'total_ms': round((time.perf_counter() - started) * 1000), 'elements': len(screen.elements)}
            return screen
        self._prompt_text = ''
        last_error = None
        for _ in range(retries + 1):
            try:
                first = self._batch([['snapshot', '-c'], ['get', 'url'], ['eval', 'JSON.stringify([innerWidth, innerHeight])']])
                break
            except DeviceError as exc:
                last_error = exc;time.sleep(.3)
        else:
            raise last_error or DeviceError('The page could not be read.')
        snap, url, viewport = first
        if 'error' in snap:
            # A document being replaced fails the snapshot; the caller's next read sees the new page.
            raise DeviceError(f'The page could not be read: {snap["error"]}')
        self._current_url = url.get('url', self._current_url)
        try:self._screen_size = tuple(json.loads(viewport.get('result', '[]'))[:2]) or None
        except (TypeError, ValueError):pass
        width, height = self._screen_size or (1280, 720)
        tree = snap.get('snapshot', '')
        rows, texts = [], []
        for line in tree.splitlines():
            match = LINE.match(line)
            if not match:continue
            role, name = match['role'], (match['name'] or '').replace('\\"', '"')
            attrs = {}
            for part in (match['attrs'] or '').split(','):
                key, _, value = part.strip().partition('=')
                if key:attrs[key] = value or 'true'
            if role in TEXT_NODES and name:texts.append(name)
            if 'ref' in attrs and len(rows) < MAX_ELEMENTS:rows.append((role, name, attrs, (match['value'] or '').strip()))
        commands = [['get', 'box', '@' + attrs['ref']] for _, _, attrs, _ in rows]
        commands += [['get', 'attr', '@' + attrs['ref'], 'type'] for role, _, attrs, _ in rows if role in TEXT_ROLES]
        commands.append(['eval', "document.activeElement ? (document.activeElement.getAttribute('aria-label') || document.activeElement.getAttribute('placeholder') || document.activeElement.name || '') : ''"])
        extra = self._batch(commands, timeout=45) if rows else []
        boxes, types = extra[:len(rows)], iter(extra[len(rows):-1] if rows else [])
        active = (extra[-1].get('result') if extra else '') or ''
        elements, refs = [], {}
        for number, ((role, name, attrs, value), box) in enumerate(zip(rows, boxes), start=1):
            x, y, w, h = (round(float(box.get(key, 0) or 0)) for key in ('x', 'y', 'width', 'height'))
            enabled = 'disabled' not in attrs
            password = role in TEXT_ROLES and str(next(types, {}).get('value') or '') == 'password'
            # A combobox is usually a text input with suggestions (search boxes); fill refuses one that is a <select>.
            operations = ('TYPE_TEXT',) if role in TEXT_ROLES else ('TAP', 'TYPE_TEXT') if role == 'combobox' else ('TAP',) if role in TAP_ROLES else ()
            if not enabled:operations = ()
            checkable = role in CHECKABLE or 'checked' in attrs
            index = str(number)
            refs[index] = attrs['ref']
            elements.append(Element(index=index, role='textbox' if role in TEXT_ROLES else role, label=name, resource_id=attrs.get('id', ''),
                                    class_name=role, value='' if password else value, bounds=(x, y, x + w, y + h), operations=operations,
                                    sensitive=password, password=password, focused=bool(active) and role in TEXT_ROLES and active == name,
                                    checked=attrs.get('checked') == 'true', checkable=checkable, enabled=enabled))
        self._refs = refs
        labels = [e.label for e in elements if e.label and e.role not in TEXT_NODES]
        text = ' · '.join(dict.fromkeys(item for item in [*texts, *labels] if item))
        fingerprint = hashlib.sha256((self._current_url + '\n' + tree).encode()).hexdigest()[:16]
        self.last_observation_timings = {'total_ms': round((time.perf_counter() - started) * 1000), 'elements': len(elements)}
        return Screen(xml=tree, elements=elements, text=text, fingerprint=fingerprint, width=int(width), height=int(height))

    def screenshot(self, path: Path) -> None:
        self._cli('screenshot', str(path), timeout=30)

    # ----- actions ---------------------------------------------------------------------------------------------

    def _ref(self, element: Element) -> str:
        ref = self._refs.get(element.index)
        if element.class_name == 'web-dialog':raise DeviceError('Answer the dialog first: tap OK or Cancel.')
        if not ref:raise DeviceError('That element is not on the page any more; take a new snapshot.')
        return '@' + ref

    def tap(self, element: Element, screen: Screen | None = None) -> None:
        if element.class_name == 'web-dialog':
            if element.resource_id == 'dialog-accept':
                self._cli('dialog', 'accept', *(('--', self._prompt_text) if self._prompt_text else ()))
            elif element.resource_id == 'dialog-dismiss':
                self._cli('dialog', 'dismiss')
            self._prompt_text = ''
            return
        if element.index in self._refs:self._cli('click', self._ref(element))
        else:self._press(*element.center, 60)

    def _press(self, x: int, y: int, hold_ms: int) -> None:
        self._cli('mouse', 'move', str(x), str(y))
        self._cli('mouse', 'down')
        time.sleep(hold_ms / 1000)
        self._cli('mouse', 'up')

    def long_press(self, element: Element, screen: Screen | None, hold_ms: int) -> None:
        if element.index in self._refs:self._cli('scrollintoview', self._ref(element))
        self._press(*element.center, hold_ms)

    def type_text(self, element: Element, value: str) -> None:
        if not value or len(value) > 200:raise DeviceError('Input text must be 1–200 characters.')
        if element.class_name == 'web-dialog':
            self._prompt_text = value
            return
        self._cli('fill', self._ref(element), '--', value)

    def clear_text(self, element: Element) -> str:
        self._cli('fill', self._ref(element), '--', '')
        return 'agent-browser'

    def press_enter(self) -> None:
        self._cli('press', 'Enter')

    def hide_keyboard(self, field: Element | None = None) -> None:
        """A desktop browser has no on-screen keyboard."""

    def back(self) -> None:
        try:self._cli('back', timeout=30)
        except DeviceError as exc:
            # Back unloads the page agent-browser was reading; the navigation itself went through.
            if 'navigated or closed' not in str(exc):raise

    def swipe(self, direction: str, width: int, height: int) -> None:
        self._cli('scroll', {'up': 'down', 'down': 'up', 'left': 'right', 'right': 'left'}[direction], str(int(height * .6)))

    def swipe_coordinates(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        """A finger swipe up scrolls the content down: wheel by the opposite of the finger's travel, at the start point."""
        self._cli('mouse', 'move', str(x1), str(y1))
        self._cli('mouse', 'wheel', str(y1 - y2), str(x1 - x2))

    def drag_coordinates(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int, hold_ms: int) -> None:
        self._cli('mouse', 'move', str(x1), str(y1))
        self._cli('mouse', 'down')
        time.sleep(hold_ms / 1000)
        self._cli('mouse', 'move', str(x2), str(y2), '--duration', str(max(50, duration_ms)))
        self._cli('mouse', 'up')
