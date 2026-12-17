"""Driver-mode contract checks with synthetic screens and a fake device; no connected device or model is used."""
import hashlib
import json
from scout_mobile.runner import execution_runtime
import time
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scout_mobile import driver
from scout_mobile.devices.device import DeviceError, Element, Screen
from scout_mobile.contracts.skill_import import draft_path
from checks.tool_patch import patch_driver
from scout_mobile.judge import image_judge


# These tests check what the guards refuse; guards are off by default, so turn them on here.
_GUARDS_ON = __import__('unittest.mock', fromlist=['patch']).patch.dict(__import__('os').environ, {'SCOUT_GUARDS': 'on'})


def setUpModule():
    _GUARDS_ON.start()


def tearDownModule():
    _GUARDS_ON.stop()


PACKAGE = 'com.example.app'
PNG = b'\x89PNG\r\n\x1a\nfake'


def element(index, label, resource_id='', bounds=(0, 0, 100, 50), role='button', cls='android.widget.Button', value='', focused=False, password=False):
    operations = ('TYPE_TEXT',) if role == 'textbox' else ('TAP',)
    return Element(str(index), role, label, resource_id, cls, value, bounds, operations, role == 'textbox' or password, password, focused)


def screen(*elements, text=''):
    items = [element(i + 1, *spec[0], **spec[1]) for i, spec in enumerate(elements)]
    text = text or ' · '.join(e.label for e in items)
    digest = hashlib.sha256(json.dumps([text, [(e.label, e.bounds, e.value, e.focused) for e in items]]).encode()).hexdigest()[:16]
    return Screen('<hierarchy/>', items, text, digest, 1080, 2400)


def button(label, resource_id='', bounds=(0, 0, 100, 50)):
    return ((label, resource_id, bounds), {})


def field(label, resource_id='', bounds=(0, 200, 1000, 300), value='', focused=True, password=False):
    return ((label, resource_id, bounds), {'role': 'textbox', 'cls': 'android.widget.EditText', 'value': value, 'focused': focused, 'password': password})


