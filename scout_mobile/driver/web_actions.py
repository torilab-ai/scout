"""Web-only driver abilities: the agent-browser features a website test needs, behind Scout's guards and evidence.

Mixed into DriverSession. Three groups:
  web_act      changes the page (navigate, keys, hover, select, upload, drag, dialogs, tabs, frames, eval). Each runs
               through the same path as mobile_tap: fresh observation, strict ref resolution, the locked guards, one
               recorded step with a screenshot, and the new snapshot in the reply.
  web_inspect  reads without changing anything (console, errors, network log, cookies, storage, tabs, vitals, an
               accessibility audit, a snapshot diff, element properties). Output is redacted and bounded.
  web_browser  sets up the browser (viewport, device, geolocation, offline, headers, color scheme, cookies, storage,
               network mocks, HAR, saved state, video, trace, PDF, visual diff). Files are written inside the run
               folder; saved states live in runner-output/web-states.

Left out on purpose: agent-browser's auth vault and `set credentials` (credentials stay in Scout's local provider and
mobile_type credential=), plugins, saved flows, WebMCP, the clipboard, CDP attach, DevTools and streaming: each either
handles secrets or lets actions bypass these guards.
"""
from __future__ import annotations
import json
import re
from pathlib import Path
from typing import Any

from ..core.config import ROOT
from ..devices.device import DeviceError, Element
from ..devices.web_device import host_of, same_site

KEY = re.compile(r'^(?:(?:Control|Alt|Shift|Meta)\+){0,3}(?:[A-Za-z0-9]|F(?:[1-9]|1[0-2])|Enter|Tab|Escape|Backspace|Delete|Space|'
                 r'Arrow(?:Up|Down|Left|Right)|Home|End|PageUp|PageDown|Insert)$')
TAB = re.compile(r'^(?:t[1-9]\d{0,3}|[A-Za-z][A-Za-z0-9_-]{0,30})$')
FILE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$')
STATES = ROOT / 'runner-output' / 'web-states'
OUTPUT_LIMIT = 8000
ACT = frozenset({'navigate', 'reload', 'forward', 'pushstate', 'press_key', 'hover', 'focus', 'select', 'upload', 'drag',
                 'scroll_into_view', 'dblclick', 'dialog_accept', 'dialog_dismiss', 'tab_new', 'tab_switch', 'tab_close',
                 'frame', 'frame_main', 'wait_url', 'wait_load'})
INSPECT = frozenset({'console', 'errors', 'network_requests', 'network_request', 'cookies', 'storage_local', 'storage_session',
                     'tabs', 'dialog', 'title', 'url', 'vitals', 'a11y', 'diff_snapshot', 'html', 'text', 'value', 'attr',
                     'styles', 'box', 'count', 'visible', 'enabled', 'checked'})
BROWSER = frozenset({'viewport', 'device', 'geolocation', 'offline', 'headers', 'color_scheme', 'reduced_motion',
                     'cookie_set', 'cookies_clear', 'storage_set', 'storage_clear', 'route', 'unroute', 'har_start',
                     'har_stop', 'state_save', 'state_load', 'states', 'record_start', 'record_stop', 'trace_start',
                     'trace_stop', 'pdf', 'screenshot_diff', 'console_clear', 'errors_clear', 'network_clear'})


def _error(*args, **kwargs):
    from . import DriverError
    return DriverError(*args, **kwargs)


