"""Web backend checks with synthetic agent-browser replies; no browser runs (on-device-style proof is a live session)."""
import unittest
from unittest.mock import patch

from scout_mobile.devices import web_device
from scout_mobile.devices.web_device import WebDevice, host_of, same_site, start_url

TREE = '''- heading "Sign in" [level=1, ref=e1]
- paragraph
  - StaticText "Enter your details"
- textbox "Order note" [ref=e2]: gift wrap
- textbox "Password" [ref=e3]
- checkbox "Remember" [checked=true, ref=e4]
- button "Go" [disabled, ref=e5]
- link "Help \\"FAQ\\"" [ref=e6]'''


def fake_batch(commands, timeout=30):
    if commands[0] == ['snapshot', '-c']:
        return [{'snapshot': TREE}, {'url': 'https://shop.example.com/login'}, {'result': '[1280, 720]'}]
    replies = []
    for command in commands:
        if command[:2] == ['get', 'box']:
            replies.append({'x': 10, 'y': 20 * len(replies), 'width': 100, 'height': 18})
        elif command[:2] == ['get', 'attr']:
            replies.append({'value': 'password' if command[2] == '@e3' else 'text'})
        else:
            replies.append({'result': 'Order note'})
    return replies


class WebDeviceTests(unittest.TestCase):
    def device(self):
        with patch.object(web_device, 'available', return_value=True):
            return WebDevice('web-test', 'https://shop.example.com/login')

    def test_targets(self):
        self.assertEqual(start_url('shop.example.com'), 'https://shop.example.com')
        self.assertEqual(host_of('https://Shop.Example.com:8443/a'), 'shop.example.com')
        with self.assertRaises(ValueError):start_url('ftp://x')
        self.assertTrue(same_site('www.youtube.com', 'youtube.com') and same_site('youtube.com', 'www.youtube.com'))
        self.assertTrue(same_site('m.youtube.com', 'youtube.com'))
        self.assertFalse(same_site('notyoutube.com', 'youtube.com') or same_site('youtube.com.evil.net', 'youtube.com'))

    def test_observe_maps_tree_to_elements(self):
        device = self.device()
        with patch.object(device, '_batch', side_effect=fake_batch):
            screen = device.observe()
        by_label = {e.label: e for e in screen.elements}
        self.assertEqual((screen.width, screen.height), (1280, 720))
        self.assertEqual(by_label['Order note'].value, 'gift wrap')
        self.assertTrue(by_label['Order note'].focused)
        self.assertEqual(by_label['Order note'].operations, ('TYPE_TEXT',))
        self.assertTrue(by_label['Password'].password and by_label['Password'].sensitive)
        self.assertTrue(by_label['Remember'].checkable and by_label['Remember'].checked)
        self.assertEqual(by_label['Go'].operations, ())
        self.assertFalse(by_label['Go'].enabled)
        self.assertIn('Help "FAQ"', by_label)
        self.assertIn('Enter your details', screen.text)
        self.assertEqual(device._refs['2'], 'e2')
        self.assertEqual(device.foreground.__self__.__class__.__name__, 'WebDevice')

    def test_tap_uses_the_resolved_ref(self):
        device = self.device()
        with patch.object(device, '_batch', side_effect=fake_batch):screen = device.observe()
        calls = []
        with patch.object(device, '_cli', side_effect=lambda *a, **k: calls.append(a) or {}):
            device.tap(screen.elements[5])
            device.type_text(screen.elements[1], '-x')
        self.assertEqual(calls, [('click', '@e6'), ('fill', '@e2', '--', '-x')])