class FakeDevice:
    backend = 'appium'
    platform = 'Android'
    session_start_ms = 0

    def __init__(self, first):
        self.current, self.queue, self.calls, self.package, self.fail = first, [], [], PACKAGE, None

    def _advance(self, name, *args):
        self.calls.append((name, *args))
        if self.fail:raise self.fail
        if self.queue:self.current = self.queue.pop(0)

    def observe(self, retries=2):
        self.observations = getattr(self, 'observations', 0) + 1
        return self.current
    def foreground(self):return self.package
    def installed(self, package):return package == PACKAGE
    def launch(self, package):self.calls.append(('launch', package))
    def wait_for_content(self, timeout=20):return self.current
    def wait_for_change(self, previous, timeout=4, until_text=None, **kwargs):
        self.last_wait_timings = {'text_found': bool(until_text) and until_text.casefold() in self.current.text.casefold()}
        return self.current
    def tap(self, target, screen=None):self._advance('tap', target)
    def long_press(self, target, screen, hold_ms):self._advance('long_press', target, hold_ms)
    def type_text(self, target, value):self._advance('type_text', target, value)
    def clear_text(self, target):self._advance('clear_text', target);return 'appium'
    def swipe_coordinates(self, *args):self._advance('swipe', *args)
    def back(self):self._advance('back')
    def screenshot(self, path):Path(path).write_bytes(PNG)
    def command(self, *args, **kwargs):raise DeviceError('no adb in tests')
    def close(self):self.calls.append(('close',))
    clock = '2026-11-30T11:49:50+07:00'
    def device_time(self):
        if isinstance(self.clock, Exception):raise self.clock
        return self.clock
    def device_timezone(self):return 'Asia/Ho_Chi_Minh'


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.enterContext(patch_driver('ROOT', self.root))
        patcher = patch('scout_mobile.runner.device_lease.ROOT', self.root);patcher.start();self.addCleanup(patcher.stop)
        # Jev's image pass stays off unless a test turns it on, so no test reaches the live API.
        env = patch.dict(os.environ, {'SCOUT_TEST_EMAIL': 'tester@example.com', 'SCOUT_TEST_PASSWORD': 'Secret-123', 'SCOUT_JEV_IMAGE_PASS': 'off'})
        env.start();self.addCleanup(env.stop)
        self.addCleanup(self.end_all)

    def end_all(self):
        for item in driver.sessions():driver.end(item['session_id'])

    def start(self, first, serial='fake-1', allow_consent=False, allowed_packages=None, **extra):
        fake = FakeDevice(first)
        original = driver.DriverSession.__init__

        def init(session, *args, **kwargs):
            original(session, *args, **kwargs)
            session.agent.device = session.device = fake
        with patch.object(driver.DriverSession, '__init__', init):
            reply = driver.start('Android', PACKAGE, serial, allow_consent=allow_consent, allowed_packages=allowed_packages, **extra)
        return reply, fake

    def ref(self, reply, label):
        snapshot = reply['data']['snapshot'] if 'snapshot' in reply['data'] else reply['data']
        return next(node['ref'] for node in snapshot['elements'] if node.get('label') == label)

    def test_start_returns_snapshot_qualified_refs_and_rejects_bare_refs(self):
        reply, fake = self.start(screen(button('Continue', 'app:id/continue')))
        self.assertTrue(reply['ok'])
        ref = self.ref(reply, 'Continue')
        self.assertRegex(ref, r'^@s[0-9a-f]{10}:e1$')
        self.assertIn(('launch', PACKAGE), fake.calls)
        bare = driver.call(reply['data']['session_id'], 'tap', 'tap', '@e1')
        self.assertFalse(bare['ok'])
        self.assertEqual(bare['error']['code'], 'INVALID_ARGS')
        self.assertEqual(bare['error']['disposition'], {'delivery': 'not_delivered', 'retry': 'safe'})

    def test_tap_on_unchanged_screen_dispatches_and_returns_new_snapshot(self):
        first = screen(button('Continue', 'app:id/continue'))
        reply, fake = self.start(first)
        fake.queue.append(screen(button('Done', 'app:id/done')))
        session = reply['data']['session_id']
        tapped = driver.call(session, 'tap', 'tap', self.ref(reply, 'Continue'))
        self.assertTrue(tapped['ok'], tapped)
        self.assertEqual(fake.calls[-1][0], 'tap')
        self.assertTrue(tapped['data']['page_changed'])
        self.assertEqual(self.ref(tapped, 'Done').split(':')[1], 'e1')
        self.assertNotEqual(tapped['data']['snapshot']['snapshot_id'], reply['data']['snapshot']['snapshot_id'])

    def test_reply_reads_the_foreground_app_before_the_screenshot_starts(self):
        # UiAutomator2 runs one command at a time: a read queued behind the step's screenshot waited for it.
        reply, fake = self.start(screen(button('Continue', 'app:id/continue')))
        fake.queue.append(screen(button('Done', 'app:id/done')))
        order = []
        foreground, capture = fake.foreground, fake.screenshot
        fake.foreground = lambda: (order.append('foreground'), foreground())[1]
        fake.screenshot = lambda path: (order.append('screenshot'), capture(path))[1]
        session = reply['data']['session_id']
        tapped = driver.call(session, 'tap', 'tap', self.ref(reply, 'Continue'))
        self.assertTrue(tapped['ok'], tapped)
        driver.end(session)  # Drains the deferred capture.
        self.assertIn('screenshot', order)
        self.assertEqual(order[order.index('screenshot') - 1], 'foreground')
        self.assertNotIn('foreground', order[order.index('screenshot'):])

    def test_moved_control_resolves_by_identity_never_by_bounds(self):
        reply, fake = self.start(screen(button('Banner'), button('Continue', 'app:id/continue', (0, 900, 100, 950))))
        ref = self.ref(reply, 'Continue')
        fake.current = screen(button('Continue', 'app:id/continue', (0, 300, 100, 350)))
        tapped = driver.call(reply['data']['session_id'], 'tap', 'tap', ref)
        self.assertTrue(tapped['ok'], tapped)
        self.assertEqual(fake.calls[-1][1].bounds, (0, 300, 100, 350))

    def test_missing_control_is_stale_and_nothing_is_tapped(self):
        reply, fake = self.start(screen(button('Continue', 'app:id/continue')))
        ref = self.ref(reply, 'Continue')
        fake.current = screen(button('Other', 'app:id/other'))
        refused = driver.call(reply['data']['session_id'], 'tap', 'tap', ref)
        self.assertEqual(refused['error']['code'], 'STALE_REF')
        self.assertEqual(refused['error']['details']['reason'], 'saved_ref_absent')
        self.assertIn('snapshot', refused)
        self.assertFalse(any(call[0] == 'tap' for call in fake.calls))

    def test_twins_resolve_only_on_an_identical_screen(self):
        twins = screen(button('Add', 'app:id/add', (0, 0, 100, 50)), button('Add', 'app:id/add', (0, 100, 100, 150)))
        reply, fake = self.start(twins)
        refs = [node['ref'] for node in reply['data']['snapshot']['elements']]
        self.assertEqual(reply['data']['snapshot']['elements'][1]['twins'], 2)
        fake.queue.append(screen(button('Add', 'app:id/add', (0, 0, 100, 50)), button('Add', 'app:id/add', (0, 100, 100, 150)), text='Added'))
        tapped = driver.call(reply['data']['session_id'], 'tap', 'tap', refs[1])
        self.assertTrue(tapped['ok'], tapped)
        self.assertEqual(fake.calls[-1][1].bounds, (0, 100, 100, 150))
        refused = driver.call(reply['data']['session_id'], 'tap', 'tap', refs[0])  # The screen changed since refs were taken.
        self.assertEqual(refused['error']['code'], 'AMBIGUOUS_TARGET')
        # The draft names which of the two was tapped, so the saved path replays the same one.
        selector = driver.end(reply['data']['session_id'])['data']['typed_path']['execution']['actions'][0]['selector']
        self.assertEqual(selector, {'resource_id': 'app:id/add', 'nth': 2})

    def test_locked_guards_refuse_consequential_and_consent_controls(self):
        reply, fake = self.start(screen(button('Buy now'), button('I agree'), text='Terms of Service · Buy now · I agree'), allow_purchase=False)
        session = reply['data']['session_id']
        self.assertEqual(driver.call(session, 'tap', 'tap', self.ref(reply, 'Buy now'))['error']['code'], 'CONSEQUENTIAL_CONTROL')
        consent = driver.call(session, 'tap', 'tap', self.ref(reply, 'I agree'))
        self.assertEqual(consent['error']['code'], 'CONSENT_REQUIRED')
        self.assertEqual(consent['error']['disposition']['retry'], 'never')
        self.assertFalse(any(call[0] == 'tap' for call in fake.calls))
        driver.end(session)
        allowed, fake = self.start(screen(button('I agree'), text='Terms of Service · I agree'), allow_consent=True)
        self.assertTrue(driver.call(allowed['data']['session_id'], 'tap', 'tap', self.ref(allowed, 'I agree'))['ok'])

    def test_consent_variants_found_on_device_are_refused(self):
        # Twomi's terms screen (2026-11-27): "Agree & continue" was tapped because only "and" was recognized.
        terms = ('A few things to know · I have read and agree to the Terms of Use and Privacy Policy, and consent to the '
                 'processing of my personal data. · Agree & continue')
        reply, fake = self.start(screen(button('I have read and agree to the Terms of Use and Privacy Policy, and consent to the processing of my personal data.'),
                                        button('Agree & continue'), text=terms))
        session = reply['data']['session_id']
        for label in ('Agree & continue', 'I have read and agree to the Terms of Use and Privacy Policy, and consent to the processing of my personal data.'):
            refused = driver.call(session, 'tap', 'tap', self.ref(reply, label))
            self.assertEqual(refused['error']['code'], 'CONSENT_REQUIRED', label)
        self.assertFalse(any(call[0] == 'tap' for call in fake.calls))

    def test_actions_outside_the_target_app_are_refused(self):
        reply, fake = self.start(screen(button('Continue')))
        fake.package = 'com.android.settings'
        refused = driver.call(reply['data']['session_id'], 'tap', 'tap', self.ref(reply, 'Continue'))
        self.assertEqual(refused['error']['code'], 'APP_BOUNDARY')
        self.assertFalse(refused['snapshot']['in_app'])

    def test_lock_screen_over_the_app_is_outside_the_app(self):
        # Samsung lock screen (2026-11-27): Appium still reported the app as foreground, and its PIN field is a password
        # field, so credential=password would have typed the account password into the device lock screen.
        pin = ((('<credential field>', 'com.android.systemui:id/pinEntry', (0, 600, 1080, 760)),
                {'role': 'textbox', 'cls': 'android.widget.EditText', 'focused': True, 'password': True}))
        reply, fake = self.start(screen(pin, button('1', 'com.android.systemui:id/key1'), text='Enter PIN · 1'))
        self.assertFalse(reply['data']['snapshot']['in_app'])
        session = reply['data']['session_id']
        ref = reply['data']['snapshot']['elements'][0]['ref']
        refused = driver.call(session, 'type', 'type', ref, None, 'password')
        self.assertEqual(refused['error']['code'], 'APP_BOUNDARY')
        self.assertIn('System UI', refused['error']['message'])
        self.assertFalse(any(call[0] in {'tap', 'type_text'} for call in fake.calls))

    def test_back_is_the_one_action_allowed_outside_the_app(self):
        reply, fake = self.start(screen(button('Search')))
        session = reply['data']['session_id']
        fake.package = 'com.example.helper'
        fake.queue.append(screen(button('Search')))
        self.assertEqual(driver.call(session, 'tap', 'tap', self.ref(reply, 'Search'))['error']['code'], 'APP_BOUNDARY')
        back = driver.call(session, 'back', 'back')
        self.assertTrue(back['ok'], back)
        self.assertEqual(fake.calls[-1], ('back',))

    def test_bare_ref_is_rejected_before_the_device_is_touched(self):
        reply, fake = self.start(screen(button('Search')))
        before = getattr(fake, 'observations', 0)
        self.assertEqual(driver.call(reply['data']['session_id'], 'tap', 'tap', '@e1')['error']['code'], 'INVALID_ARGS')
        self.assertEqual(getattr(fake, 'observations', 0), before)

    def test_declared_helper_package_is_allowed_and_recorded_in_the_draft(self):
        reply, fake = self.start(screen(button('Search settings')), allowed_packages=['com.example.helper'])
        session = reply['data']['session_id']
        self.assertEqual(reply['data']['allowed_packages'], ['com.example.helper'])
        fake.queue.append(screen(field('Search', 'helper:id/query')))
        tapped = driver.call(session, 'tap', 'tap', self.ref(reply, 'Search settings'))
        fake.package = 'com.example.helper'
        snap = driver.call(session, 'snapshot', 'snapshot')
        self.assertTrue(snap['data']['in_app'])
        fake.queue.append(screen(field('Search', 'helper:id/query', value='wifi'), text='wifi'))
        self.assertTrue(driver.call(session, 'type', 'type', self.ref(snap, 'Search'), 'wifi', None)['ok'])
        draft = driver.end(session)['data']['typed_path']
        self.assertEqual([a['package'] for a in draft['execution']['actions']], [PACKAGE, 'com.example.helper'])
        self.assertTrue(any('external_flows' in line for line in draft['review']))

    def test_store_and_credential_packages_can_never_be_allowed(self):
        refused, _ = self.start(screen(button('Search')), allowed_packages=['com.android.vending'])
        self.assertEqual(refused['error']['code'], 'INVALID_ARGS')

    def test_credentials_come_only_from_the_local_provider(self):
        reply, fake = self.start(screen(field('Email', 'app:id/email'), field('Password', 'app:id/password', (0, 400, 1000, 500), password=True)))
        session = reply['data']['session_id']
        typed = driver.call(session, 'type', 'type', self.ref(reply, 'Email'), 'tester@example.com', None)
        self.assertEqual(typed['error']['code'], 'CREDENTIAL_FIELD')
        wrong_kind = driver.call(session, 'type', 'type', self.ref(reply, 'Email'), None, 'password')
        self.assertEqual(wrong_kind['error']['code'], 'CREDENTIAL_FIELD')
        ok = driver.call(session, 'type', 'type', self.ref(reply, 'Email'), None, 'email')
        self.assertTrue(ok['ok'], ok)
        self.assertEqual(fake.calls[-1], ('type_text', fake.calls[-1][1], 'tester@example.com'))
        ended = driver.end(session)['data']
        trace = (self.root / 'runner-output' / ended['run_id'] / 'trace.json').read_text()
        self.assertNotIn('tester@example.com', trace)
        self.assertNotIn('Secret-123', trace)
        self.assertTrue(any('credential' in line for line in ended['typed_path']['unsupported']))

    def test_typing_waits_for_a_field_that_slides_when_the_keyboard_opens(self):
        # Twomi's comment sheet (2026-11-27): focusing moved the field up while it was being located.
        unfocused = screen(field('Write a comment', bounds=(208, 2063, 872, 2198), focused=False))
        reply, fake = self.start(unfocused)
        moving = [screen(field('Write a comment', bounds=(208, 1500, 872, 1635))), screen(field('Write a comment', bounds=(208, 1190, 872, 1325)))]
        settled = screen(field('Write a comment', bounds=(208, 1190, 872, 1325)))
        frames = iter([unfocused] + moving + [settled] * 10)
        fake.observe = lambda retries=2: next(frames)
        typed = driver.call(reply['data']['session_id'], 'type', 'type', self.ref(reply, 'Write a comment'), 'hello', None)
        self.assertTrue(typed['ok'], typed)
        name, target, value = fake.calls[-1]
        self.assertEqual((name, target.bounds, value), ('type_text', (208, 1190, 872, 1325), 'hello'))

    def test_end_writes_exploration_result_releases_lease_and_drafts_typed_path(self):
        reply, fake = self.start(screen(button('Search', 'app:id/search'), field('Query', 'app:id/query', value='')))
        session = reply['data']['session_id']
        fake.queue.append(screen(button('Search', 'app:id/search'), field('Query', 'app:id/query', value='shoes'), text='Search · shoes'))
        self.assertTrue(driver.call(session, 'type', 'type', self.ref(reply, 'Query'), 'shoes', None)['ok'])
        snap = driver.call(session, 'snapshot', 'snapshot')
        fake.queue.append(screen(button('Results for shoes', 'app:id/results')))
        self.assertTrue(driver.call(session, 'tap', 'tap', self.ref(snap, 'Search'))['ok'])
        busy, _ = self.start(screen(button('Other')))
        self.assertEqual(busy['error']['code'], 'DEVICE_BUSY')
        ended = driver.end(session)
        self.assertTrue(ended['ok'])
        result = json.loads((self.root / 'runner-output' / ended['data']['run_id'] / 'result.json').read_text())
        self.assertEqual(result['status'], 'Inconclusive')
        self.assertEqual(result['reason_code'], 'exploration_only')
        actions = ended['data']['typed_path']['execution']['actions']
        self.assertEqual([(a['operation'], a['selector']) for a in actions], [('TYPE_TEXT', {'resource_id': 'app:id/query'}), ('TAP', {'resource_id': 'app:id/search'})])
        self.assertEqual(actions[0]['text'], 'shoes')
        again, _ = self.start(screen(button('Other')))
        self.assertTrue(again['ok'], 'The lease must be released when a session ends.')

    def test_device_failure_mid_action_is_reported_as_possibly_delivered(self):
        reply, fake = self.start(screen(button('Continue')))
        fake.fail = DeviceError('Appium command failed (WebDriverException); no ADB fallback was attempted.')
        failed = driver.call(reply['data']['session_id'], 'tap', 'tap', self.ref(reply, 'Continue'))
        self.assertEqual(failed['error']['code'], 'DEVICE_ERROR')
        self.assertEqual(failed['error']['disposition'], {'delivery': 'unknown', 'retry': 'unsafe'})

    def test_wait_returns_when_text_appears_and_times_out_with_snapshot(self):
        reply, fake = self.start(screen(button('Loading')))
        session = reply['data']['session_id']
        timed_out = driver.call(session, 'wait', 'wait', 'Welcome', None, 200, 50)
        self.assertEqual(timed_out['error']['code'], 'TIMEOUT')
        self.assertIn('snapshot', timed_out)
        fake.current = screen(button('Welcome back'))
        self.assertTrue(driver.call(session, 'wait', 'wait', 'welcome', None, 200, 50)['ok'])

    def test_project_and_ticket_file_the_session_for_dashboard_sync(self):
        reply, _ = self.start(screen(button('Continue')), project='Twomi', ticket_key='ca-5861')
        ended = driver.end(reply['data']['session_id'])['data']
        result = json.loads((self.root / 'runner-output' / ended['run_id'] / 'result.json').read_text())
        self.assertEqual((result['project'], result['ticket_key'], result['suite']), ('Twomi', 'CA-5861', 'Driver sessions'))
        self.assertTrue(result['case_id'].startswith('driver-'))  # The bridge lists driver- and prompt- runs for sync.

    def test_named_account_replaces_the_default_credentials(self):
        with patch.dict(os.environ, {'SCOUT_ACCOUNT_QA_OWNER_EMAIL': 'owner@example.com', 'SCOUT_ACCOUNT_QA_OWNER_PASSWORD': 'Owner-456'}):
            reply, fake = self.start(screen(field('Email', 'app:id/email')), account='qa_owner')
        self.assertEqual(reply['data']['account'], 'qa_owner')
        session = reply['data']['session_id']
        self.assertTrue(driver.call(session, 'type', 'type', self.ref(reply, 'Email'), None, 'email')['ok'])
        self.assertEqual(fake.calls[-1][2], 'owner@example.com')
        ended = driver.end(session)['data']
        evidence = ''.join(p.read_text() for p in (self.root / 'runner-output' / ended['run_id']).glob('*.json'))
        self.assertNotIn('owner@example.com', evidence)
        missing, _ = self.start(screen(button('Other')), account='nobody')
        self.assertEqual(missing['error']['code'], 'ACCOUNT_NOT_CONFIGURED')

    def test_account_from_the_prompt_is_used_for_this_session_only(self):
        reply, fake = self.start(screen(field('Email', 'app:id/email')), test_email='prompt.user@example.com', test_password='Prompt-789')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['data']['account'], 'from prompt')
        self.assertNotIn('prompt.user@example.com', json.dumps(reply))
        session = reply['data']['session_id']
        self.assertTrue(driver.call(session, 'type', 'type', self.ref(reply, 'Email'), None, 'email')['ok'])
        self.assertEqual(fake.calls[-1][2], 'prompt.user@example.com')
        ended = driver.end(session)['data']
        evidence = ''.join(p.read_text() for p in (self.root / 'runner-output' / ended['run_id']).glob('*.json'))
        self.assertNotIn('prompt.user@example.com', evidence)
        self.assertNotIn('Prompt-789', evidence)

    def test_prefilled_email_field_is_recognized_for_the_credential(self):
        # Twomi after logout (2026-11-27): the email field kept the previous account's address, so its label was
        # '<editable field>' and credential=email was refused.
        prefilled = (('<editable field>', '', (0, 200, 1000, 300)), {'role': 'textbox', 'cls': 'android.widget.EditText',
                                                                     'value': 'previous.user@example.com', 'focused': True})
        reply, fake = self.start(screen(prefilled, text='Login or Register · Your email · Next'),
                                 test_email='prompt.user@example.com', test_password='Prompt-789')
        typed = driver.call(reply['data']['session_id'], 'type', 'type', reply['data']['snapshot']['elements'][0]['ref'], None, 'email')
        self.assertTrue(typed['ok'], typed)
        self.assertEqual(fake.calls[-1][2], 'prompt.user@example.com')

    def test_prompt_account_needs_both_values_and_excludes_a_named_account(self):
        half, _ = self.start(screen(button('Other')), test_email='prompt.user@example.com')
        self.assertEqual(half['error']['code'], 'INVALID_ARGS')
        self.assertNotIn('prompt.user@example.com', json.dumps(half))
        both, _ = self.start(screen(button('Other')), test_email='prompt.user@example.com', test_password='Prompt-789', account='qa_owner')
        self.assertEqual(both['error']['code'], 'INVALID_ARGS')

    def permission_dialog(self, allow_consent=False, serial='fake-1'):
        dialog = screen(button('Allow Twomi UAT to send you notifications?', 'com.android.permissioncontroller:id/grant_dialog'),
                        button('Allow', 'com.android.permissioncontroller:id/permission_allow_button'),
                        button('Don’t allow', 'com.android.permissioncontroller:id/permission_deny_button'),
                        text='Allow Twomi UAT to send you notifications? · Allow · Don’t allow')
        reply, fake = self.start(screen(button('Login')), serial=serial, allow_consent=allow_consent)
        fake.package = 'com.google.android.permissioncontroller'
        fake.current = dialog
        return reply['data']['session_id'], driver.call(reply['data']['session_id'], 'snapshot', 'snapshot'), fake

    def test_permission_dialog_accepts_deny_and_needs_consent_to_grant(self):
        session, snap, fake = self.permission_dialog()
        self.assertFalse(snap['data']['in_app'])
        self.assertEqual(driver.call(session, 'tap', 'tap', self.ref(snap, 'Allow'))['error']['code'], 'PERMISSION_CHOICE')
        self.assertEqual(driver.call(session, 'tap', 'tap', self.ref(snap, 'Allow Twomi UAT to send you notifications?'))['error']['code'], 'APP_BOUNDARY')
        fake.queue.append(screen(button('Login')))
        denied = driver.call(session, 'tap', 'tap', self.ref(snap, 'Don’t allow'))
        self.assertTrue(denied['ok'], denied)
        self.assertEqual(fake.calls[-1][1].label, 'Don’t allow')
        self.assertEqual(driver.sessions()[0]['actions'], 1)
        session, snap, fake = self.permission_dialog(allow_consent=True, serial='fake-2')
        self.assertTrue(driver.call(session, 'tap', 'tap', self.ref(snap, 'Allow'))['ok'])

    def test_dismiss_controls_pass_the_swipe_instruction_guard(self):
        # Twomi's "What's new" sheet (2026-11-27) shows "Swipe up for more" next to its Close button.
        reply, fake = self.start(screen(button('Close'), button('Next'), text="WHAT'S NEW · Swipe up for more · Next"))
        session = reply['data']['session_id']
        self.assertEqual(driver.call(session, 'tap', 'tap', self.ref(reply, 'Next'))['error']['code'], 'SWIPE_INSTRUCTION')
        self.assertTrue(driver.call(session, 'tap', 'tap', self.ref(reply, 'Close'))['ok'])

    def test_paywall_and_upgrade_controls_are_refused_without_allow_purchase(self):
        # Twomi's exclusive video (2026-11-27): "View Now" on "Exclusive Content" spends tickets.
        reply, fake = self.start(screen(button('View Now'), button('Upgrade'), button('See plans'), text='mimi · Exclusive Content · View Now'), allow_purchase=False)
        session = reply['data']['session_id']
        for label in ('View Now', 'Upgrade', 'See plans'):
            self.assertEqual(driver.call(session, 'tap', 'tap', self.ref(reply, label))['error']['code'], 'CONSEQUENTIAL_CONTROL', label)
        self.assertFalse(any(call[0] == 'tap' for call in fake.calls))
        # Twomi UAT (2026-11-30): "Unlock exclusive content and enjoy more! · View More" on an exclusive video.
        more, _ = self.start(screen(button('View More'), text='Fienza · Unlock exclusive content\nand enjoy more! · View More'), serial='fake-3', allow_purchase=False)
        self.assertEqual(driver.call(more['data']['session_id'], 'tap', 'tap', self.ref(more, 'View More'))['error']['code'], 'CONSEQUENTIAL_CONTROL')
        free, _ = self.start(screen(button('View Now'), text='Recipes · View Now'), serial='fake-2', allow_purchase=False)
        self.assertTrue(driver.call(free['data']['session_id'], 'tap', 'tap', self.ref(free, 'View Now'))['ok'])

    def test_in_app_purchases_are_allowed_by_default(self):
        # Runs target test builds: Twomi UAT credits (2026-12-03, "Generate and post, 1") are test data.
        reply, fake = self.start(screen(button('Buy now'), button('Subscribe'), button('View Now'), button('Upgrade'),
                                        text='Exclusive Content · 34 tickets'))
        session = reply['data']['session_id']
        self.assertIs(reply['data']['allow_purchase'], True)
        for label in ('Buy now', 'Subscribe', 'View Now', 'Upgrade'):
            self.assertTrue(driver.call(session, 'tap', 'tap', self.ref(reply, label))['ok'], label)

    def test_transfer_and_withdraw_follow_allow_transfer(self):
        allowed, _ = self.start(screen(button('Withdraw'), button('Transfer coins')))
        self.assertIs(allowed['data']['allow_transfer'], True)
        for label in ('Withdraw', 'Transfer coins'):
            self.assertTrue(driver.call(allowed['data']['session_id'], 'tap', 'tap', self.ref(allowed, label))['ok'], label)
        refused, fake = self.start(screen(button('Withdraw'), button('Transfer coins')), serial='fake-2', allow_transfer=False)
        for label in ('Withdraw', 'Transfer coins'):
            error = driver.call(refused['data']['session_id'], 'tap', 'tap', self.ref(refused, label))['error']
            self.assertEqual(error['code'], 'CONSEQUENTIAL_CONTROL', label)
            self.assertIn('allow_transfer=true', error['suggestion'])
        self.assertFalse(any(call[0] == 'tap' for call in fake.calls))

    def test_account_deletion_is_allowed_by_default_and_can_be_refused(self):
        allowed, fake = self.start(screen(button('Delete account')))
        self.assertIs(allowed['data']['allow_delete_account'], True)
        self.assertTrue(driver.call(allowed['data']['session_id'], 'tap', 'tap', self.ref(allowed, 'Delete account'))['ok'])
        refused, _ = self.start(screen(button('Delete my account')), serial='fake-2', allow_delete_account=False)
        error = driver.call(refused['data']['session_id'], 'tap', 'tap', self.ref(refused, 'Delete my account'))['error']
        self.assertEqual(error['code'], 'CONSEQUENTIAL_CONTROL')
        self.assertIn('allow_delete_account=true', error['suggestion'])

    def test_sandbox_store_sheet_follows_allow_store_checkout(self):
        sheet = screen(button('Purchase'), button('Cancel'), text='App Store · [Environment: Sandbox] · 100 Coins · Purchase')
        allowed, _ = self.start(sheet)
        self.assertIs(allowed['data']['allow_store_checkout'], True)
        self.assertTrue(driver.call(allowed['data']['session_id'], 'tap', 'tap', self.ref(allowed, 'Purchase'))['ok'])
        refused, _ = self.start(sheet, serial='fake-2', allow_store_checkout=False)
        session = refused['data']['session_id']
        error = driver.call(session, 'tap', 'tap', self.ref(refused, 'Purchase'))['error']
        self.assertEqual(error['code'], 'STORE_CHECKOUT')
        self.assertIn('allow_store_checkout=true', error['suggestion'])
        self.assertTrue(driver.call(session, 'tap', 'tap', self.ref(refused, 'Cancel'))['ok'])

    def test_google_play_sheet_is_reachable_only_with_a_test_card(self):
        test_card = screen(button('Buy'), text='Google Play · 100 Coins · Test card, always approves · Buy')
        reply, fake = self.start(screen(button('Buy coins')))
        fake.queue.append(test_card)
        tapped = driver.call(reply['data']['session_id'], 'tap', 'tap', self.ref(reply, 'Buy coins'))
        self.assertTrue(tapped['ok'], tapped)
        fake.package = 'com.android.vending'
        snap = driver.call(reply['data']['session_id'], 'snapshot', 'snapshot')
        self.assertTrue(driver.call(reply['data']['session_id'], 'tap', 'tap', self.ref(snap, 'Buy'))['ok'])
        # A real card: the "test account" assumption failed, so Scout stays out of the billing app.
        real, fake2 = self.start(screen(button('Buy coins')), serial='fake-2')
        fake2.queue.append(screen(button('Buy'), text='Google Play · 100 Coins · Visa ···· 4242 · Buy'))
        driver.call(real['data']['session_id'], 'tap', 'tap', self.ref(real, 'Buy coins'))
        fake2.package = 'com.android.vending'
        snap = driver.call(real['data']['session_id'], 'snapshot', 'snapshot')
        refused = driver.call(real['data']['session_id'], 'tap', 'tap', self.ref(snap, 'Buy'))
        self.assertEqual(refused['error']['code'], 'APP_BOUNDARY')

    def test_changes_reply_lists_only_what_changed_and_old_refs_still_work(self):
        reply, fake = self.start(screen(button('Comments'), button('Like, 0 likes'), button('Share'), text='emma · 0'), reply_detail='changes')
        self.assertEqual(reply['data']['reply_detail'], 'changes')
        session = reply['data']['session_id']
        share = self.ref(reply, 'Share')
        fake.queue.append(screen(button('Comments'), button('Like, 1 likes'), button('Share'), button('Close sheet'), text='emma · 1 · Comments'))
        tapped = driver.call(session, 'tap', 'tap', self.ref(reply, 'Like, 0 likes'))
        changes = tapped['data']['snapshot']['changes']
        self.assertEqual(sorted(n['label'] for n in changes['added']), ['Close sheet', 'Like, 1 likes'])
        self.assertEqual([r['label'] for r in changes['removed']], ['Like, 0 likes'])
        self.assertEqual(changes['unchanged'], 2)
        self.assertIn('1', changes['text_added'])
        self.assertNotIn('elements', tapped['data']['snapshot'])
        self.assertTrue(driver.call(session, 'tap', 'tap', share)['ok'], 'An unchanged control keeps its earlier ref.')

    def test_changes_reply_falls_back_to_the_full_screen_when_that_is_smaller(self):
        # Twomi's promo popup (2026-11-27) replaced the whole screen; listing every removed control was the larger reply.
        reply, fake = self.start(screen(*[button(f'Control {i}') for i in range(15)]), reply_detail='changes')
        fake.queue.append(screen(button('Not now'), button('Create my world')))
        tapped = driver.call(reply['data']['session_id'], 'tap', 'tap', self.ref(reply, 'Control 3'))
        self.assertIn('elements', tapped['data']['snapshot'])
        self.assertNotIn('changes', tapped['data']['snapshot'])

    def test_session_counts_tree_reads_and_images_viewed(self):
        reply, fake = self.start(screen(button('Continue')))
        session = reply['data']['session_id']
        fake.queue.append(screen(button('Done')))
        driver.call(session, 'tap', 'tap', self.ref(reply, 'Continue'))
        driver.call(session, 'snapshot', 'snapshot')
        driver.screenshot(session)  # evidence only: the host gets no pixels
        ended, result = self.result_of(session)
        self.assertEqual((ended['tree_reads'], ended['images_viewed']), (3, 0))
        self.assertEqual((result['device_info']['tree_reads'], result['device_info']['images_viewed']), ('3', '0'))

    def test_viewing_an_image_needs_a_reason_and_is_recorded(self):
        reply, fake = self.start(screen(button('Continue')))
        session = reply['data']['session_id']
        with self.assertRaises(driver.DriverError) as raised:
            driver.screenshot(session, view=True)
        self.assertEqual(raised.exception.code, 'INVALID_ARGS')
        driver.screenshot(session, view=True, reason='The icon has no label')
        driver.note_image_viewed(reply['data']['run_id'])
        driver.note_image_viewed('some-other-run')
        ended, result = self.result_of(session)
        self.assertEqual(ended['images_viewed'], 2)
        self.assertEqual([step.get('reason') for step in result['steps'] if step.get('note') == 'image viewed by host'], ['The icon has no label'])

    def test_mobile_screenshot_returns_pixels_only_on_request(self):
        from scout_mobile import mcp_server
        reply, fake = self.start(screen(button('Continue')))
        session = reply['data']['session_id']
        saved = mcp_server.mobile_screenshot(session)
        self.assertFalse(saved['image_returned'])
        self.assertRegex(saved['screenshot'], r'^\d{3}\.png$')
        self.assertIsInstance(mcp_server.mobile_screenshot(session, view=True, reason='Compare icon style'), mcp_server.Image)
        driver.end(session)

    def test_withheld_screenshot_says_why(self):
        reply, fake = self.start(screen(field('Write a comment', focused=True)))
        with self.assertRaises(driver.DriverError) as raised:
            driver.screenshot(reply['data']['session_id'])
        self.assertIn('text field has focus', raised.exception.message)

    def test_a_focused_field_is_captured_once_the_keyboard_is_closed(self):
        reply, fake = self.start(screen(field('Ask anything', focused=True)))
        keyboard = {'up': True}
        fake.keyboard_shown = lambda: keyboard['up']
        fake.hide_keyboard = lambda field=None: (fake.calls.append(('hide_keyboard',)), keyboard.update(up=False))
        name, _ = driver.screenshot(reply['data']['session_id'])
        self.assertTrue(name.endswith('.png'))
        self.assertIn(('hide_keyboard',), fake.calls)
        # Unknown keyboard state: still withheld, and nothing is sent to the device.
        reply, fake = self.start(screen(field('Ask anything', focused=True)), serial='fake-2')
        fake.keyboard_shown = lambda: None
        with self.assertRaises(driver.DriverError):driver.screenshot(reply['data']['session_id'])
        self.assertNotIn(('hide_keyboard',), fake.calls)

    CHAT = staticmethod(lambda: screen(button('Show messages'), field('Ask anything…', focused=True), button('Send')))
    CHAT_DOWN = staticmethod(lambda: screen(button('Show messages'), field('Ask anything…', bounds=(0, 2000, 1000, 2100), focused=True), button('Send')))
    INBOX = staticmethod(lambda: screen(button('Inbox'), button('Conversations'), button('Sora')))

    def review_case(self):
        return [self.cover(self.point('dot', 'A small red dot is shown next to Show messages', method='classification'))]

    def evidence_keyboard(self, fake, readings, after=None):
        """keyboard_shown answers from `readings` (then its last value); hide_keyboard records the call and shows `after`."""
        readings = list(readings)
        fake.keyboard_shown = lambda: readings.pop(0) if len(readings) > 1 else readings[0]
        def hide(field=None):
            fake.calls.append(('hide_keyboard',))
            if after is not None:fake.current = after
            readings[:] = [False]
        fake.hide_keyboard = hide

    def test_evidence_presses_back_only_while_the_keyboard_is_up(self):
        with patch_driver('KEYBOARD_SETTLE_SECONDS', 0):
            # Keyboard up on both reads: Back closes it, the chat stays, and the check is kept on the chat.
            reply, fake = self.start(self.CHAT(), covers=self.review_case())
            self.evidence_keyboard(fake, [True, True], after=self.CHAT_DOWN())
            checked = driver.call(reply['data']['session_id'], 'check', 'check', 'dot', '', case_id=self.CASE)['data']
            self.assertEqual(fake.calls.count(('hide_keyboard',)), 1)
            self.assertEqual(checked['verdict'], 'needs_review')
            self.assertTrue(checked['screenshot'])
            self.assertIn('Ask anything', json.dumps(checked['snapshot']))
            # Keyboard already down: no Back at all, and the screen is captured as it is.
            reply, fake = self.start(self.CHAT_DOWN(), serial='fake-2', covers=self.review_case())
            self.evidence_keyboard(fake, [False])
            checked = driver.call(reply['data']['session_id'], 'check', 'check', 'dot', '', case_id=self.CASE)['data']
            self.assertNotIn(('hide_keyboard',), fake.calls)
            self.assertNotIn(('back',), fake.calls)
            self.assertEqual(checked['verdict'], 'needs_review')
            self.assertTrue(checked['screenshot'])

    def test_a_keyboard_that_closes_itself_gets_no_back(self):
        # Up at the first read, down a moment later (the app closed it after Send): Scout presses nothing.
        with patch_driver('KEYBOARD_SETTLE_SECONDS', 0):
            reply, fake = self.start(self.CHAT(), covers=self.review_case())
            self.evidence_keyboard(fake, [True, False], after=self.INBOX())
            checked = driver.call(reply['data']['session_id'], 'check', 'check', 'dot', '', case_id=self.CASE)['data']
        self.assertNotIn(('hide_keyboard',), fake.calls)
        self.assertEqual(checked['verdict'], 'needs_review')

    def test_a_back_that_leaves_the_screen_is_never_judged(self):
        # The device still said the keyboard was up, but Back reached the app and the chat went to Inbox.
        with patch_driver('KEYBOARD_SETTLE_SECONDS', 0):
            reply, fake = self.start(self.CHAT(), covers=self.review_case())
            session = reply['data']['session_id']
            self.evidence_keyboard(fake, [True, True], after=self.INBOX())
            refused = driver.call(session, 'check', 'check', 'dot', '', case_id=self.CASE)
        self.assertFalse(refused['ok'])
        self.assertEqual(refused['error']['code'], 'KEYBOARD_LEFT_SCREEN')
        self.assertEqual(refused['error']['disposition'], {'delivery': 'delivered', 'retry': 'never'})
        self.assertIn('Inbox', json.dumps(refused['error'].get('snapshot', refused)))
        ended, _ = self.covered(session)
        steps = json.loads((self.root / 'runner-output' / ended['run_id'] / 'trace.json').read_text())
        hidden = [s for s in steps if s.get('operation') == 'HIDE_KEYBOARD']
        self.assertEqual(len(hidden), 1)
        self.assertTrue(hidden[0]['left_screen'])
        self.assertFalse(any(s.get('operation') == 'CHECK' for s in steps))

    def result_of(self, session):
        ended = driver.end(session)['data']
        return ended, json.loads((self.root / 'runner-output' / ended['run_id'] / 'result.json').read_text())

    def test_satisfied_checks_end_the_session_passed_with_checkpoint_evidence(self):
        reply, fake = self.start(screen(button('Elsa'), text='Elsa · Just now · Scout timestamp test'))
        session = reply['data']['session_id']
        checked = driver.call(session, 'check', 'check', 'just_now', 'text_present', 'Just now', None, True, 'Scout timestamp test')
        self.assertEqual(checked['data']['verdict'], 'satisfied')
        ended, result = self.result_of(session)
        self.assertEqual((result['status'], result['reason_code']), ('Passed', 'verified'))
        self.assertEqual(result['checkpoint_results'][0]['verdict'], 'satisfied')
        self.assertEqual(ended['typed_path']['checkpoints'][0]['method'], 'text_present')
        self.assertEqual(ended['checks'][0]['verdict'], 'satisfied')

    CASE = '22222222-2222-4222-8222-222222222222'

    def cover(self, *checkpoints, **extra):
        return {'id': self.CASE, 'workspace_id': 'w', 'revision': 3, 'title': 'TC06', 'checkpoints': list(checkpoints), **extra}

    @staticmethod
    def point(identity, expected, method='text_present', required=True, **extra):
        return {'id': identity, 'expected': expected, 'scope': 'during_run', 'required': required, 'method': method, **extra}

    def covered(self, session):
        ended = driver.end(session)['data']
        saved = json.loads((self.root / 'runner-output' / ended['run_id'] / 'result.json').read_text())
        return ended, saved

    def test_covered_case_passes_only_on_all_its_required_checkpoints(self):
        for checked, status in ((['a'], 'Inconclusive'), (['a', 'b'], 'Passed')):
            reply, _ = self.start(screen(button('Save'), text='Highlight · Live'),
                                  covers=[self.cover(self.point('a', 'Highlight'), self.point('b', 'Live'), self.point('c', 'Gone', required=False))])
            session = reply['data']['session_id']
            for identity in checked:
                self.assertEqual(driver.call(session, 'check', 'check', identity, '', case_id=self.CASE)['data']['verdict'], 'satisfied')
            ended, saved = self.covered(session)
            self.assertEqual((ended['covered_cases'][0]['status'], ended['status']), (status, status))
            case = saved['covered_cases'][0]
            self.assertEqual((case['revision'], case['status'], len(case['checkpoint_results'])), (3, status, 3))
            self.assertEqual(saved['checkpoints'], [])

    def test_covered_case_fails_on_a_violated_checkpoint(self):
        reply, _ = self.start(screen(button('Save'), text='Live'), covers=[self.cover(self.point('a', 'Highlight'))])
        session = reply['data']['session_id']
        driver.call(session, 'check', 'check', 'a', '', case_id=self.CASE)
        self.assertEqual(self.covered(session)[0]['covered_cases'][0]['status'], 'Failed')

    def test_covered_case_checks_cannot_be_loosened_or_borrowed(self):
        reply, _ = self.start(screen(button('Save'), text='Highlight'), covers=[self.cover(
            self.point('a', 'Highlight'), self.point('ai', 'Looks right', 'classification'), self.point('gone', 'Old', 'text_absent'))])
        session = reply['data']['session_id']
        def code(*args, **kwargs):return driver.call(session, 'check', 'check', *args, **kwargs)['error']['code']
        self.assertEqual(code('a', 'text_present', 'High', case_id=self.CASE), 'INVALID_ARGS')
        self.assertEqual(code('a', '', case_id='other'), 'INVALID_ARGS')
        self.assertEqual(code('missing', '', case_id=self.CASE), 'INVALID_ARGS')
        ai = driver.call(session, 'check', 'check', 'ai', '', case_id=self.CASE)['data']
        self.assertEqual(ai['verdict'], 'needs_review')
        review = lambda verdict='satisfied', reason='The card shows the expected story tag.':driver.call(session, 'review_check', 'review_check', self.CASE, 'ai', verdict, reason)
        self.assertEqual(review()['error']['code'], 'NOT_VIEWED')
        driver.note_image_viewed(ai['run_id'], ai['screenshot'])
        self.assertEqual(review(reason='ok')['error']['code'], 'INVALID_ARGS')
        self.assertEqual(review()['data']['judged_by'], 'assistant')
        self.assertEqual(code('gone', '', case_id=self.CASE), 'INVALID_ARGS')
        self.assertTrue(driver.call(session, 'check', 'check', 'gone', '', case_id=self.CASE, context_text='Highlight')['ok'])
        # The session's own check of the same text does not count for the case.
        self.assertTrue(driver.call(session, 'check', 'check', 'a', 'text_present', 'Highlight')['ok'])
        ended, saved = self.covered(session)
        self.assertEqual(ended['covered_cases'][0]['status'], 'Inconclusive')
        verdicts = {item['id']: item['verdict'] for item in saved['covered_cases'][0]['checkpoint_results']}
        self.assertEqual(verdicts, {'a': 'not_reached', 'ai': 'satisfied', 'gone': 'satisfied'})
        self.assertIn('Judged by the assistant from screenshots, not by Scout: ai', saved['covered_cases'][0]['notes'])

    def test_described_checkpoint_is_reviewed_never_judged_by_a_model(self):
        reply, _ = self.start(screen(button('Save'), text='Almost there'), covers=[self.cover(self.point('ai', 'The story card shows', 'classification'))])
        session = reply['data']['session_id']
        wrong = driver.call(session, 'check', 'check', 'ai', '', case_id=self.CASE, context_text='Make Mio yours')['data']
        self.assertEqual(wrong['verdict'], 'not_observable')
        # Nothing was kept for review on the wrong screen.
        self.assertEqual(driver.call(session, 'review_check', 'review_check', self.CASE, 'ai', 'satisfied', 'The story card is shown.')['error']['code'], 'INVALID_ARGS')
        kept = driver.call(session, 'check', 'check', 'ai', '', case_id=self.CASE)['data']
        self.assertEqual(kept['verdict'], 'needs_review')
        # Unreviewed, the case cannot pass.
        self.assertEqual(self.covered(session)[0]['covered_cases'][0]['status'], 'Inconclusive')

    def jev_says(self, noul):
        answer = {'pass': noul is not None and noul >= 0.8, 'noul': noul, 'model': 'jev-test', 'note': 'synthetic'}
        return patch.object(image_judge, 'judge', lambda image, expected, title: answer)

    def test_confident_jev_passes_a_described_checkpoint(self):
        reply, _ = self.start(screen(button('Save'), text='Almost there'), covers=[self.cover(self.point('ai', 'The story card shows', 'classification'))])
        session = reply['data']['session_id']
        with self.jev_says(0.93):
            kept = driver.call(session, 'check', 'check', 'ai', '', case_id=self.CASE)['data']
        self.assertEqual((kept['verdict'], kept['judged_by']), ('satisfied', 'jev'))
        self.assertIn('Passed by Jev', kept['next'])
        ended, saved = self.covered(session)
        self.assertEqual(ended['covered_cases'][0]['status'], 'Passed')
        result = saved['covered_cases'][0]['checkpoint_results'][0]
        self.assertEqual((result['judged_by'], result['confidence'], result['jev']['noul']), ('jev', 0.93, 0.93))
        self.assertIn('Passed by Jev from screenshots', saved['covered_cases'][0]['notes'])

    def test_unsure_or_negative_jev_leaves_it_to_the_assistant(self):
        for noul in (0.75, 0.02, None):
            reply, _ = self.start(screen(button('Save'), text='Almost there'), serial=f'fake-{noul}',
                                  covers=[self.cover(self.point('ai', 'The story card shows', 'classification'))])
            session = reply['data']['session_id']
            with self.jev_says(noul):
                kept = driver.call(session, 'check', 'check', 'ai', '', case_id=self.CASE)['data']
            self.assertEqual(kept['verdict'], 'needs_review')
            self.assertNotIn('judged_by', kept)
            self.assertEqual(self.covered(session)[0]['covered_cases'][0]['status'], 'Inconclusive')

    def test_assistant_can_overrule_a_jev_pass(self):
        reply, _ = self.start(screen(button('Save'), text='Almost there'), covers=[self.cover(self.point('ai', 'The story card shows', 'classification'))])
        session = reply['data']['session_id']
        with self.jev_says(0.9):
            kept = driver.call(session, 'check', 'check', 'ai', '', case_id=self.CASE)['data']
        driver.note_image_viewed(kept['run_id'], kept['screenshot'])
        overruled = driver.call(session, 'review_check', 'review_check', self.CASE, 'ai', 'violated', 'The card shows a loading skeleton, not the story.')['data']
        self.assertEqual((overruled['verdict'], overruled['judged_by']), ('violated', 'assistant'))
        self.assertEqual(self.covered(session)[0]['covered_cases'][0]['status'], 'Failed')

    def test_jev_answer_is_reported_in_batches_reviews_and_results(self):
        reply, _ = self.start(screen(button('Save'), text='Almost there'), covers=[self.cover(self.point('ai', 'The story card shows', 'classification'))])
        session = reply['data']['session_id']
        with self.jev_says(0.91):
            done = driver.call(session, 'batch', 'batch', [{'op': 'check', 'check_id': 'ai', 'case_id': self.CASE}])['data']
        step = done['results'][0]
        self.assertEqual((step['verdict'], step['judged_by'], step['jev']['noul']), ('satisfied', 'jev', 0.91))
        self.assertTrue(step['screenshot'])
        # Unsure: the reply still says what Jev answered, and the assistant's review keeps it.
        with self.jev_says(0.5):
            kept = driver.call(session, 'check', 'check', 'ai', '', case_id=self.CASE)['data']
        self.assertEqual((kept['verdict'], kept['jev']['noul']), ('needs_review', 0.5))
        driver.note_image_viewed(kept['run_id'], kept['screenshot'])
        driver.call(session, 'review_check', 'review_check', self.CASE, 'ai', 'satisfied', 'The story card shows the written story.')
        result = self.covered(session)[1]['covered_cases'][0]['checkpoint_results'][0]
        self.assertEqual((result['judged_by'], result['jev']['noul']), ('assistant', 0.5))

    def test_covered_case_without_checks_gets_no_result(self):
        reply, _ = self.start(screen(button('Save')), covers=[self.cover(self.point('a', 'Highlight'))])
        ended, saved = self.covered(reply['data']['session_id'])
        self.assertIn('Not recorded', ended['covered_cases'][0]['status'])
        self.assertNotIn('covered_cases', saved)

    def test_violated_required_check_fails_the_session(self):
        reply, fake = self.start(screen(button('Elsa'), text='Elsa · 2026-11-27 · Scout timestamp test'))
        session = reply['data']['session_id']
        self.assertEqual(driver.call(session, 'check', 'check', 'no_raw_date', 'text_absent', '2026-11-27', None, True, 'Scout timestamp test')['data']['verdict'], 'violated')
        _, result = self.result_of(session)
        self.assertEqual((result['status'], result['reason_code']), ('Failed', 'assertion_violated'))

    def test_missing_context_is_not_observable_never_a_failure(self):
        reply, fake = self.start(screen(button('Home'), text='Home · Short videos'))
        session = reply['data']['session_id']
        checked = driver.call(session, 'check', 'check', 'just_now', 'text_present', 'Just now', None, True, 'Scout timestamp test')
        self.assertEqual(checked['data']['verdict'], 'not_observable')
        _, result = self.result_of(session)
        self.assertEqual(result['status'], 'Inconclusive')
        self.assertNotEqual(result['reason_code'], 'exploration_only')

    def test_control_state_and_recheck_keeps_the_latest_verdict(self):
        login = lambda enabled: Element('1', 'control', 'Login', '', 'android.view.View', '', (0, 0, 100, 50), ('TAP',) if enabled else (), False, enabled=enabled)
        disabled = Screen('<hierarchy/>', [login(False)], 'Enter your password · Login', 'a', 1080, 2400)
        enabled = Screen('<hierarchy/>', [login(True)], 'Enter your password · Login', 'b', 1080, 2400)
        reply, fake = self.start(disabled)
        session = reply['data']['session_id']
        self.assertEqual(driver.call(session, 'check', 'check', 'login_enabled', 'control_state', 'Login', 'enabled')['data']['verdict'], 'violated')
        fake.current = enabled
        again = driver.call(session, 'check', 'check', 'login_enabled', 'control_state', 'Login', 'enabled')['data']
        self.assertEqual((again['verdict'], again['attempts']), ('satisfied', 2))
        redefined = driver.call(session, 'check', 'check', 'login_enabled', 'control_state', 'Login', 'disabled')
        self.assertEqual(redefined['error']['code'], 'INVALID_ARGS')
        self.assertEqual(self.result_of(session)[1]['status'], 'Passed')

    def test_absent_control_needs_context_and_is_drafted_as_final(self):
        reply, fake = self.start(screen(button('Back'), text='Ask anything'))
        session = reply['data']['session_id']
        check = lambda *context: driver.call(session, 'check', 'check', 'no_heart', 'control_state', 'Emotions', 'absent', True, *context)
        self.assertEqual(check()['error']['code'], 'INVALID_ARGS')
        self.assertEqual(check('Another screen')['data']['verdict'], 'not_observable')
        driver.call(session, 'check', 'check', 'heart', 'control_state', 'Emotions', 'absent', True, 'Ask anything')
        fake.current = screen(button('Emotions, NEW'), text='Ask anything')
        shown = driver.call(session, 'check', 'check', 'heart', 'control_state', 'Emotions', 'absent', True, 'Ask anything')['data']
        self.assertEqual((shown['verdict'], shown['attempts']), ('violated', 2))
        self.assertEqual({item['scope'] for item in driver._SESSIONS[session].typed_path()['checkpoints']}, {'final'})

    def test_check_polls_until_the_condition_holds(self):
        frames = iter([screen(button('Home'), text='Loading')] * 2 + [screen(button('Home'), text='Welcome back')] * 10)
        reply, fake = self.start(screen(button('Home'), text='Loading'))
        fake.observe = lambda retries=2: next(frames)
        checked = driver.call(session := reply['data']['session_id'], 'check', 'check', 'welcome', 'text_present', 'welcome', None, True, '', 3000, 50)
        self.assertEqual(checked['data']['verdict'], 'satisfied')
        self.assertGreaterEqual(checked['data']['polls'], 3)

    def test_checks_cannot_carry_credentials(self):
        reply, _ = self.start(screen(button('Home'), text='Home'))
        refused = driver.call(reply['data']['session_id'], 'check', 'check', 'email', 'text_present', 'tester@example.com')
        self.assertEqual(refused['error']['code'], 'INVALID_ARGS')

    def test_batch_runs_steps_by_label_and_stops_at_until_text(self):
        feed = [screen(button('Next'), text=f'Video {name}') for name in ('A', 'B', 'Exclusive C', 'D')]
        reply, fake = self.start(feed[0])
        fake.queue.extend(feed[1:])
        session = reply['data']['session_id']
        steps = [{'op': 'swipe', 'direction': 'up'}] * 5
        done = driver.call(session, 'batch', 'batch', steps, 'Exclusive')['data']
        self.assertEqual((done['completed'], done['stopped']), (2, 'until_text'))
        self.assertIn('Exclusive C', done['snapshot'].get('text', ''))
        fake.queue[:] = [screen(button('Done'), text='Next tapped')]  # Drop the frame the stopped batch never reached.
        tapped = driver.call(session, 'batch', 'batch', [{'op': 'tap', 'label': 'next'}, {'op': 'check', 'check_id': 'tapped', 'method': 'text_present', 'expected': 'Next tapped'}])
        self.assertTrue(tapped['ok'], tapped)
        self.assertEqual([r['op'] for r in tapped['data']['results']], ['tap', 'check'])
        self.assertEqual(tapped['data']['results'][1]['verdict'], 'satisfied')

    def test_batch_stops_at_the_first_failure_and_reports_what_ran(self):
        reply, fake = self.start(screen(button('Add'), button('Add', bounds=(0, 100, 100, 150)), button('Buy now'), text='Cart'), allow_purchase=False)
        session = reply['data']['session_id']
        failed = driver.call(session, 'batch', 'batch', [{'op': 'snapshot'}, {'op': 'tap', 'label': 'Buy now'}, {'op': 'back'}])
        self.assertEqual(failed['error']['code'], 'CONSEQUENTIAL_CONTROL')
        self.assertEqual(failed['error']['details']['failed_step'], 1)
        self.assertEqual([r['ok'] for r in failed['error']['details']['results']], [True, False])
        self.assertFalse(any(call[0] in {'tap', 'back'} for call in fake.calls))
        twins = driver.call(session, 'batch', 'batch', [{'op': 'tap', 'label': 'Add'}])
        self.assertEqual(twins['error']['code'], 'AMBIGUOUS_TARGET')
        self.assertEqual(driver.call(session, 'batch', 'batch', [{'op': 'launch'}])['error']['code'], 'INVALID_ARGS')

    def test_replies_and_trace_carry_the_device_clock(self):
        reply, fake = self.start(screen(button('Continue')))
        clock = reply['data']['device_clock']
        self.assertEqual((clock['device_time'], clock['timezone']), ('2026-11-30T11:49:50+07:00', 'Asia/Ho_Chi_Minh'))
        self.assertIsInstance(clock['offset_from_host_s'], int)
        self.assertEqual(reply['data']['snapshot']['device_time'], '2026-11-30T11:49:50+07:00')
        fake.clock = '2026-11-30T11:50:51+07:00'
        fake.queue.append(screen(button('Done')))
        tapped = driver.call(reply['data']['session_id'], 'tap', 'tap', self.ref(reply, 'Continue'))
        self.assertEqual(tapped['data']['snapshot']['device_time'], '2026-11-30T11:50:51+07:00')
        checked = driver.call(reply['data']['session_id'], 'check', 'check', 'done', 'text_present', 'Done')
        ended = driver.end(reply['data']['session_id'])['data']
        trace = json.loads((self.root / 'runner-output' / ended['run_id'] / 'trace.json').read_text())
        self.assertTrue(all(entry.get('device_time') for entry in trace if entry.get('driver')))
        self.assertEqual(checked['data']['snapshot']['device_time'], '2026-11-30T11:50:51+07:00')

    def test_an_unreadable_clock_never_fails_an_action(self):
        reply, fake = self.start(screen(button('Continue')))
        fake.clock = DeviceError('adb date failed')
        fake.queue.append(screen(button('Done')))
        tapped = driver.call(reply['data']['session_id'], 'tap', 'tap', self.ref(reply, 'Continue'))
        self.assertTrue(tapped['ok'], tapped)
        self.assertIsNone(tapped['data']['snapshot']['device_time'])

    CA5861_EN = [{'under': '1m', 'text': 'Just now'}, {'under': '1h', 'text': '{minutes}m'}, {'under': '24h', 'text': '{hours}h'},
                 {'under': '7d', 'text': '{days}d'}, {'same_year': True, 'text': '{MM}-{dd}'}, {'text': '{yyyy}-{MM}-{dd}'}]

    def test_text_matches_checks_a_format_and_near_text_ties_it_to_its_row(self):
        reply, fake = self.start(screen(button('Reply'), text='Lorna · 09-29 · @star_mimi_123 · Reply · 0 · Enni · 2026-09-29 · @rock_123 · Reply · 0'))
        session = reply['data']['session_id']
        self.assertEqual(driver.call(session, 'check', 'check', 'mm_dd', 'text_matches', r'^\d{2}-\d{2}$|· \d{2}-\d{2} ·')['data']['verdict'], 'satisfied')
        lorna = driver.call(session, 'check', 'check', 'lorna_mm_dd', 'text_matches', r'(^|\D)\d{2}-\d{2}(\D|$)', None, True, '', 0, 250, 'Lorna')['data']
        self.assertEqual(lorna['verdict'], 'satisfied')
        # Enni's row shows a raw yyyy-MM-dd date; near_text keeps Lorna's correct label from hiding it.
        enni = driver.call(session, 'check', 'check', 'enni_raw_date_found', 'text_matches', r'\d{4}-\d{2}-\d{2}', None, True, '', 0, 250, 'Enni')['data']
        self.assertEqual(enni['verdict'], 'satisfied', 'The raw date sits next to Enni.')
        absent = driver.call(session, 'check', 'check', 'gone', 'text_present', 'x', None, True, '', 0, 250, 'Nobody')['data']
        self.assertEqual(absent['verdict'], 'not_observable')
        bad = driver.call(session, 'check', 'check', 'evil', 'text_matches', '(a+)+')
        self.assertEqual(bad['error']['code'], 'INVALID_ARGS')

    def test_time_label_reads_the_device_clock_against_the_rules(self):
        reply, fake = self.start(screen(button('Reply'), text='Elsa · 1m · Scout timestamp test · Reply'))
        session = reply['data']['session_id']
        fake.clock = '2026-11-27T11:47:23+07:00'
        posted = '2026-11-27T11:45:58+07:00'
        one_minute = driver.call(session, 'check', 'check', 'age_label', 'time_label', '', None, True, '', 0, 250, 'Scout timestamp test', posted, self.CA5861_EN)['data']
        self.assertEqual((one_minute['verdict'], one_minute['accepted_labels']), ('satisfied', ['1m']))
        fake.current = screen(button('Reply'), text='Elsa · Just now · Scout timestamp test · Reply')
        stale = driver.call(session, 'check', 'check', 'age_label', 'time_label', '', None, True, '', 0, 250, 'Scout timestamp test', posted, self.CA5861_EN)['data']
        self.assertEqual((stale['verdict'], stale['attempts']), ('violated', 2))
        self.assertIn("expected '1m'", stale['reason'])

    def test_time_label_covers_boundaries_future_items_and_dates(self):
        from datetime import datetime
        rules = driver.parse_time_rules(self.CA5861_EN)
        now = datetime.fromisoformat('2026-11-27T11:47:23+07:00')
        label = lambda created: driver.time_label(rules, datetime.fromisoformat(created), now)
        self.assertEqual(label('2026-11-27T11:47:03+07:00'), 'Just now')
        self.assertEqual(label('2026-11-27T11:48:00+07:00'), 'Just now')  # Created "in the future": the device clock is behind.
        self.assertEqual(label('2026-11-27T08:40:00+07:00'), '3h')
        self.assertEqual(label('2026-11-20T11:47:24+07:00'), '6d')
        self.assertEqual(label('2026-09-25T04:55:00+00:00'), '09-25')
        self.assertEqual(label('2025-11-18T10:00:00+07:00'), '2025-11-18')
        self.assertEqual(label('2026-01-01T00:30:00+07:00'), '01-01')
        ja = driver.parse_time_rules([{'under': '1m', 'text': 'たった今'}, {'under': '1h', 'text': '{minutes}分前'}, {'text': '{yyyy}/{MM}/{dd}'}])
        self.assertEqual(driver.time_label(ja, datetime.fromisoformat('2026-11-27T11:42:23+07:00'), now), '5分前')
        # Within tolerance both sides of a boundary are accepted.
        reply, fake = self.start(screen(button('Reply'), text='Elsa · Just now · Scout timestamp test'))
        fake.clock = '2026-11-27T11:46:59+07:00'
        near = driver.call(reply['data']['session_id'], 'check', 'check', 'edge', 'time_label', '', None, True, '', 0, 250, 'Scout timestamp test', '2026-11-27T11:45:58+07:00', self.CA5861_EN)['data']
        self.assertEqual((near['verdict'], near['accepted_labels']), ('satisfied', ['Just now', '1m']))

    def test_time_label_inputs_are_validated_and_a_missing_clock_is_not_observable(self):
        reply, fake = self.start(screen(button('Reply'), text='Elsa · 1m · Scout timestamp test'))
        session = reply['data']['session_id']
        call = lambda since, rules, expected='': driver.call(session, 'check', 'check', 'age', 'time_label', expected, None, True, '', 0, 250, '', since, rules)
        self.assertEqual(call('2026-11-27T11:45:58', self.CA5861_EN)['error']['code'], 'INVALID_ARGS')  # No UTC offset.
        self.assertEqual(call('2026-11-27T11:45:58+07:00', [{'under': '1m', 'text': 'Just now'}])['error']['code'], 'INVALID_ARGS')  # No fallback rule.
        self.assertEqual(call('2026-11-27T11:45:58+07:00', [{'text': '{weeks}w'}])['error']['code'], 'INVALID_ARGS')
        self.assertEqual(call('2026-11-27T11:45:58+07:00', self.CA5861_EN, '1m')['error']['code'], 'INVALID_ARGS')
        fake.clock = DeviceError('no clock')
        unknown = call('2026-11-27T11:45:58+07:00', self.CA5861_EN)['data']
        self.assertEqual(unknown['verdict'], 'not_observable')

    def test_time_label_is_recorded_as_the_label_it_expected_and_left_out_of_the_draft(self):
        reply, fake = self.start(screen(button('Reply'), text='Elsa · 1m · Scout timestamp test'))
        session = reply['data']['session_id']
        fake.clock = '2026-11-27T11:47:23+07:00'
        driver.call(session, 'check', 'check', 'age', 'time_label', '', None, True, '', 0, 250, 'Scout timestamp test', '2026-11-27T11:45:58+07:00', self.CA5861_EN)
        driver.call(session, 'check', 'check', 'format', 'text_matches', r'\d+m', None, True, '', 0, 250, 'Scout timestamp test')
        ended, result = self.result_of(session)
        self.assertEqual(result['status'], 'Passed')
        recorded = {item['id']: item for item in result['checkpoint_results']}
        self.assertEqual((recorded['age']['method'], recorded['age']['expected']), ('text_present', '1m'))
        self.assertEqual(recorded['age']['accepted_labels'], ['1m'])
        self.assertEqual([item['id'] for item in ended['typed_path']['checkpoints']], ['format'])
        self.assertTrue(any('time_label' in line for line in ended['typed_path']['review']))

    COMMENT_XML = ('<hierarchy><node text="1 comment" displayed="true" bounds="[0,1140][1080,1200]"/>'
                   '<node text="Hilarious Dog" clickable="true" displayed="true" bounds="[175,1275][432,1377]"/>'
                   '<node text="CA-6026 retest" displayed="true" bounds="[175,1377][900,1402]"/>'
                   '<node text="Reply" clickable="true" displayed="true" bounds="[167,1402][302,1537]"/></hierarchy>')

    def comment_screen(self, xml=None):
        base = screen(button('Hilarious Dog', bounds=(175, 1275, 432, 1377)), button('Reply', bounds=(167, 1402, 302, 1537)),
                      text='1 comment · Hilarious Dog · CA-6026 retest · Reply')
        return Screen(xml or self.COMMENT_XML, base.elements, base.text, base.fingerprint, 1080, 2340)

    def test_long_press_on_visible_text_holds_its_centre_and_is_recorded(self):
        reply, fake = self.start(self.comment_screen())
        fake.queue.append(screen(button('Edit'), button('Delete'), button('Cancel')))
        session = reply['data']['session_id']
        pressed = driver.call(session, 'long_press', 'long_press', None, 'CA-6026 retest', 900)
        self.assertTrue(pressed['ok'], pressed)
        name, target, hold = fake.calls[-1]
        self.assertEqual((name, hold), ('long_press', 900))
        # A point of the text clear of Reply (167-302, from y 1402) and the name (to y 1377) plus their touch margins.
        x, y = target.center
        self.assertTrue(175 <= x < 900 and 1377 <= y < 1402, (x, y))
        for left, top, right, bottom in ((175, 1275, 432, 1377), (167, 1402, 302, 1537)):
            self.assertFalse(left - 24 <= x < right + 24 and top - 24 <= y < bottom + 24, (x, y))
        self.assertIsNotNone(self.ref(pressed, 'Delete'))
        ended, result = self.result_of(session)
        draft = ended['typed_path']['execution']
        press = next(action for action in draft['actions'] if action['operation'] == 'LONG_PRESS')
        self.assertEqual((press['selector'], press['hold_ms']), ({'text': 'CA-6026 retest'}, 900))
        self.assertIn('long_press', draft['required_capabilities'])
        from scout_mobile.contracts.execution_contract import validate_execution
        self.assertEqual(validate_execution(draft)['actions'][0]['operation'], 'LONG_PRESS')

    CHAT_XML = ('<hierarchy><node class="android.widget.FrameLayout" scrollable="true" bounds="[0,0][1080,2340]">'
                '<node class="android.view.View" scrollable="true" bounds="[0,880][1080,2000]">'
                '<node class="android.widget.TextView" text="Second message" bounds="[376,890][1024,990]"/></node>'
                '<node class="android.view.View" scrollable="true" bounds="[0,100][1080,300]">'
                '<node class="android.widget.TextView" text="Twice" bounds="[0,100][100,200]"/></node>'
                '<node class="android.view.View" bounds="[0,300][1080,400]"><node class="android.widget.TextView" text="Twice" bounds="[0,300][100,400]"/></node>'
                '</node></hierarchy>')

    def chat(self, xml=None):
        base = screen(button('Call', bounds=(0, 0, 100, 50)), text='Second message')
        return Screen(xml or self.CHAT_XML, base.elements, base.text, base.fingerprint, 1080, 2340)

    def test_swipe_on_text_stays_inside_its_scrollable_area(self):
        reply, fake = self.start(self.chat())
        session = reply['data']['session_id']
        swiped = driver.call(session, 'swipe', 'swipe', 'down', None, 'Second message')
        self.assertTrue(swiped['ok'], swiped)
        # The nearest area (y 880-2000), not the full screen around it.
        self.assertEqual(fake.calls[-1], ('swipe', 540, 1048, 540, 1832, 320))
        batch = driver.call(session, 'batch', 'batch', [{'op': 'swipe', 'direction': 'up', 'text': 'Second message'}])
        self.assertTrue(batch['ok'], batch)
        self.assertEqual(fake.calls[-1], ('swipe', 540, 1832, 540, 1048, 320))
        ended = driver.end(session)['data']
        self.assertTrue(any('no recorded target' in line for line in ended['typed_path']['unsupported']))

    def test_swipe_on_text_uses_the_ios_scroll_container(self):
        xml = ('<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" x="0" y="0" width="400" height="800">'
               '<XCUIElementTypeTable type="XCUIElementTypeTable" x="0" y="300" width="400" height="200">'
               '<XCUIElementTypeStaticText type="XCUIElementTypeStaticText" label="Hi" x="10" y="310" width="50" height="20"/>'
               '</XCUIElementTypeTable></XCUIElementTypeApplication></AppiumAUT>')
        from scout_mobile.devices.device import scroll_areas
        self.assertEqual(scroll_areas(self.chat(xml), 'Hi'), [(0, 300, 400, 500)])

    def test_swipe_on_text_never_guesses(self):
        reply, fake = self.start(self.chat())
        session = reply['data']['session_id']
        for text, code in (('Absent', 'NOT_FOUND'), ('Twice', 'AMBIGUOUS_TARGET'), ('  ', 'INVALID_ARGS')):
            self.assertEqual(driver.call(session, 'swipe', 'swipe', 'down', None, text)['error']['code'], code)
        both = driver.call(session, 'swipe', 'swipe', 'down', self.ref(reply, 'Call'), 'Second message')
        self.assertEqual(both['error']['code'], 'INVALID_ARGS')
        flat = self.chat(self.CHAT_XML.replace('scrollable="true"', 'scrollable="false"'))
        fake.current = flat
        self.assertEqual(driver.call(session, 'swipe', 'swipe', 'down', None, 'Second message')['error']['code'], 'UNSUPPORTED_ACTION')
        self.assertNotIn('swipe', [call[0] for call in fake.calls])

    def keyboard(self, fake, shown):
        """Give the fake an Appium-like keyboard that a tap opens."""
        state = {'shown': shown}

        class Remote:
            def is_keyboard_shown(self):return state['shown']
            def hide_keyboard(self):state['shown'] = False
        fake._call = lambda act: act(Remote())
        original = fake.tap

        def tap(target, screen=None):
            state['shown'] = True
            original(target, screen)
        fake.tap = tap
        return state

    def test_typing_closes_the_keyboard_unless_asked_to_keep_it(self):
        reply, fake = self.start(screen(field('Ask anything')))
        session, state = reply['data']['session_id'], self.keyboard(fake, True)
        fake.queue += [screen(field('Ask anything', value=value)) for value in ('one', 'two', 'three', 'four')]
        self.assertTrue(driver.call(session, 'type', 'type', self.ref(reply, 'Ask anything'), 'hello', None)['ok'])
        self.assertFalse(state['shown'])
        # The field still has focus, so typing alone would leave the keyboard closed: it is opened with one tap.
        kept = driver.call(session, 'type', 'type', self.ref(reply, 'Ask anything'), 'hello', None, True)
        self.assertTrue(kept['ok'], kept)
        self.assertTrue(state['shown'])
        self.assertEqual([call[0] for call in fake.calls].count('tap'), 1)
        again = driver.call(session, 'batch', 'batch', [{'op': 'type', 'label': 'Ask anything', 'text': 'more', 'keep_keyboard': True}])
        self.assertTrue(again['ok'], again)
        self.assertTrue(state['shown'])
        self.assertEqual([call[0] for call in fake.calls].count('tap'), 1)

    def test_long_press_on_text_refuses_when_every_point_is_within_a_controls_reach(self):
        covered = self.COMMENT_XML.replace('bounds="[175,1377][900,1402]"', 'bounds="[175,1377][300,1400]"')
        reply, fake = self.start(self.comment_screen(covered))
        refused = driver.call(reply['data']['session_id'], 'long_press', 'long_press', None, 'CA-6026 retest', 800)
        self.assertEqual(refused['error']['code'], 'TARGET_COVERED')
        self.assertNotIn('long_press', [call[0] for call in fake.calls])

    def test_long_press_by_ref_and_in_a_batch(self):
        reply, fake = self.start(self.comment_screen())
        session = reply['data']['session_id']
        pressed = driver.call(session, 'long_press', 'long_press', self.ref(reply, 'Hilarious Dog'), None, 800)
        self.assertTrue(pressed['ok'], pressed)
        self.assertEqual(fake.calls[-1][0], 'long_press')
        batch = driver.call(session, 'batch', 'batch', [{'op': 'long_press', 'text': 'CA-6026 retest', 'hold_ms': 700}])
        self.assertTrue(batch['ok'], batch)
        self.assertEqual(fake.calls[-1][2], 700)

    def test_long_press_never_guesses_and_keeps_the_tap_guards(self):
        twice = self.COMMENT_XML.replace('</hierarchy>', '<node text="CA-6026 retest" displayed="true" bounds="[175,1600][900,1625]"/></hierarchy>')
        reply, fake = self.start(self.comment_screen(twice))
        session = reply['data']['session_id']
        ambiguous = driver.call(session, 'long_press', 'long_press', None, 'CA-6026 retest', 800)
        self.assertEqual(ambiguous['error']['code'], 'AMBIGUOUS_TARGET')
        self.assertEqual(driver.call(session, 'long_press', 'long_press', None, 'Not on screen', 800)['error']['code'], 'NOT_FOUND')
        self.assertEqual(driver.call(session, 'long_press', 'long_press', None, None, 800)['error']['code'], 'INVALID_ARGS')
        self.assertEqual(driver.call(session, 'long_press', 'long_press', None, '1 comment', 50)['error']['code'], 'INVALID_ARGS')
        self.assertNotIn('long_press', [call[0] for call in fake.calls])
        reply, fake = self.start(screen(button('Buy now')), serial='fake-2', allow_purchase=False)
        risky = driver.call(reply['data']['session_id'], 'long_press', 'long_press', self.ref(reply, 'Buy now'), None, 800)
        self.assertEqual(risky['error']['code'], 'CONSEQUENTIAL_CONTROL')
        self.assertNotIn('long_press', [call[0] for call in fake.calls])

    def test_unknown_session_and_ended_session(self):
        self.assertEqual(driver.call('dmissing', 'snapshot', 'snapshot')['error']['code'], 'SESSION_NOT_FOUND')


