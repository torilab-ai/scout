"""SCOUT_GUARDS / guards: off by default; off skips four guards. Synthetic agents and screens; no device is used."""
import inspect
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scout_mobile import driver, mcp_server
from scout_mobile.runner.agent import Agent, RunConfig
from scout_mobile.devices.device import Element
from scout_mobile.engine.nodes.guards import AppBoundary, ConsequentialControlGuard
from scout_mobile.runner.execution_runtime import Boundary, ExecutionBlocked, check_action, check_text_entry
from scout_mobile.contracts.safety import store_refusal

import test_driver as td

PKG = 'com.example.app'
REAL_CARD = 'Google Play · Visa ···· 4242 · Buy'
PASSWORD = Element('1', 'textbox', '<credential field>', 'app:id/password', 'android.widget.EditText', '', (0, 0, 100, 50), ('TYPE_TEXT',), True, True)
OTP = Element('2', 'textbox', 'Verification code', 'app:id/otp', 'android.widget.EditText', '', (0, 60, 100, 110), ('TYPE_TEXT',), True)


def fake_agent(guards_on, tickets=None, execution=None):
    agent = SimpleNamespace(platform='Android', guards_on=guards_on, history=[], secrets=['Secret-123'],
                            config=SimpleNamespace(package=PKG, allow_purchase=True, allow_delete_account=True, allow_transfer=True,
                                                   allow_store_checkout=True, allow_consent=True, spend_labels=(r'^unlock\b',), spend_limit=tickets),
                            device=SimpleNamespace(has_alert=lambda screen: False), redact=lambda value: value,
                            consent_confirmation_required=lambda label, text: False,
                            execution=execution or {'external_flows': [], 'purchase_entries': []})
    agent.boundary = Boundary(agent)
    return agent


def guard_ctx(agent, label, text='', foreground=''):
    return SimpleNamespace(agent=agent, selected=SimpleNamespace(label=label), screen=SimpleNamespace(text=text), entry={},
                           foreground=foreground, finish=lambda status, note: (status, note))


