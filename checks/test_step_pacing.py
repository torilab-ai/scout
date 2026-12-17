"""Android step pacing: settle-and-reuse reads, ADB screenshots, evidence levels, session reuse, batch waits.

Synthetic devices only; these check the contract, not on-device timing.
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scout_mobile.devices import appium_device
from scout_mobile.runner.agent import Agent, RunConfig
from scout_mobile.devices.appium_device import AppiumAndroidDevice
from scout_mobile.devices.device import AndroidDevice, DeviceError, Screen
from scout_mobile.contracts.execution_contract import validate_execution
from scout_mobile.runner.execution_runtime import SelectorMissing

from test_execution_capabilities import PKG, screen

PNG = b'\x89PNG\r\n\x1a\nsynthetic'


class AdbScreenshotTests(unittest.TestCase):
    def appium(self):
        with patch.dict(os.environ, {'SCOUT_APPIUM_IDLE_TIMEOUT_MS': ''}):
            return AppiumAndroidDevice('fake')

    def test_appium_device_captures_over_adb_without_touching_uiautomator(self):
        device = self.appium()
        device._driver = Mock()
        device.command = Mock(return_value=SimpleNamespace(stdout=PNG, returncode=0))
        with tempfile.TemporaryDirectory() as folder:
            device.screenshot(Path(folder) / 'a.png')
            self.assertEqual((Path(folder) / 'a.png').read_bytes(), PNG)
        self.assertEqual(device.command.call_args.args, ('exec-out', 'screencap', '-p'))
        device._driver.get_screenshot_as_png.assert_not_called()
        self.assertEqual(device.last_screenshot_timings['source'], 'adb')

    def test_appium_device_falls_back_to_appium_when_adb_cannot_capture(self):
        for failure in (DeviceError('adb missing'), SimpleNamespace(stdout=b'not a png', returncode=0), SimpleNamespace(stdout=b'', returncode=1)):
            device = self.appium()
            device._driver = Mock();device._driver.get_screenshot_as_png.return_value = PNG
            device.command = Mock(side_effect=failure) if isinstance(failure, Exception) else Mock(return_value=failure)
            with tempfile.TemporaryDirectory() as folder:
                device.screenshot(Path(folder) / 'a.png')
                self.assertEqual((Path(folder) / 'a.png').read_bytes(), PNG)
            self.assertEqual(device.last_screenshot_timings['source'], 'appium')


class UntilTextWaitTests(unittest.TestCase):
    def test_waits_for_the_named_text_not_the_first_change_then_settles(self):
        device = AppiumAndroidDevice('fake', idle_timeout_ms=0)
        loading = Screen('', [], 'Loading', 'loading', 1080, 2340)
        ready = Screen('', [], 'Step 2 of 3', 'ready', 1080, 2340)
        start = Screen('', [], 'Start', 'start', 1080, 2340)
        device.observe = Mock(side_effect=[loading, ready, ready]);device.last_observation_timings = {'total_ms': 5}
        with patch('scout_mobile.devices.device.time.sleep'):
            self.assertIs(device.wait_for_change(start, 4, until_text='step 2'), ready)
        self.assertEqual(device.observe.call_count, 3)
        self.assertTrue(device.last_wait_timings['text_found'])
        self.assertTrue(device.last_wait_timings['settled'])

    def test_reports_a_missing_text(self):
        device = AndroidDevice('fake')
        start = Screen('', [], 'Start', 'start', 1080, 2340)
        device.observe = Mock(return_value=start);device.last_observation_timings = {'total_ms': 5}
        clock = [0.0]
        def tick():
            clock[0] += .5;return clock[0]
        with patch('scout_mobile.devices.device.time.monotonic', side_effect=tick), patch('scout_mobile.devices.device.time.sleep'):
            device.wait_for_change(start, 2, until_text='Done')
        self.assertFalse(device.last_wait_timings['text_found'])


class PacedDevice:
    """Android device double: each read pops the next screen (the last one repeats)."""
    platform = 'Android'
    backend = 'appium'
    settle_budget_seconds = 1.0

    def __init__(self, *screens):
        self.screens, self.calls, self.reads = list(screens), [], 0
        self.last_observation_timings = {}

    def observe(self, retries=2):
        self.reads += 1
        self.calls.append('observe')
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    def foreground(self):return PKG
    def tap(self, element, screen=None):self.calls.append(('tap', element.label))
    def screenshot(self, path):
        self.calls.append(('screenshot', Path(path).name.replace('.part', '')))
        Path(path).write_bytes(PNG)


def taps(*labels):
    return validate_execution({'required_capabilities': [], 'actions': [{'id': f'a{i}', 'operation': 'TAP', 'package': PKG, 'selector': {'text': label}} for i, label in enumerate(labels)]})


class ProtocolPacingTests(unittest.TestCase):
    def agent(self, folder, device, spec, **config):
        case = {'execution': spec, **config.pop('case', {})}
        agent = Agent(RunConfig(PKG, 'synthetic', case, Path(folder), backend='appium', **config))
        agent.device = device
        return agent

    def test_the_next_action_grounds_on_the_settled_read(self):
        first, second, third = screen(button='Subscribe'), screen('Plans', 'Next'), screen('Done', 'Close')
        device = PacedDevice(first, second, second, third, third)
        with tempfile.TemporaryDirectory() as folder, patch('scout_mobile.runner.execution_runtime.time.sleep'):
            agent = self.agent(folder, device, taps('Subscribe', 'Next'))
            agent.protocol.run()
            steps = agent.history
            evidence = json.loads((Path(folder) / 'execution-evidence.json').read_text())
            captured = sorted(p.name for p in Path(folder).glob('*.png'))
        self.assertEqual([c for c in device.calls if c[0] == 'tap'], [('tap', 'Subscribe'), ('tap', 'Next')])
        # pre-read, after-read, settle read; then the second tap reuses the settle read: one read saved per step.
        self.assertEqual(device.reads, 5)
        self.assertFalse(steps[0]['timings_ms']['reused_observation'])
        self.assertTrue(steps[1]['timings_ms']['reused_observation'])
        self.assertEqual((steps[0]['timings_ms']['settle_reads'], steps[0]['timings_ms']['settled']), (1, True))
        # Each step's evidence is the first read after it, as before.
        self.assertEqual(steps[0]['after_fingerprint'], second.fingerprint)
        self.assertEqual(captured, ['000.png', '001.png'])
        timing_events = [e for e in evidence['events'] if e['event'] == 'step_timings']
        self.assertEqual([e['action_id'] for e in timing_events], ['a0', 'a1'])
        self.assertIn('read_ms', timing_events[0])
        # The second tap waited for the first step's screenshot before it was sent.
        self.assertLess(device.calls.index(('screenshot', '000.png')), device.calls.index(('tap', 'Next')))

    def test_a_target_missing_from_a_reused_read_gets_the_old_slack(self):
        first, loading, ready = screen(button='Subscribe'), screen('Loading', 'Wait'), screen('Plans', 'Next')
        device = PacedDevice(first, loading, loading, ready)
        with tempfile.TemporaryDirectory() as folder, patch('scout_mobile.runner.execution_runtime.time.sleep'):
            agent = self.agent(folder, device, taps('Subscribe', 'Next'))
            agent.protocol.run()
        self.assertEqual(agent.history[1]['timings_ms']['grounding_grace_reads'], 1)
        self.assertIn(('tap', 'Next'), device.calls)

    def test_a_target_that_never_appears_still_fails_closed(self):
        first, loading = screen(button='Subscribe'), screen('Loading', 'Wait')
        device = PacedDevice(first, loading)
        with tempfile.TemporaryDirectory() as folder, patch('scout_mobile.runner.execution_runtime.SELECTOR_GRACE_SECONDS', .2):
            agent = self.agent(folder, device, taps('Subscribe', 'Next'))
            with self.assertRaises(SelectorMissing):agent.protocol.run()
        self.assertNotIn(('tap', 'Next'), device.calls)

    def test_an_unchanged_screen_is_watched_for_the_whole_budget(self):
        first, later = screen(button='Subscribe'), screen('Plans', 'Next')
        device = PacedDevice(first, first, first, first, first, later, later)
        device.settle_budget_seconds = .3
        with tempfile.TemporaryDirectory() as folder:
            agent = self.agent(folder, device, taps('Subscribe'))
            started = time.monotonic()
            agent.protocol.run()
        timings = agent.history[0]['timings_ms']
        self.assertGreaterEqual(time.monotonic() - started, .3)
        self.assertTrue(timings.get('unchanged'))
        self.assertFalse(timings['settled'])

    def test_minimal_evidence_keeps_only_checkpoint_deciding_steps(self):
        first, second, third = screen(button='Subscribe'), screen('Plans', 'Next'), screen('Done', 'Close')
        device = PacedDevice(first, second, second, third, third)
        checkpoints = [{'id': 'done', 'expected': 'Done', 'scope': 'during_run', 'required': True, 'method': 'text_present'}]
        with tempfile.TemporaryDirectory() as folder, patch('scout_mobile.runner.execution_runtime.time.sleep'):
            agent = self.agent(folder, device, taps('Subscribe', 'Next'), evidence_level='minimal', case={'checkpoints': checkpoints})
            agent.protocol.run()
            captured = sorted(p.name for p in Path(folder).glob('*.png'))
        self.assertEqual([step['screenshot'] for step in agent.history], [None, '001.png'])
        self.assertEqual(captured, ['001.png'])

    def test_evidence_level_is_validated(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, 'standard or minimal'):
                Agent(RunConfig(PKG, 'synthetic', {'execution': taps('Subscribe')}, Path(folder), backend='appium', evidence_level='none'))
            with patch.dict(os.environ, {'SCOUT_EVIDENCE_LEVEL': 'minimal'}):
                self.assertEqual(Agent(RunConfig(PKG, 'synthetic', {'execution': taps('Subscribe')}, Path(folder) / 'b', backend='appium')).evidence_level, 'minimal')

    def test_ios_keeps_synchronous_pacing(self):
        first, second, third = screen(button='Subscribe'), screen('Plans', 'Next'), screen('Done', 'Close')
        device = PacedDevice(first, second, second, third)
        device.platform = 'iOS';device.capture_safe = lambda _screen: True
        with tempfile.TemporaryDirectory() as folder:
            agent = self.agent(folder, device, taps('Subscribe', 'Next'))
            agent.platform = 'iOS'
            agent.protocol.run()
        self.assertEqual(device.reads, 4)
        self.assertNotIn('settle_reads', agent.history[0]['timings_ms'])


class ParkedSessionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(appium_device.release_parked)

    def device(self):
        with patch.dict(os.environ, {'SCOUT_APPIUM_IDLE_TIMEOUT_MS': ''}):
            return AppiumAndroidDevice('serial-1')

    def test_a_parked_session_is_taken_over_by_the_next_case(self):
        first = self.device();driver = Mock();first._driver = driver;first.park_on_close = True
        first.close()
        driver.quit.assert_not_called()
        second = self.device()
        self.assertIs(second.driver, driver)
        self.assertTrue(second.session_reused)
        driver.implicitly_wait.assert_called_with(0)

    def test_a_dead_or_expired_session_is_quit_not_reused(self):
        first = self.device();driver = Mock();first._driver = driver;first.park_on_close = True
        first.close()
        type(driver).current_package = property(lambda _: (_ for _ in ()).throw(RuntimeError('gone')))
        self.assertIsNone(self.device()._claim_parked())
        driver.quit.assert_called_once()
        stale = self.device();old = Mock();stale._driver = old;stale.park_on_close = True
        stale.close()
        with patch('scout_mobile.devices.appium_device.time.monotonic', return_value=time.monotonic() + appium_device.PARK_SECONDS + 1):
            self.assertIsNone(self.device()._claim_parked())
        old.quit.assert_called_once()

    def test_closing_without_parking_quits_and_release_ends_parked_sessions(self):
        plain = self.device();driver = Mock();plain._driver = driver
        plain.close();driver.quit.assert_called_once()
        parked = self.device();other = Mock();parked._driver = other;parked.park_on_close = True
        parked.close()
        appium_device.release_parked('serial-1')
        other.quit.assert_called_once()
        self.assertIsNone(self.device()._claim_parked())


class BatchWaitTextTests(unittest.TestCase):
    """A batch action that names the screen it leads to waits for that text in the same step."""
    def setUp(self):
        import test_driver
        self.helpers = test_driver
        self.case = test_driver.DriverTests('test_start_returns_snapshot_qualified_refs_and_rejects_bare_refs')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def start(self, first):
        reply, fake = self.case.start(first)
        waits = []
        def wait_for_change(previous, timeout=4, until_text=None):
            waits.append((until_text, timeout))
            if fake.queue:fake.current = fake.queue.pop(0)
            fake.last_wait_timings = {'text_found': bool(until_text and until_text.casefold() in fake.current.text.casefold())}
            return fake.current
        fake.wait_for_change = wait_for_change
        return reply['data']['session_id'], fake, waits

    def test_an_action_step_waits_for_its_own_text(self):
        h = self.helpers
        session, fake, waits = self.start(h.screen(h.button('Next'), text='Step 1'))
        fake.queue.append(h.screen(h.button('Done'), text='Step 2 of 3'))
        done = h.driver.call(session, 'batch', 'batch', [{'op': 'tap', 'label': 'Next', 'wait_text': 'Step 2', 'timeout_ms': 3000}])
        self.assertTrue(done['ok'], done)
        self.assertEqual(waits, [('Step 2', 3.0)])

    def test_a_missing_wait_text_fails_the_step_after_delivery(self):
        h = self.helpers
        session, fake, waits = self.start(h.screen(h.button('Next'), text='Step 1'))
        failed = h.driver.call(session, 'batch', 'batch', [{'op': 'tap', 'label': 'Next', 'wait_text': 'Step 2'}, {'op': 'back'}])
        self.assertEqual(failed['error']['code'], 'TIMEOUT')
        self.assertEqual(failed['error']['details']['failed_step'], 0)
        self.assertFalse(any(call[0] == 'back' for call in fake.calls))

    def test_wait_text_is_refused_on_steps_that_send_no_input(self):
        h = self.helpers
        session, fake, waits = self.start(h.screen(h.button('Next'), text='Step 1'))
        refused = h.driver.call(session, 'batch', 'batch', [{'op': 'snapshot', 'wait_text': 'Step 2'}])
        self.assertEqual(refused['error']['code'], 'INVALID_ARGS')


if __name__ == '__main__':
    unittest.main()