class DriverBlockTests(DriverTests.__bases__[0]):
    """A setup block replayed inside a driver session (synthetic device)."""
    setUp = DriverTests.setUp
    end_all = DriverTests.end_all
    start = DriverTests.start

    def save(self, name, actions, after='', ends='Step 1 of 3', params=None):
        from scout_mobile.contracts import setup_blocks
        setup_blocks.save({'name': name, 'platform': 'Android', 'package': PACKAGE, 'starts_from': 'anywhere', 'ends_on': 'there',
                           'ends_on_text': ends, 'after': after, 'params': params or [], 'actions': actions}, 0)

    def tap(self, i, label, **extra):
        return {'id': i, 'operation': 'TAP', 'package': PACKAGE, 'selector': {'text': label}, **extra}

    @staticmethod
    def xml_screen(*labels, text=''):
        """A screen whose hierarchy holds real clickable nodes, so typed selectors resolve as on a device."""
        base = screen(*[button(label, bounds=(0, 100 * i, 500, 100 * i + 80)) for i, label in enumerate(labels)], text=text)
        nodes = ''.join(f'<node class="android.widget.Button" text="{label}" clickable="true" enabled="true" bounds="[0,{100 * i}][500,{100 * i + 80}]"/>'
                        for i, label in enumerate(labels))
        return Screen(f'<hierarchy>{nodes}</hierarchy>', base.elements, base.text, base.fingerprint + str(len(labels)), 1080, 2400)

    def blocks_dir(self):
        folder = self.root / 'blocks'
        patcher = patch.dict(os.environ, {'SCOUT_BLOCKS_DIR': str(folder)});patcher.start();self.addCleanup(patcher.stop)

    def test_block_replays_its_chain_in_the_session_and_reports_the_end_screen(self):
        self.blocks_dir()
        self.save('open', [self.tap('account', 'Account'), self.tap('skip', 'Close', optional=True, timeout_ms=200)], ends='Create')
        self.save('step1', [self.tap('create', 'Create')], after='open')
        reply, fake = self.start(self.xml_screen('Account'))
        fake.queue = [self.xml_screen('Create'), self.xml_screen('Next', text='Step 1 of 3')]
        session = reply['data']['session_id']
        done = driver.call(session, 'block', 'block', 'step1')['data']
        self.assertEqual((done['status'], done['chain'], done['replayed'], done['total']), ('Passed', ['open', 'step1'], 3, 3), done.get('stopped'))
        self.assertTrue(done['reached_end_screen'])
        self.assertIn('Next', [node.get('label') for node in done['snapshot']['elements']])
        ended = driver.end(session)['data']
        trace = json.loads((self.root / 'runner-output' / ended['run_id'] / 'trace.json').read_text())
        steps = trace if isinstance(trace, list) else trace.get('steps') or trace.get('history')
        self.assertEqual([s.get('block') for s in steps if s.get('action_id')], ['open', 'open', 'step1'])
        self.assertTrue(any(s.get('operation') == 'BLOCK' and s.get('status') == 'Passed' for s in steps))
        path = ended['typed_path']['execution']
        self.assertEqual([(x['operation'], x.get('block')) for x in path['actions']], [('USE_BLOCK', 'open'), ('USE_BLOCK', 'step1')])
        self.assertIn('setup_blocks', path['required_capabilities'])

    def trace_steps(self, ended):
        trace = json.loads((self.root / 'runner-output' / ended['run_id'] / 'trace.json').read_text())
        return trace if isinstance(trace, list) else trace.get('steps') or trace.get('history')

    def test_resume_starts_after_the_furthest_block_already_on_screen(self):
        self.blocks_dir()
        self.save('open', [self.tap('account', 'Account', when={'param': 'style', 'not_equals': ['Other']})], ends='Create', params=[{'name': 'style', 'default': 'Anime'}])
        self.save('step1', [self.tap('create', 'Create')], after='open')
        reply, fake = self.start(self.xml_screen('Account'))
        fake.queue = [self.xml_screen('Create'), self.xml_screen('Next', text='Step 1 of 3')]
        first = driver.call(reply['data']['session_id'], 'block', 'block', 'step1')['data']
        self.assertEqual((first['status'], first['replayed']), ('Passed', 2))
        driver.end(reply['data']['session_id'])
        # The next case finds the app where the first block ended: only step1 is replayed.
        reply, fake = self.start(self.xml_screen('Create'))
        fake.queue = [self.xml_screen('Next', text='Step 1 of 3')]
        again = driver.call(reply['data']['session_id'], 'block', 'block', 'step1', None, None, '', True)['data']
        self.assertEqual((again['status'], again['replayed'], again['resumed_after']), ('Passed', 1, 'open'))
        self.assertIn('Changes made by hand', again['note'])
        driver.end(reply['data']['session_id'])
        # Other params than the last replay: nothing is skipped.
        reply, fake = self.start(self.xml_screen('Create'))
        fake.queue = [self.xml_screen('Next', text='Step 1 of 3')]
        other = driver.call(reply['data']['session_id'], 'block', 'block', 'step1', {'open': {'style': 'Chibi'}}, None, '', True)
        self.assertNotIn('resumed_after', other.get('data') or {})

    def test_a_stopped_replay_keeps_the_finished_blocks_for_resume(self):
        self.blocks_dir()
        self.save('open', [self.tap('account', 'Account')], ends='Create')
        self.save('step1', [self.tap('create', 'Create'), self.tap('next', 'Next')], after='open')
        reply, fake = self.start(self.xml_screen('Account'))
        fake.queue = [self.xml_screen('Create'), self.xml_screen('Create')]  # 'Next' never shows: step1 stops
        first = driver.call(reply['data']['session_id'], 'block', 'block', 'step1')['data']
        self.assertEqual(first['status'], 'Stopped')
        driver.end(reply['data']['session_id'])
        reply, fake = self.start(self.xml_screen('Create'))
        fake.queue = [self.xml_screen('Next'), self.xml_screen('Done', text='Step 1 of 3')]
        again = driver.call(reply['data']['session_id'], 'block', 'block', 'step1', None, None, '', True)['data']
        self.assertEqual(again.get('resumed_after'), 'open')

    def test_a_session_replays_many_blocks(self):
        from scout_mobile.contracts import setup_blocks
        self.blocks_dir()
        setup_blocks.save({'name': 'open_next', 'platform': 'Android', 'package': PACKAGE, 'starts_from': 'any', 'ends_on': 'Next', 'ends_on_text': 'Next',
                           'after': '', 'params': [], 'actions': [{'id': 'next', 'operation': 'TAP', 'package': PACKAGE, 'selector': {'text': 'Next'}}]}, 0)
        reply, fake = self.start(self.xml_screen('Next'))
        session = reply['data']['session_id']
        for _ in range(12):
            self.assertEqual(driver.call(session, 'block', 'block', 'open_next')['data']['status'], 'Passed')
        with patch_driver('MAX_BLOCKS', 12):
            refused = driver.call(session, 'block', 'block', 'open_next')['error']
        self.assertEqual((refused['code'], refused['suggestion']), ('ACTION_LIMIT', 'End this session and start a new one.'))

    def test_a_batch_saved_as_a_block_replays_for_the_next_tester(self):
        from scout_mobile.contracts import setup_blocks
        self.blocks_dir()
        reply, fake = self.start(self.xml_screen('Account'))
        fake.queue = [self.xml_screen('Create'), self.xml_screen('Next', text='Step 1 of 3')]
        session = reply['data']['session_id']
        steps = [{'op': 'tap', 'label': 'Account', 'wait_text': 'Create'}, {'op': 'read'}, {'op': 'tap', 'label': 'Create', 'wait_text': 'Step 1 of 3'}]
        done = driver.call(session, 'batch', 'batch', steps, None, {'name': 'open_create'})['data']
        self.assertEqual(done['saved_block']['name'], 'open_create', done.get('save_error'))
        block = setup_blocks.load('Android', PACKAGE, 'open_create')
        self.assertEqual([(a['operation'], a['selector']['text']) for a in block['actions']], [('TAP', 'Account'), ('TAP', 'Create')])
        self.assertEqual(block['ends_on_text'], 'Step 1 of 3')
        again = driver.call(session, 'batch', 'batch', [{'op': 'tap', 'label': 'Next'}], None, {'name': 'open_create', 'ends_on_text': 'Step 1 of 3'})['data']
        self.assertIn('already exists', again['save_error'])
        driver.end(session)
        reply, fake = self.start(self.xml_screen('Account'), serial='fake-2')
        fake.queue = [self.xml_screen('Create'), self.xml_screen('Next', text='Step 1 of 3')]
        replayed = driver.call(reply['data']['session_id'], 'block', 'block', 'open_create')['data']
        self.assertEqual((replayed['status'], replayed['replayed']), ('Passed', 2))

    def test_save_as_refuses_credentials_and_a_batch_that_stopped(self):
        self.blocks_dir()
        reply, fake = self.start(self.xml_screen('Account'))
        session = reply['data']['session_id']
        refused = driver.call(session, 'batch', 'batch', [{'op': 'type', 'label': 'Email', 'credential': 'email'}], None, {'name': 'login'})
        self.assertIn('credentials', refused['error']['message'])
        stopped = driver.call(session, 'batch', 'batch', [{'op': 'tap', 'label': 'Account', 'expect_text': 'Nowhere', 'expect_ms': 0}], None, {'name': 'x'})['data']
        self.assertIn('did not run to its end', stopped['save_error'])

    def test_a_route_run_in_two_sessions_is_suggested_for_saving(self):
        self.blocks_dir()
        steps = [{'op': 'tap', 'label': 'Account'}, {'op': 'tap', 'label': 'Create'}, {'op': 'tap', 'label': 'Next'}]
        replies = []
        for serial in ('fake-1', 'fake-2'):
            reply, fake = self.start(self.xml_screen('Account', 'Create', 'Next'), serial=serial)
            replies.append(driver.call(reply['data']['session_id'], 'batch', 'batch', steps)['data'])
            driver.end(reply['data']['session_id'])
        self.assertNotIn('suggest_save', replies[0])
        self.assertIn('2 sessions', replies[1]['suggest_save'])

    def test_an_optional_step_with_only_if_text_is_skipped_at_once(self):
        self.blocks_dir()
        self.save('step1', [self.tap('skip', 'Close', optional=True, timeout_ms=10000, only_if_text='Step 2 of 3'), self.tap('create', 'Create')])
        reply, fake = self.start(self.xml_screen('Create', text='Step 1 of 3'))
        started = time.monotonic()
        done = driver.call(reply['data']['session_id'], 'block', 'block', 'step1')['data']
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(done['status'], 'Passed', done.get('stopped'))
        steps = self.trace_steps(driver.end(reply['data']['session_id'])['data'])
        self.assertEqual([s.get('skip_reason') for s in steps if s.get('skipped')], ['only_if_text absent'])
        with self.assertRaisesRegex(Exception, 'only_if_text needs optional'):
            self.save('bad', [self.tap('x', 'Close', only_if_text='Step 2 of 3')])

    def test_a_replay_moves_on_once_the_next_control_is_on_the_changed_screen(self):
        self.blocks_dir()
        self.save('step1', [self.tap('account', 'Account'), self.tap('create', 'Create')])
        reply, fake = self.start(self.xml_screen('Account'))
        fake.settle_budget_seconds = 3
        fake.queue = [self.xml_screen('Create', text='Step 1 of 3')]
        started = time.monotonic()
        done = driver.call(reply['data']['session_id'], 'block', 'block', 'step1')['data']
        self.assertEqual(done['status'], 'Passed', done.get('stopped'))
        steps = self.trace_steps(driver.end(reply['data']['session_id'])['data'])
        first = next(s for s in steps if s.get('action_id') == 'step1.account')
        self.assertEqual(first['timings_ms']['settled'], 'next_ready')
        self.assertLess(first['timings_ms']['settle_ms'], 500)  # not the 3 s settle budget

    def test_batch_read_returns_a_passing_screens_text_and_expect_text_stops_on_a_surprise(self):
        reply, fake = self.start(screen(button('Edit'), text='Story one'))
        session = reply['data']['session_id']
        fake.queue = [screen(button('Try again'), text='Story two · Try again')]
        done = driver.call(session, 'batch', 'batch', [{'op': 'read', 'label': 'before'}, {'op': 'tap', 'label': 'Edit'}, {'op': 'read'}])['data']
        self.assertEqual([r.get('text') for r in done['results'] if r['op'] == 'read'], ['Story one', 'Story two · Try again'])
        self.assertEqual(done['results'][0]['label'], 'before')
        taps = len([c for c in fake.calls if c[0] == 'tap'])
        stopped = driver.call(session, 'batch', 'batch', [{'op': 'tap', 'label': 'Try again', 'expect_text': 'Step 3 of 3', 'expect_ms': 0}, {'op': 'back'}])['data']
        self.assertEqual((stopped['stopped'], stopped['completed']), ('expect_text', 1))
        self.assertEqual(stopped['results'][0]['code'], 'NOT_EXPECTED_SCREEN')
        self.assertEqual(len([c for c in fake.calls if c[0] in ('tap', 'back')]), taps)  # nothing was sent

    def test_an_optional_step_stops_waiting_once_the_screen_is_still(self):
        self.blocks_dir()
        self.save('step1', [self.tap('skip', 'Close', optional=True, timeout_ms=10000), self.tap('create', 'Create')])
        reply, fake = self.start(self.xml_screen('Create', text='Step 1 of 3'))
        started = time.monotonic()
        with patch.object(execution_runtime, 'OPTIONAL_QUIET_SECONDS', 0.3):
            done = driver.call(reply['data']['session_id'], 'block', 'block', 'step1')['data']
        self.assertLess(time.monotonic() - started, 5)  # not the 10 s timeout
        self.assertEqual(done['status'], 'Passed', done.get('stopped'))

    def test_a_stopped_block_hands_the_screen_back_to_the_host_and_the_session_goes_on(self):
        self.blocks_dir()
        self.save('step1', [self.tap('create', 'Create')])
        reply, fake = self.start(self.xml_screen('Somewhere else'))
        session = reply['data']['session_id']
        done = driver.call(session, 'block', 'block', 'step1')['data']
        self.assertEqual(done['status'], 'Stopped')
        self.assertEqual(done['stopped']['action_id'], 'step1.create')
        self.assertIn('Carry on', done['next'])
        self.assertTrue(driver.call(session, 'snapshot', 'snapshot')['ok'])

    def test_block_arguments_are_checked_before_the_device_is_touched(self):
        self.blocks_dir()
        self.save('step1', [{'id': 'who', 'operation': 'REQUIRE', 'package': PACKAGE, 'require_account': True, 'reason': 'Right account.', 'timeout_ms': 200}])
        reply, fake = self.start(self.xml_screen('Account'))
        session = reply['data']['session_id']
        calls = len(fake.calls)
        self.assertEqual(driver.call(session, 'block', 'block', 'nope')['error']['code'], 'INVALID_ARGS')
        self.assertIn('account_username', driver.call(session, 'block', 'block', 'step1')['error']['message'])
        self.assertEqual(len(fake.calls), calls)
        batch = driver.call(session, 'batch', 'batch', [{'op': 'block', 'name': 'step1', 'account_username': 'someone_else'}])
        self.assertEqual(batch['data']['results'][0]['status'], 'Stopped')