class DefaultTests(unittest.TestCase):
    def test_guards_are_on_by_default_everywhere(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SCOUT_GUARDS', None)
            self.assertEqual(RunConfig('app', 'fake', {'goal': 'x'}, Path(tempfile.mkdtemp())).guards, '')
        self.assertEqual(inspect.signature(driver.start).parameters['guards'].default, '')
        tool = getattr(mcp_server.mobile_session_start, 'fn', mcp_server.mobile_session_start)
        self.assertIsNone(inspect.signature(tool).parameters['guards'].default)

    def test_unset_means_off(self):
        agent = Agent.__new__(Agent)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SCOUT_GUARDS', None)
            try:Agent.__init__(agent, RunConfig(PKG, 'fake', {'goal': 'x'}, Path(tempfile.mkdtemp()), backend='adb'))
            except Exception:pass
        self.assertEqual(agent.guards, 'off')

    def test_an_unknown_value_is_refused(self):
        agent = Agent.__new__(Agent)
        with patch.dict(os.environ, {'SCOUT_GUARDS': 'maybe'}):
            with self.assertRaisesRegex(ValueError, 'must be on or off'):
                Agent.__init__(agent, RunConfig(PKG, 'fake', {'goal': 'x'}, Path(tempfile.mkdtemp()), backend='adb'))


class StoreAndTicketTests(unittest.TestCase):
    def test_real_card_store_sheet(self):
        self.assertIn('real payment method', store_refusal('Buy', REAL_CARD, True))
        self.assertEqual(store_refusal('Buy', REAL_CARD, True, require_test_payment=False), '')
        # allow_store_checkout=false still refuses, guards or not.
        self.assertIn('allow_store_checkout=false', store_refusal('Buy', REAL_CARD, False, require_test_payment=False))
        on = ConsequentialControlGuard().run(guard_ctx(fake_agent(True), 'Buy', REAL_CARD, 'com.android.vending'))
        self.assertEqual(on[0], 'Execution error')
        self.assertIsNone(ConsequentialControlGuard().run(guard_ctx(fake_agent(False), 'Buy', REAL_CARD, 'com.android.vending')))

    def test_ticket_limit(self):
        self.assertEqual(ConsequentialControlGuard().run(guard_ctx(fake_agent(True, tickets=0), 'Unlock · 2'))[0], 'Blocked')
        self.assertIsNone(ConsequentialControlGuard().run(guard_ctx(fake_agent(False, tickets=0), 'Unlock · 2')))
        screen = SimpleNamespace(text='Story')
        unlock = Element('3', 'button', 'Unlock · 2', '', 'android.widget.Button', '', (0, 0, 10, 10), ('TAP',), False)
        with self.assertRaisesRegex(ExecutionBlocked, 'ticket limit'):
            check_action(fake_agent(True, tickets=0), 'TAP', unlock, screen)
        check_action(fake_agent(False, tickets=0), 'TAP', unlock, screen)

    def test_purchase_flag_still_applies_with_guards_off(self):
        agent = fake_agent(False)
        agent.config.allow_purchase = False
        self.assertEqual(ConsequentialControlGuard().run(guard_ctx(agent, 'Buy 100 coins'))[0], 'Execution error')


class CredentialTests(unittest.TestCase):
    def test_typed_paths(self):
        for field in (PASSWORD, OTP):
            with self.assertRaises(ExecutionBlocked):check_text_entry(fake_agent(True), field, '123456')
            check_text_entry(fake_agent(False), field, '123456')
        note = Element('4', 'textbox', 'Note', 'app:id/note', 'android.widget.EditText', '', (0, 120, 100, 170), ('TYPE_TEXT',), True)
        with self.assertRaisesRegex(ExecutionBlocked, 'locally configured credentials'):
            check_text_entry(fake_agent(True), note, 'Secret-123')
        check_text_entry(fake_agent(False), note, 'Secret-123')
        with self.assertRaises(ExecutionBlocked):check_action(fake_agent(True), 'TYPE_TEXT', PASSWORD, SimpleNamespace(text=''))
        check_action(fake_agent(False), 'TYPE_TEXT', PASSWORD, SimpleNamespace(text=''))


class BoundaryTests(unittest.TestCase):
    def test_typed_path_boundary(self):
        screen = SimpleNamespace(text='Settings')
        with self.assertRaisesRegex(ExecutionBlocked, 'Unexpected or unverified external destination'):
            fake_agent(True).boundary.check('com.android.settings', screen)
        agent = fake_agent(False)
        agent.boundary.check('com.android.settings', screen)
        self.assertEqual(agent.boundary.current, 'com.android.settings')
        agent.boundary.authorize('TAP', PASSWORD)  # no approved flow needed

    def test_pipeline_app_boundary_node(self):
        def ctx(guards_on):
            agent = fake_agent(guards_on)
            agent.boundary = None  # a Jev run without a saved path
            return SimpleNamespace(agent=agent, foreground='com.android.settings', screen=SimpleNamespace(text='Settings'),
                                   finish=lambda status, note: (status, note))
        self.assertEqual(AppBoundary().run(ctx(True))[0], 'Execution error')
        self.assertIsNone(AppBoundary().run(ctx(False)))


class DriverGuardsTests(td.DriverTests):
    def start_with(self, first, guards, **extra):
        fake = td.FakeDevice(first)
        original = driver.DriverSession.__init__

        def init(session, *args, **kwargs):
            original(session, *args, **kwargs)
            session.agent.device = session.device = fake
        with patch.object(driver.DriverSession, '__init__', init):
            reply = driver.start('Android', PKG, 'fake-guards', guards=guards, **extra)
        return reply, fake

    def password_screen(self):
        return td.screen(td.field('<credential field>', 'app:id/password', password=True), td.button('Sign in', 'app:id/signin', bounds=(0, 400, 100, 450)))

    def test_on_refuses_host_text_in_a_password_field_and_other_apps(self):
        reply, fake = self.start_with(self.password_screen(), 'on')
        self.assertEqual(reply['data']['guards'], 'on')
        session = reply['data']['session_id']
        typed = driver.call(session, 'type', 'type', self.ref(reply, '<credential field>'), text='hunter2')
        self.assertEqual(typed['error']['code'], 'CREDENTIAL_FIELD')
        fake.package = 'com.android.settings'
        tapped = driver.call(session, 'tap', 'tap', self.ref(reply, 'Sign in'))
        self.assertEqual(tapped['error']['code'], 'APP_BOUNDARY')
        bad = driver.start('Android', PKG, 'fake-guards-2', allowed_packages=['com.android.vending'], guards='on')
        self.assertEqual(bad['error']['code'], 'INVALID_ARGS')

    def test_off_types_host_text_acts_in_other_apps_and_says_so_in_the_result(self):
        reply, fake = self.start_with(self.password_screen(), 'off', allowed_packages=['com.android.vending'])
        self.assertTrue(reply['ok'], reply)
        self.assertEqual(reply['data']['guards'], 'off')
        session = reply['data']['session_id']
        typed = driver.call(session, 'type', 'type', self.ref(reply, '<credential field>'), text='hunter2')
        self.assertTrue(typed['ok'], typed)
        self.assertEqual(fake.calls[-1][0], 'type_text')
        fake.package = 'com.android.settings'
        other = driver.call(session, 'snapshot', 'snapshot')
        self.assertFalse(other['data']['in_app'])  # still reported, no longer enforced
        tapped = driver.call(session, 'tap', 'tap', self.ref(other, 'Sign in'))
        self.assertTrue(tapped['ok'], tapped)
        driver.end(session)
        result = json.loads(next(self.root.glob('runner-output/*/result.json')).read_text())
        self.assertEqual(result['guards'], 'off')
        self.assertIn('Guards were off (SCOUT_GUARDS=off)', result['notes'])

    def test_env_turns_them_off_and_the_argument_wins(self):
        with patch.dict(os.environ, {'SCOUT_GUARDS': 'off'}):
            reply, _ = self.start_with(self.password_screen(), '')
            self.assertEqual(reply['data']['guards'], 'off')
            driver.end(reply['data']['session_id'])
            reply, _ = self.start_with(self.password_screen(), 'on')
            self.assertEqual(reply['data']['guards'], 'on')


for _name in [name for name in vars(td.DriverTests) if name.startswith('test_')]:
    setattr(DriverGuardsTests, _name, None)


if __name__ == '__main__':
    unittest.main()