class WebSessionMixin:
    """Needs the DriverSession attributes: platform, package, allowed_packages, device, agent, snapshots."""

    # ----- shared --------------------------------------------------------------------------------------------------

    def _web_only(self) -> None:
        if self.platform != 'Web':
            raise _error('UNSUPPORTED_ACTION', 'This tool works only in a Web session (mobile_session_start platform="Web").', retry='never')
        if self.ended is not None:raise _error('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        # One agent-browser daemon serves the session: let the previous step's screenshot finish before the next call.
        self.agent.flush_screenshots(raise_errors=False)

    def _no_dialog(self, allowed: bool = False) -> None:
        """While an alert/confirm/prompt is open the page cannot be read or driven; only answering it works."""
        if allowed:return
        if self.device._dialog() is not None:
            self.device._dialog_open = True
            raise _error('DIALOG_OPEN', 'A browser dialog is open and blocks the page.',
                         'Take a snapshot and tap its OK or Cancel (or web_act dialog_accept / dialog_dismiss).', retry='safe')

    def _cli(self, *args: str, timeout: float = 30) -> dict[str, Any]:
        try:return self.device._cli(*args, timeout=timeout)
        except DeviceError as exc:
            raise _error('DEVICE_ERROR', self.agent.redact(str(exc))[:500], 'Read the message; take a snapshot before acting again.', retry='never') from None

    def _allowed_url(self, url: str) -> str:
        url = (url or '').strip()
        if not re.match(r'^https?://', url, re.I) or len(url) > 2000:
            raise _error('INVALID_ARGS', 'url must be an absolute http(s) URL.', retry='never')
        host = host_of(url)
        if not any(same_site(host, site) for site in (self.package, *self.allowed_packages)):
            raise _error('APP_BOUNDARY', f'{host or "That URL"} is outside this session ({self.package}).',
                         'Start a session whose allowed_packages lists that host, if the user approves acting there.', retry='never')
        return url

    def _bounded(self, value: Any) -> Any:
        text = self.agent.redact(json.dumps(value, ensure_ascii=False, default=str))
        if len(text) <= OUTPUT_LIMIT:return json.loads(text)
        return {'truncated': True, 'text': text[:OUTPUT_LIMIT]}

    def _run_file(self, name: str, suffix: str) -> Path:
        if not FILE_NAME.fullmatch(name or ''):raise _error('INVALID_ARGS', 'name is a file name (letters, digits, _ . -).', retry='never')
        # Prefixed so a capture can never overwrite the run's own files (trace.json, result.json, step screenshots).
        stem = name[:-len(suffix)] if name.endswith(suffix) else name
        return self.agent.output / f'web-{stem}{suffix}'

    def _resolved(self, ref: str, screen, foreground: str) -> tuple[Element, str]:
        element, _ = self.resolve(ref, screen, foreground)
        return element, self.device._ref(element)

    # ----- web_act -------------------------------------------------------------------------------------------------

    def web_act(self, action: str, ref: str | None = None, target_ref: str | None = None, value: str | None = None,
                values: list[str] | None = None, files: list[str] | None = None, url: str | None = None,
                timeout_ms: int = 10000) -> dict[str, Any]:
        self._web_only()
        if action not in ACT:raise _error('INVALID_ARGS', f'action must be one of {sorted(ACT)}.', retry='never')
        if not 100 <= timeout_ms <= 60000:raise _error('INVALID_ARGS', 'timeout_ms must be 100–60000.', retry='never')
        self._no_dialog(action in {'dialog_accept', 'dialog_dismiss'})
        # Reject malformed arguments before touching the page.
        if action == 'press_key' and not KEY.fullmatch(value or ''):
            raise _error('INVALID_ARGS', 'value is a key such as Enter, Tab, Escape, ArrowDown or Control+a.', retry='never')
        if action in {'tab_switch', 'tab_close'} and value and not TAB.fullmatch(value):
            raise _error('INVALID_ARGS', 'value is a tab id such as t2.', retry='never')
        if action in {'navigate', 'pushstate', 'tab_new'}:self._allowed_url(url or '')
        # Navigation is how a test gets back to the site, so it may start from a page outside it (like mobile_back).
        outside_ok = action in {'navigate', 'tab_switch', 'tab_close', 'wait_url', 'wait_load', 'frame_main', 'dialog_dismiss'}
        screen, foreground = self._begin(ref, in_app=not outside_ok)
        entry: dict[str, Any] = {'operation': 'WEB_' + action.upper(), 'foreground': foreground}
        timeout = timeout_ms / 1000 + 10
        cli = self.device._cli
        result: dict[str, Any] = {}

        if action in {'navigate', 'pushstate', 'tab_new'}:
            target = self._allowed_url(url or '')
            entry['url'] = self.agent.redact(target)
            command = {'navigate': ('open', target), 'pushstate': ('pushstate', target), 'tab_new': ('tab', 'new', target)}[action]
            act = lambda: cli(*command, timeout=60)
        elif action in {'reload', 'forward'}:
            act = lambda: cli(action, timeout=60)
        elif action == 'press_key':
            if not KEY.fullmatch(value or ''):raise _error('INVALID_ARGS', 'value is a key such as Enter, Tab, Escape, ArrowDown or Control+a.', retry='never')
            entry['key'] = value
            act = lambda: cli('press', '--', value)
        elif action in {'hover', 'focus', 'scroll_into_view', 'dblclick', 'select', 'upload', 'drag', 'frame'}:
            if not ref:raise _error('INVALID_ARGS', f'{action} needs ref.', retry='never')
            element, target = self._resolved(ref, screen, foreground)
            entry.update(self._element_entry(entry['operation'], element, screen, ref))
            if action in {'dblclick', 'select', 'upload', 'drag'}:self.guard('TAP', element, screen)
            if action == 'select':
                choices = [item for item in (values or ([value] if value else [])) if isinstance(item, str) and item.strip()]
                if not 1 <= len(choices) <= 20:raise _error('INVALID_ARGS', 'select needs value or 1–20 values.', retry='never')
                for choice in choices:
                    self.guard('TAP', Element(element.index, 'option', choice, '', 'option', '', element.bounds, ('TAP',), False), screen)
                entry['values'] = [self.agent.redact(choice) for choice in choices]
                act = lambda: cli('select', target, '--', *choices)
            elif action == 'upload':
                paths = [Path(item).expanduser() for item in (files or [])]
                if not 1 <= len(paths) <= 10 or not all(path.is_file() or path.is_dir() for path in paths):
                    raise _error('INVALID_ARGS', 'upload needs 1–10 existing local files.', retry='never')
                entry['files'] = [path.name for path in paths]
                act = lambda: cli('upload', target, *[str(path) for path in paths], timeout=60)
            elif action == 'drag':
                if not target_ref:raise _error('INVALID_ARGS', 'drag needs ref and target_ref.', retry='never')
                destination, drop = self._resolved(target_ref, screen, foreground)
                self.guard('TAP', destination, screen)
                entry['target_label'] = self.agent.redact(destination.label)
                act = lambda: cli('drag', target, drop)
            elif action == 'frame':
                if element.role != 'Iframe' and element.class_name.lower() != 'iframe':
                    raise _error('UNSUPPORTED_ACTION', 'frame needs the ref of an iframe.', retry='never')
                act = lambda: cli('frame', target)
            else:
                command = {'hover': 'hover', 'focus': 'focus', 'scroll_into_view': 'scrollintoview', 'dblclick': 'dblclick'}[action]
                act = lambda: cli(command, target)
        elif action == 'frame_main':
            act = lambda: cli('frame', 'main')
        elif action in {'dialog_accept', 'dialog_dismiss'}:
            status = self._cli('dialog', 'status')
            if not status.get('hasDialog'):raise _error('NOT_FOUND', 'No dialog is open.', retry='never')
            message = str(status.get('message') or '')
            entry['dialog'] = self.agent.redact(message)[:300]
            if action == 'dialog_accept':
                # Accepting a confirm() is the same decision as tapping its OK: the consent and money guards read its text.
                self.guard('TAP', Element('0', 'button', (message or 'OK')[:200], '', 'dialog', '', (0, 0, 1, 1), ('TAP',), False), screen)
                if value:entry['text'] = self.agent.redact(value)
            act = (lambda: cli('dialog', 'accept', '--', value)) if action == 'dialog_accept' and value else (lambda: cli('dialog', action.split('_')[1]))
        elif action in {'tab_switch', 'tab_close'}:
            if value and not TAB.fullmatch(value):raise _error('INVALID_ARGS', 'value is a tab id such as t2.', retry='never')
            if action == 'tab_switch' and not value:raise _error('INVALID_ARGS', 'tab_switch needs value (a tab id from web_inspect tabs).', retry='never')
            entry['tab'] = value or 'active'
            act = (lambda: cli('tab', value)) if action == 'tab_switch' else (lambda: cli('tab', 'close', *([value] if value else [])))
        elif action == 'wait_url':
            if not value or len(value) > 500:raise _error('INVALID_ARGS', 'value is a URL pattern such as **/dashboard.', retry='never')
            entry['pattern'] = self.agent.redact(value)
            act = lambda: cli('wait', '--url', value, '--timeout', str(timeout_ms), timeout=timeout)
        else:  # wait_load
            state = value or 'load'
            if state not in {'load', 'domcontentloaded', 'networkidle'}:raise _error('INVALID_ARGS', 'value is load, domcontentloaded or networkidle.', retry='never')
            act = lambda: cli('wait', '--load', state, '--timeout', str(timeout_ms), timeout=timeout)

        def run():
            result.update(act() or {})
        # Navigation and choices settle like a tap; pointer, key and frame moves often change nothing, so wait less.
        settle = 'TAP' if action in {'navigate', 'reload', 'forward', 'pushstate', 'dblclick', 'select', 'drag', 'upload',
                                     'dialog_accept', 'dialog_dismiss', 'tab_new', 'tab_switch', 'tab_close'} else 'SWIPE'
        reply = self._dispatch(settle, screen, entry, run)
        detail = {key: value for key, value in result.items() if key not in {'lifecycle', 'origin'}}
        if detail:reply['result'] = self._bounded(detail)
        return reply

    def web_eval(self, script: str) -> dict[str, Any]:
        """Run JavaScript in the page. It can do anything the page can, so it counts as an action and is recorded."""
        self._web_only()
        self._no_dialog()
        if not script or not script.strip() or len(script) > 4000:raise _error('INVALID_ARGS', 'script must be 1–4000 characters.', retry='never')
        if any(secret and secret in script for secret in self.agent.secrets):
            raise _error('CREDENTIAL_FIELD', 'Scripts cannot contain the local test credentials.', retry='never')
        screen, foreground = self._begin()
        holder: dict[str, Any] = {}
        entry = {'operation': 'WEB_EVAL', 'script': self.agent.redact(script)[:1000], 'foreground': foreground}
        reply = self._dispatch('SWIPE', screen, entry, lambda: holder.update(self.device._cli('eval', script, timeout=40)))
        reply['result'] = self._bounded(holder.get('result'))
        return reply

    # ----- web_inspect ---------------------------------------------------------------------------------------------

    def web_inspect(self, what: str, ref: str | None = None, value: str | None = None) -> dict[str, Any]:
        self._web_only()
        if what not in INSPECT:raise _error('INVALID_ARGS', f'what must be one of {sorted(INSPECT)}.', retry='never')
        self._no_dialog(what == 'dialog')
        args: tuple[str, ...]
        if what in {'html', 'text', 'value', 'attr', 'styles', 'box', 'count', 'visible', 'enabled', 'checked'}:
            if not ref:raise _error('INVALID_ARGS', f'{what} needs ref.', retry='never')
            screen, foreground = self._fresh()
            element, target = self._resolved(ref, screen, foreground)
            if what == 'value' and (element.password or element.sensitive):
                raise _error('CREDENTIAL_FIELD', 'The value of a password field is never read back.', retry='never')
            if what == 'attr':
                if not value or not re.fullmatch(r'[A-Za-z_:][A-Za-z0-9_:.-]{0,60}', value):raise _error('INVALID_ARGS', 'attr needs value: the attribute name.', retry='never')
                if element.password and value.lower() == 'value':raise _error('CREDENTIAL_FIELD', 'The value of a password field is never read back.', retry='never')
            args = (('is', what, target) if what in {'visible', 'enabled', 'checked'} else ('get', 'attr', target, value) if what == 'attr' else ('get', what, target))
        else:
            args = {'console': ('console',), 'errors': ('errors',), 'cookies': ('cookies', 'get'), 'storage_local': ('storage', 'local'),
                    'storage_session': ('storage', 'session'), 'tabs': ('tab', 'list'), 'dialog': ('dialog', 'status'), 'title': ('get', 'title'),
                    'url': ('get', 'url'), 'vitals': ('vitals',), 'diff_snapshot': ('diff', 'snapshot')}.get(what, ())
            if what == 'network_requests':
                args = ('network', 'requests', *(('--filter', value) if value else ()))
            elif what == 'network_request':
                if not value or not re.fullmatch(r'[A-Za-z0-9._:-]{1,80}', value):raise _error('INVALID_ARGS', 'network_request needs value: a request id.', retry='never')
                args = ('network', 'request', value)
            elif what == 'a11y':
                args = ('a11y', *(('--tags', value) if value else ()))
        data = {key: item for key, item in self._cli(*args, timeout=90).items() if key not in {'lifecycle'}}
        if what == 'cookies':
            # Cookie values are sessions and tokens; names, scope and flags are what a test needs.
            data['cookies'] = [{key: ('<redacted>' if key == 'value' else item) for key, item in cookie.items()} for cookie in data.get('cookies', []) if isinstance(cookie, dict)]
        return {'what': what, 'data': self._bounded(data)}

    # ----- web_browser ---------------------------------------------------------------------------------------------

    def web_browser(self, command: str, name: str | None = None, value: str | None = None, width: int | None = None,
                    height: int | None = None, latitude: float | None = None, longitude: float | None = None,
                    enabled: bool | None = None, url: str | None = None, body: Any = None, abort: bool = False) -> dict[str, Any]:
        self._web_only()
        if command not in BROWSER:raise _error('INVALID_ARGS', f'command must be one of {sorted(BROWSER)}.', retry='never')
        self._no_dialog(command == 'states')
        def need(ok: bool, message: str) -> None:
            if not ok:raise _error('INVALID_ARGS', message, retry='never')
        files: dict[str, str] = {}
        if command == 'viewport':
            need(isinstance(width, int) and isinstance(height, int) and 200 <= width <= 4000 and 200 <= height <= 4000, 'viewport needs width and height, 200–4000.')
            args = ('set', 'viewport', str(width), str(height))
        elif command == 'device':
            need(bool(value) and len(value) <= 60, 'device needs value: a device name such as "iPhone 15 Pro".')
            args = ('set', 'device', value)
        elif command == 'geolocation':
            need(isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)) and -90 <= latitude <= 90 and -180 <= longitude <= 180, 'geolocation needs latitude and longitude.')
            args = ('set', 'geo', str(latitude), str(longitude))
        elif command == 'offline':
            args = ('set', 'offline', 'on' if enabled is not False else 'off')
        elif command == 'headers':
            need(isinstance(body, dict) and len(json.dumps(body)) <= 4000, 'headers needs body: an object of header names to values ({} clears them).')
            need(not any(str(key).lower() in {'authorization', 'cookie', 'proxy-authorization'} for key in body), 'Authorization and cookie headers are credentials; use a saved state instead.')
            args = ('set', 'headers', json.dumps(body))
        elif command == 'color_scheme':
            need(value in {'dark', 'light'}, 'color_scheme needs value dark or light.')
            args = ('set', 'media', value)
        elif command == 'reduced_motion':
            args = ('set', 'media', 'reduced-motion')
        elif command == 'cookie_set':
            need(bool(name) and value is not None and len(name) <= 200 and len(value) <= 4000, 'cookie_set needs name and value.')
            args = ('cookies', 'set', name, value, *(('--url', self._allowed_url(url)) if url else ()))
        elif command == 'cookies_clear':
            args = ('cookies', 'clear')
        elif command in {'storage_set', 'storage_clear'}:
            kind = 'session' if (url or '') == 'session' else 'local'
            if command == 'storage_set':
                need(bool(name) and value is not None and len(name) <= 200 and len(value) <= 8000, 'storage_set needs name and value (url="session" for sessionStorage).')
                args = ('storage', kind, 'set', name, value)
            else:
                args = ('storage', kind, 'clear')
        elif command == 'route':
            pattern = (url or '').strip()
            need(bool(pattern) and len(pattern) <= 500, 'route needs url: a URL pattern such as **/api/cart.')
            need(abort or body is not None, 'route needs abort=true or a mock body.')
            args = ('network', 'route', pattern, *(('--abort',) if abort else ('--body', json.dumps(body))))
        elif command == 'unroute':
            args = ('network', 'unroute', *((url,) if url else ()))
        elif command in {'har_start', 'trace_start'}:
            args = ('network', 'har', 'start') if command == 'har_start' else ('trace', 'start')
        elif command in {'har_stop', 'trace_stop', 'pdf', 'record_start'}:
            suffix = {'har_stop': '.har', 'trace_stop': '.json', 'pdf': '.pdf', 'record_start': '.webm'}[command]
            path = self._run_file(name or command.split('_')[0], suffix)
            files['file'] = path.name
            args = {'har_stop': ('network', 'har', 'stop', str(path)), 'trace_stop': ('trace', 'stop', str(path)),
                    'pdf': ('pdf', str(path)), 'record_start': ('record', 'start', str(path))}[command]
        elif command == 'record_stop':
            args = ('record', 'stop')
        elif command in {'state_save', 'state_load'}:
            # Saved states hold login cookies: they stay in runner-output (git-ignored), never in the run's evidence.
            need(bool(name) and FILE_NAME.fullmatch(name), 'state_save and state_load need name.')
            STATES.mkdir(parents=True, exist_ok=True)
            path = STATES / (name if name.endswith('.json') else name + '.json')
            need(command == 'state_save' or path.is_file(), f'No saved state named {name}; list them with command="states".')
            args = ('state', 'save' if command == 'state_save' else 'load', str(path))
        elif command == 'states':
            STATES.mkdir(parents=True, exist_ok=True)
            return {'command': command, 'states': sorted(path.stem for path in STATES.glob('*.json'))}
        elif command == 'screenshot_diff':
            need(bool(name), 'screenshot_diff needs name: a baseline PNG in this run folder or runner-output/web-baselines.')
            need(bool(FILE_NAME.fullmatch(name)), 'name is a file name (letters, digits, _ . -).')
            file = name if name.endswith('.png') else name + '.png'
            baseline = next((path for path in (self.agent.output / file, ROOT / 'runner-output' / 'web-baselines' / file) if path.is_file()), None)
            need(baseline is not None, 'Baseline not found.')
            args = ('diff', 'screenshot', '--baseline', str(baseline))
        else:
            args = {'console_clear': ('console', '--clear'), 'errors_clear': ('errors', '--clear'), 'network_clear': ('network', 'requests', '--clear')}[command]
        data = {key: item for key, item in self._cli(*args, timeout=120).items() if key not in {'lifecycle', 'origin'}}
        self.agent.history.append({'step': len(self.agent.history), 'driver': True, 'operation': 'WEB_' + command.upper(),
                                   'elapsed_ms': self.agent.elapsed_ms(), **({'name': name} if name else {}), **files})
        self.agent._save_partial_trace()
        return {'command': command, **files, 'data': self._bounded(data)}