class SavedRunPromptAccountTests(unittest.TestCase):
    def test_bridge_keeps_the_prompt_account_out_of_files_and_signature_and_hands_it_to_the_job(self):
        import threading, uuid
        from unittest.mock import Mock
        from scout_mobile.jobs import library_sessions as module
        case = {'id': str(uuid.uuid4()), 'revision': 1, 'title': 'Login', 'goal': 'Log in', 'steps': 'Log in', 'expected': 'Home',
                'app_id': PACKAGE, 'platform': 'Android'}
        client = Mock(); client.url = 'http://localhost:5173'; client.request.return_value = {'cases': [case]}
        base = {'dashboard_url': client.url, 'workspace_id': str(uuid.uuid4()), 'cases': [{'id': case['id'], 'revision': 1}],
                'serial': 'synthetic', 'conditions_confirmed': True, 'client_capabilities': {'contract_versions': [1, 2], 'features': []}}
        request_id = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as folder, patch.object(module, 'STORE', Path(folder)), \
                patch.object(module, 'DashboardClient', return_value=client), patch.object(module, 'connected', return_value=['synthetic']), \
                patch.object(module.threading, 'Thread') as thread:
            sessions = module.Sessions(); lock = threading.Lock()
            first = sessions.start({**base, 'request_id': request_id, 'test_account': {'email': 'prompt.user@example.com', 'password': 'Prompt-789'}}, lock)
            # Credentials are not part of the request identity: the same start without them is the same session.
            again = sessions.start({**base, 'request_id': request_id}, lock)
            self.assertEqual(first['session_id'], again['session_id'])
            saved = next(Path(folder).glob('*.json')).read_text()
            self.assertNotIn('prompt.user@example.com', saved); self.assertNotIn('Prompt-789', saved)
            self.assertNotIn('prompt.user@example.com', json.dumps(first))
            self.assertEqual(first['account_source'], 'prompt')
            session = sessions.items[first['session_id']]
            started = []
            with patch.object(module.dashboard_jobs, 'start', side_effect=lambda payload, _lock: started.append(payload) or (_ for _ in ()).throw(ValueError('stop here'))):
                try:sessions.worker(session, [case], client, 'current', 40, False, lock)
                except Exception:pass
            self.assertEqual(started[0]['_account'], ('prompt.user@example.com', 'Prompt-789'))
            thread.assert_called_once()

    def test_dashboard_job_requests_cannot_inject_an_account(self):
        import threading, uuid
        from scout_mobile.jobs import dashboard_jobs
        case = {'id': str(uuid.uuid4()), 'revision': 1, 'goal': 'Log in', 'steps': 'Log in', 'expected': 'Home', 'app_id': PACKAGE, 'platform': 'Android'}
        # A JSON request can only produce a list, never the in-process tuple a saved-library session hands over.
        with patch.object(dashboard_jobs, 'connected', return_value=['synthetic']):
            with self.assertRaisesRegex(ValueError, 'Invalid run account'):
                dashboard_jobs.start({'case': case, 'serial': 'synthetic', 'conditions_confirmed': True, '_account': ['a@example.com', 'x']}, threading.Lock())