class WebActionGuardTests(unittest.TestCase):
    """Synthetic: the Web-only tools' own refusals, with no browser."""

    def session(self):
        from types import SimpleNamespace
        from scout_mobile.driver.web_actions import WebSessionMixin
        session = WebSessionMixin()
        session.platform, session.package, session.allowed_packages, session.ended = 'Web', 'shop.example.com', ['sso.example.com'], None
        session.agent = SimpleNamespace(output=__import__('pathlib').Path('/tmp/run'), redact=lambda text: text, secrets=['hunter2'],
                                        flush_screenshots=lambda raise_errors=True: [])
        session.device = SimpleNamespace(_dialog=lambda: None)
        return session

    def code(self, call):
        from scout_mobile.driver import DriverError
        with self.assertRaises(DriverError) as caught:call()
        return caught.exception.code

    def test_navigation_stays_on_declared_hosts(self):
        session = self.session()
        self.assertEqual(session._allowed_url('https://sso.example.com/a'), 'https://sso.example.com/a')
        self.assertEqual(self.code(lambda: session._allowed_url('https://evil.example.net/')), 'APP_BOUNDARY')
        self.assertEqual(self.code(lambda: session._allowed_url('javascript:alert(1)')), 'INVALID_ARGS')

    def test_refusals(self):
        session = self.session()
        self.assertEqual(self.code(lambda: session.web_browser('headers', body={'Authorization': 'x'})), 'INVALID_ARGS')
        self.assertEqual(self.code(lambda: session.web_eval('login("hunter2")')), 'CREDENTIAL_FIELD')
        self.assertEqual(self.code(lambda: session.web_act('press_key', value='rm -rf')), 'INVALID_ARGS')
        self.assertEqual(self.code(lambda: session.web_inspect('clipboard')), 'INVALID_ARGS')
        session.platform = 'Android'
        self.assertEqual(self.code(lambda: session.web_inspect('console')), 'UNSUPPORTED_ACTION')

    def test_open_dialog_blocks_page_reads(self):
        session = self.session()
        session.device = type('D', (), {'_dialog': lambda self: {'hasDialog': True}, '_dialog_open': False})()
        self.assertEqual(self.code(lambda: session.web_inspect('console')), 'DIALOG_OPEN')

    def test_captures_never_overwrite_run_files(self):
        session = self.session()
        self.assertEqual(session._run_file('trace', '.json').name, 'web-trace.json')
        self.assertEqual(self.code(lambda: session._run_file('../x', '.pdf')), 'INVALID_ARGS')

    def test_dialog_screen(self):
        device = WebDeviceTests().device()
        screen = device._dialog_screen({'type': 'confirm', 'message': 'Delete your account?'})
        self.assertEqual([e.label for e in screen.elements], ['OK', 'Cancel'])
        self.assertIn('Delete your account?', screen.text)
        self.assertFalse(WebDevice.capture_safe(screen))


if __name__ == '__main__':
    unittest.main()


class WebDraftTests(unittest.TestCase):
    """Synthetic: a Web session's draft and change list, with no browser."""

    def test_text_box_draft_uses_role_and_label(self):
        from scout_mobile.contracts.execution_contract import Execution
        from scout_mobile.contracts.skill_import import draft_path
        trace = [{'step': 0, 'operation': 'OBSERVE', 'screen': {'text': 'Search'}},
                 {'step': 1, 'operation': 'TYPE_TEXT', 'label': 'Search', 'class_name': 'combobox', 'foreground': 'www.youtube.com',
                  'screen': {'text': 'Search · claude code'}}]
        draft = draft_path(trace, 'youtube.com', ['claude code'])['execution']
        self.assertEqual(draft['actions'][0]['selector'], {'class_name': 'combobox', 'text': 'Search'})
        Execution.model_validate(draft)

    def test_session_draft_counts_www_as_the_site_and_flags_web_only_steps(self):
        from types import SimpleNamespace
        from scout_mobile.driver import DriverSession
        session = DriverSession.__new__(DriverSession)
        session.platform, session.package, session.checks, session.typed_texts = 'Web', 'youtube.com', {}, ['claude code']
        session.agent = SimpleNamespace(history=[
            {'step': 1, 'operation': 'TYPE_TEXT', 'label': 'Search', 'class_name': 'combobox', 'foreground': 'www.youtube.com', 'screen': {'text': 'Search'}},
            {'step': 2, 'operation': 'WEB_PRESS_KEY', 'foreground': 'www.youtube.com'}])
        draft = session.typed_path()
        self.assertFalse([line for line in draft['review'] if 'external_flows' in line])
        self.assertEqual(len(draft['unsupported']), 1)
        self.assertIn('web_press_key', draft['unsupported'][0])