class ConsentPatternTests(unittest.TestCase):
    def test_pipeline_rule_recognizes_ampersand_and_plus_joins(self):
        from scout_mobile.runner.agent import Agent
        terms = 'Please accept the Terms of Use and Privacy Policy'
        for label in ('Agree & continue', 'Agree and continue', 'Agree + Continue', 'Accept & continue', 'Continue & accept'):
            self.assertTrue(Agent.consent_confirmation_required(label, terms), label)
        self.assertFalse(Agent.consent_confirmation_required('Agree & continue', 'Choose a video to watch'))


class DeviceClockTests(unittest.TestCase):
    def test_android_date_output_becomes_iso_with_offset(self):
        from subprocess import CompletedProcess
        from scout_mobile.devices.device import AndroidDevice
        device = AndroidDevice('fake')
        device.command = lambda *args, **kwargs: CompletedProcess(args, 0, b'2026-11-30T11:49:50+0700\n', b'')
        self.assertEqual(device.device_time(), '2026-11-30T11:49:50+07:00')
        device.command = lambda *args, **kwargs: CompletedProcess(args, 0, b'garbage\n', b'')
        with self.assertRaises(DeviceError):device.device_time()


class TextMatchesCheckpointTests(unittest.TestCase):
    def test_runs_and_saved_cases_accept_and_evaluate_text_matches(self):
        from scout_mobile.judge.checkpoints import evaluate, validate_checkpoints
        from scout_mobile.contracts.skill_import import check_against_run
        item = {'id': 'format', 'expected': r'\d{2}-\d{2}', 'scope': 'final', 'required': True, 'method': 'text_matches'}
        self.assertEqual(validate_checkpoints([item])[0]['method'], 'text_matches')
        with self.assertRaises(ValueError):validate_checkpoints([{**item, 'expected': '(a+)+'}])
        observation = {'step': 3, 'text': 'Lorna · 09-29 · Reply', 'elements': []}
        self.assertEqual(evaluate([item], [observation], 'goal', final=True)[0]['verdict'], 'satisfied')
        self.assertEqual(evaluate([item], [{**observation, 'text': 'Lorna · 2d'}], 'goal', final=True)[0]['verdict'], 'violated')
        check_against_run([item], [{'screen': {'text': 'Lorna · 09-29'}}])
        with self.assertRaises(ValueError):check_against_run([item], [{'screen': {'text': 'Lorna · 2d'}}])


class TextInputClassTests(unittest.TestCase):
    def test_edit_text_subclasses_are_text_fields(self):
        import xml.etree.ElementTree as ET
        from scout_mobile.devices.device import AndroidDevice
        xml = ('<hierarchy><node text="Search" resource-id="app:id/search_src_text" class="android.widget.AutoCompleteTextView" '
               'clickable="true" enabled="true" focused="true" bounds="[0,0][900,120]"/></hierarchy>')
        device = AndroidDevice('fake')
        device._screen_size, device._screen_size_read_at, device.screen_size_cache_seconds = (1080, 2400), float('inf'), float('inf')
        parsed = device._parse(ET.fromstring(xml), xml).elements[0]
        self.assertEqual((parsed.role, parsed.operations), ('textbox', ('TYPE_TEXT',)))


class HintOnlyFieldTests(unittest.TestCase):
    def test_a_field_showing_only_its_hint_is_typed_without_clearing(self):
        from unittest.mock import Mock
        from scout_mobile.devices.appium_device import AppiumAndroidDevice
        filled = ('<hierarchy><node text="{}" resource-id="app:id/q" class="android.widget.AutoCompleteTextView" clickable="true" '
                  'enabled="true" focused="true" bounds="[0,0][900,120]"/></hierarchy>')
        device = AppiumAndroidDevice('fake')
        driver_mock = Mock()
        driver_mock.get_window_size.return_value = {'width': 1080, 'height': 2400}
        state = {'text': 'Search'}
        driver_mock.page_source = filled.format('Search')
        target = Mock()
        target.get_attribute.side_effect = lambda name: 'Search' if name == 'hint' else state['text']

        def send_keys(value):
            state['text'] = value
            driver_mock.page_source = filled.format(value)
        target.send_keys.side_effect = send_keys
        driver_mock.find_elements.return_value = [target]
        device._driver = driver_mock
        empty = device.observe().elements[0]
        self.assertEqual(empty.value, 'Search')  # Page source reports the hint as text.
        self.assertEqual(device.clear_text(empty), 'hint only')
        device.type_text(empty, 'wifi')
        target.clear.assert_not_called()
        target.send_keys.assert_called_once_with('wifi')
        self.assertEqual(device.last_text_entry, {'clear': 'hint only'})
        self.assertFalse(device._shows_hint(device.observe().elements[0]))  # Real text is never mistaken for a hint.


class TextRectsTests(unittest.TestCase):
    def test_finds_exact_visible_text_on_android_and_ios(self):
        from scout_mobile.devices.device import text_rects
        android = ('<hierarchy><node text="CA-6026 retest" displayed="true" bounds="[175,1377][900,1402]"/>'
                   '<node text="CA-6026 retest!" bounds="[0,0][10,10]"/><node content-desc="Hidden" displayed="false" bounds="[0,0][10,10]"/></hierarchy>')
        self.assertEqual(text_rects(Screen(android, [], '', 'a', 1080, 2340), 'CA-6026 retest'), [(175, 1377, 900, 1402)])
        self.assertEqual(text_rects(Screen(android, [], '', 'a', 1080, 2340), 'Hidden'), [])
        ios = ('<AppiumAUT><XCUIElementTypeStaticText type="XCUIElementTypeStaticText" label="Demo comment" visible="true" '
               'x="20.5" y="300" width="200" height="22"/><XCUIElementTypeStaticText label="Gone" visible="false" x="0" y="0" width="10" height="10"/></AppiumAUT>')
        self.assertEqual(text_rects(Screen(ios, [], '', 'i', 430, 932), 'Demo comment'), [(20, 300, 220, 322)])
        self.assertEqual(text_rects(Screen(ios, [], '', 'i', 430, 932), 'Gone'), [])
        # Text still in an input field is not a target (a long press there would land in the field).
        typing = android.replace('</hierarchy>', '<node text="CA-6026 retest" class="android.widget.EditText" displayed="true" bounds="[0,2000][900,2100]"/></hierarchy>')
        self.assertEqual(text_rects(Screen(typing, [], '', 'a', 1080, 2340), 'CA-6026 retest'), [(175, 1377, 900, 1402)])


class SavedPathGapTests(unittest.TestCase):
    """Typed paths on iOS, LONG_PRESS replay and disabled iOS controls (synthetic screens; no device)."""
    IOS = ('<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Twomi" x="0" y="0" width="430" height="932">'
           '<XCUIElementTypeButton type="XCUIElementTypeButton" name="button_cover" label="Add cover" enabled="true" visible="true" x="20" y="400" width="60" height="80"/>'
           '<XCUIElementTypeButton type="XCUIElementTypeButton" name="button_save" label="Save" enabled="false" visible="true" x="20" y="800" width="390" height="50"/>'
           '<XCUIElementTypeStaticText type="XCUIElementTypeStaticText" label="CA-6026 retest" enabled="true" visible="true" x="100" y="300" width="200" height="20"/>'
           '<XCUIElementTypeButton type="XCUIElementTypeButton" name="button_reply" label="Reply" enabled="true" visible="true" x="90" y="322" width="50" height="30"/>'
           '</XCUIElementTypeApplication></AppiumAUT>')

    def ios_screen(self):
        import xml.etree.ElementTree as ET
        from unittest.mock import Mock
        from scout_mobile.devices.ios_device import AppiumIOSDevice
        device = AppiumIOSDevice('fake', 'com.twomi.app.uat', 'http://127.0.0.1:4723')
        device.size = Mock(return_value=(430, 932))
        return device._parse(ET.fromstring(self.IOS), self.IOS)

    def test_ios_reader_keeps_disabled_controls_without_actions(self):
        save = next(e for e in self.ios_screen().elements if e.label == 'Save')
        self.assertEqual((save.enabled, save.operations), (False, ()))
        from scout_mobile.judge.checkpoints import control_state
        elements = [e.public() for e in self.ios_screen().elements]
        self.assertIs(control_state(elements, 'Save', 'disabled'), True)

    def test_ios_replay_finds_controls_by_identifier_and_refuses_disabled_taps(self):
        from scout_mobile.runner.execution_runtime import SelectorMissing, locate, locate_press
        screen = self.ios_screen()
        self.assertEqual(locate(screen, {'resource_id': 'button_cover'}, tap=True).label, 'Add cover')
        self.assertEqual(locate(screen, {'text': 'Add cover'}, tap=True).resource_id, 'button_cover')
        with self.assertRaises(SelectorMissing):locate(screen, {'text': 'Save'}, tap=True)
        # Plain text: pressed inside the text, clear of Reply and its 8 pt touch margin.
        point = locate_press(screen, {'text': 'CA-6026 retest'}, 'iOS')
        x, y = point.center
        self.assertTrue(100 <= x < 300 and 300 <= y < 320, (x, y))
        self.assertFalse(90 - 8 <= x < 140 + 8 and 322 - 8 <= y < 352 + 8, (x, y))

    def test_contract_accepts_long_press_and_core_ios_paths_only(self):
        from scout_mobile.contracts.execution_contract import check_support, validate_execution
        press = {'id': 'p', 'operation': 'LONG_PRESS', 'package': PACKAGE, 'selector': {'text': 'Comment'}, 'hold_ms': 800}
        with self.assertRaisesRegex(ValueError, 'long_press'):
            validate_execution({'schema_version': 2, 'required_capabilities': [], 'actions': [press]})
        with self.assertRaisesRegex(ValueError, 'hold_ms'):
            validate_execution({'schema_version': 2, 'required_capabilities': ['long_press'], 'actions': [{**press, 'hold_ms': 100}]})
        core = {'schema_version': 2, 'required_capabilities': ['long_press', 'text_entry'], 'actions': [
            {'id': 'a', 'operation': 'TAP', 'package': PACKAGE, 'selector': {'resource_id': 'button_cover'}},
            press, {'id': 't', 'operation': 'TYPE_TEXT', 'package': PACKAGE, 'selector': {'class_name': 'XCUIElementTypeTextField'}, 'text': 'hi'},
            {'id': 'b', 'operation': 'BACK', 'package': PACKAGE}]}
        self.assertEqual(len(check_support({'execution': core}, 'iOS')['actions']), 4)
        drag = {'schema_version': 2, 'required_capabilities': ['target_gestures'], 'actions': [
            {'id': 'd', 'operation': 'DRAG', 'package': PACKAGE, 'selector': {'text': 'A'}, 'destination': {'text': 'B'}}]}
        with self.assertRaisesRegex(ValueError, 'DRAG'):check_support({'execution': drag}, 'iOS')
        self.assertEqual(len(check_support({'execution': drag}, 'Android')['actions']), 1)

    def test_ios_draft_waits_for_visible_text_not_view_names(self):
        trace = [{'step': 0, 'operation': 'OBSERVE', 'screen': {'text': 'Twomi-UAT\nview_container\nHome\nProfile'}},
                 {'step': 1, 'operation': 'TAP', 'label': 'Shows', 'resource_id': 'button_shows',
                  'screen': {'text': 'Twomi-UAT\nview_container\ncell_profile_tvshow\nicViewCount\nTwomi_UAT.LoginView\nFan Q&A\nHome'}}]
        action = draft_path(trace, PACKAGE)['execution']['actions'][0]
        self.assertEqual((action['selector'], action['wait_text']), ({'resource_id': 'button_shows'}, 'Fan Q&A'))

    def test_ios_text_field_draft_keeps_its_class(self):
        trace = [{'step': 0, 'operation': 'OBSERVE', 'screen': {'text': 'Edit caption'}},
                 {'step': 1, 'operation': 'TYPE_TEXT', 'label': 'Edit caption', 'class_name': 'XCUIElementTypeTextView', 'screen': {'text': 'Edit caption · Save'}}]
        action = draft_path(trace, PACKAGE, ['Demo edit'])['execution']['actions'][0]
        self.assertEqual(action['selector'], {'class_name': 'XCUIElementTypeTextView'})


class DraftPathTests(unittest.TestCase):
    def test_targeted_swipe_and_clear_become_typed_actions_and_failures_are_left_out(self):
        trace = [
            {'step': 0, 'operation': 'OBSERVE', 'screen': {'text': 'Home'}},
            {'step': 1, 'operation': 'SWIPE', 'label': 'Gallery', 'resource_id': 'app:id/pager', 'direction': 'left', 'screen': {'text': 'Home · Slide 2'}},
            {'step': 2, 'operation': 'CLEAR_TEXT', 'label': 'Query', 'resource_id': 'app:id/query', 'screen': {'text': 'Home'}},
            {'step': 3, 'operation': 'TAP', 'label': 'Save', 'resource_id': 'app:id/save', 'error': 'Appium command failed', 'screen': {'text': 'Home'}},
            {'step': 4, 'operation': 'SWIPE_UP', 'screen': {'text': 'Home'}},
        ]
        draft = draft_path(trace, PACKAGE)
        actions = draft['execution']['actions']
        self.assertEqual([a['operation'] for a in actions], ['SWIPE', 'CLEAR_TEXT'])
        self.assertEqual(actions[0]['direction'], 'left')
        self.assertEqual(draft['execution']['required_capabilities'], ['target_gestures', 'text_entry'])
        self.assertTrue(any('failed' in line for line in draft['review']))
        self.assertTrue(any('SWIPE_UP' in line for line in draft['unsupported']))

    def test_wait_text_prefers_stable_copy_over_numbers(self):
        trace = [{'step': 0, 'operation': 'OBSERVE', 'screen': {'text': 'Search'}},
                 {'step': 1, 'operation': 'TAP', 'label': 'Wi-Fi data usage', 'screen': {'text': 'Data usage · 23.12 GB used Oct 30 – Nov 27 · Wi-Fi'}},
                 {'step': 2, 'operation': 'TAP', 'label': 'Usage', 'screen': {'text': '24 GB · 3 days'}}]
        draft = draft_path(trace, PACKAGE)
        first, second = draft['execution']['actions']
        self.assertEqual(first['wait_text'], 'Data usage')
        self.assertNotIn('wait_text', second)
        self.assertTrue(any('contains numbers' in line for line in draft['review']))


if __name__ == '__main__':
    unittest.main()
