"""Settle-wait and deferred-screenshot behaviour. Synthetic devices only; not on-device timing."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from scout_mobile.runner.agent import Agent, RunConfig
from scout_mobile.devices.device import AndroidDevice, DeviceError, Element, Screen

BUTTON=Element('1','button','Next','','Button','',(10,10,200,60),('TAP',),False)
FIRST=Screen('',[BUTTON],'Welcome · Next','first',1080,2340)
SECOND=Screen('',[],'All set','second',1080,2340)
TAP={'operation':'TAP','target':'1','confidence':1,'model':'test','latency_ms':1,'jev':{}}
DONE={'operation':'DONE','target':None,'confidence':1,'model':'test','latency_ms':1,'jev':{}}


class SettleWaitTests(unittest.TestCase):
    def test_no_extra_observation_after_the_deadline(self):
        device=AndroidDevice('fake')
        clock=[0.0]
        def observe(retries=2):
            clock[0]+=2.4  # one slow ADB dump
            device.last_observation_timings={'total_ms':2400}
            return FIRST
        device.observe=observe
        with patch('scout_mobile.devices.device.time.monotonic',side_effect=lambda:clock[0]),patch('scout_mobile.devices.device.time.sleep'):
            screen=device.wait_for_change(FIRST,4)
        self.assertIs(screen,FIRST)
        # Polls at 0 and 2.4 s; the poll ending at 4.8 s is the answer, with no read after it.
        self.assertEqual(device.last_wait_timings['polls'],2)

    def test_returns_as_soon_as_the_screen_changes(self):
        device=AndroidDevice('fake')
        device.observe=Mock(side_effect=[FIRST,SECOND]);device.last_observation_timings={'total_ms':5}
        with patch('scout_mobile.devices.device.time.sleep'):
            self.assertIs(device.wait_for_change(FIRST,4),SECOND)
        self.assertEqual(device.observe.call_count,2)

    def test_swipes_use_a_shorter_unchanged_budget_than_taps(self):
        from scout_mobile.engine.nodes.act import SETTLE_SECONDS
        self.assertLess(SETTLE_SECONDS['SWIPE_UP'],SETTLE_SECONDS['TAP'])
        self.assertEqual(SETTLE_SECONDS['TAP'],4)


class SettleCheckTests(unittest.TestCase):
    """Appium reads no longer wait for idle, so a changed screen is confirmed before it is returned."""
    def appium(self,idle=None):
        from scout_mobile.devices.appium_device import AppiumAndroidDevice
        with patch.dict(os.environ,{'SCOUT_APPIUM_IDLE_TIMEOUT_MS':''}):
            return AppiumAndroidDevice('fake',idle_timeout_ms=idle)

    @staticmethod
    def screen(name):
        return Screen('',[],name,name,1080,2340)

    def test_a_half_animated_screen_is_read_again_until_two_reads_match(self):
        device=self.appium()
        mid,final=self.screen('sheet-moving'),self.screen('sheet-open')
        device.observe=Mock(side_effect=[mid,final,final]);device.last_observation_timings={'total_ms':5}
        with patch('scout_mobile.devices.device.time.sleep'):
            self.assertIs(device.wait_for_change(FIRST,4),final)
        self.assertEqual(device.last_wait_timings['settle_reads'],2)
        self.assertTrue(device.last_wait_timings['settled'])

    def test_a_screen_that_never_stops_changing_costs_at_most_the_budget(self):
        device=self.appium()
        clock=[0.0]
        def observe(retries=2):
            clock[0]+=.2
            return self.screen(f'timer-{clock[0]:.1f}')
        device.observe=observe;device.last_observation_timings={'total_ms':200}
        with patch('scout_mobile.devices.device.time.monotonic',side_effect=lambda:clock[0]),patch('scout_mobile.devices.device.time.sleep'):
            device.wait_for_change(FIRST,4)
        self.assertFalse(device.last_wait_timings['settled'])
        self.assertLessEqual(clock[0],.2+device.settle_budget_seconds+.2)

    def test_an_unchanged_screen_is_not_confirmed(self):
        device=self.appium()
        device.observe=Mock(return_value=FIRST);device.last_observation_timings={'total_ms':5}
        clock=[0.0]
        def tick():
            clock[0]+=.5;return clock[0]
        with patch('scout_mobile.devices.device.time.monotonic',side_effect=tick),patch('scout_mobile.devices.device.time.sleep'):
            device.wait_for_change(FIRST,4)
        self.assertNotIn('settle_reads',device.last_wait_timings)

    def test_adb_and_a_long_idle_wait_keep_the_first_changed_read(self):
        self.assertEqual(AndroidDevice('fake').settle_budget_seconds,0)
        self.assertEqual(self.appium(idle=1000).settle_budget_seconds,0)
        self.assertGreater(self.appium(idle=0).settle_budget_seconds,0)


class ForegroundBeforeScreenshotTests(unittest.TestCase):
    """The step's deferred screenshot occupies UiAutomator2; the next step reuses the app read just before it."""
    def context(self,boundary=None):
        from scout_mobile.engine.node import RunContext
        agent=Mock();agent.boundary=boundary
        return RunContext(agent=agent,screen=FIRST),agent

    def test_foreground_node_reuses_the_app_settle_read(self):
        from scout_mobile.engine.nodes.guards import ObserveForeground
        boundary=Mock();ctx,agent=self.context(boundary)
        ctx.settled_foreground='example.app'
        ObserveForeground().run(ctx)
        self.assertEqual(ctx.foreground,'example.app')
        agent.device.foreground.assert_not_called();agent.device.observe.assert_not_called()
        boundary.check.assert_called_once_with('example.app',FIRST)
        self.assertIsNone(ctx.settled_foreground)  # Used once; the step after reads the device again.

    def test_foreground_node_reads_the_device_without_a_settled_value(self):
        from scout_mobile.engine.nodes.guards import ObserveForeground
        ctx,agent=self.context();agent.device.foreground.return_value='example.app'
        ObserveForeground().run(ctx)
        agent.device.foreground.assert_called_once()
        self.assertEqual(ctx.foreground,'example.app')

    def test_settle_reads_the_app_before_starting_the_screenshot(self):
        from scout_mobile.engine.nodes.act import Settle
        ctx,agent=self.context()
        order=[]
        agent.wait.return_value=SECOND;agent.device_timing_details.return_value={}
        agent.device.foreground.side_effect=lambda:(order.append('foreground'),'example.app')[1]
        agent.screenshot_deferred.side_effect=lambda *a:(order.append('screenshot'),'001.png')[1]
        ctx.entry={};ctx.phases={};ctx.op='TAP';ctx.loop_started=0.0
        Settle().run(ctx)
        self.assertEqual(order,['foreground','screenshot'])
        self.assertEqual(ctx.settled_foreground,'example.app')


class DeferredScreenshotTests(unittest.TestCase):
    def setUp(self):
        backend=patch.dict(os.environ,{'SCOUT_ANDROID_DRIVER':'adb'})
        backend.start();self.addCleanup(backend.stop)

    def fake(self):
        fake=Mock();fake.installed.return_value=True;fake.wait_for_content.return_value=FIRST
        fake.foreground.return_value='example.app';fake.observe.side_effect=[FIRST,SECOND]
        fake.wait_for_change.return_value=SECOND
        fake.command.return_value=SimpleNamespace(stdout=b'')
        return fake

    def run_agent(self,fake,directory,decisions):
        with patch('scout_mobile.runner.agent.AndroidDevice',return_value=fake),patch('scout_mobile.runner.agent.choose',side_effect=decisions):
            return Agent(RunConfig('example.app','fake',{'goal':'Reach the end'},Path(directory),expected_text='All set')).run()

    def test_step_screenshot_overlaps_the_next_decision_and_finishes_before_the_next_action(self):
        fake=self.fake();events=[]
        second_decision=threading.Event()
        def screenshot(path):
            if Path(path).name=='001.png.part':
                self.assertTrue(second_decision.wait(2),'capture did not overlap the next decision')
                events.append('capture 001')
            Path(path).write_bytes(b'png')
        fake.screenshot.side_effect=screenshot
        fake.swipe.side_effect=lambda *_:events.append('swipe')
        swipe={'operation':'SWIPE_UP','target':None,'confidence':1,'model':'test','latency_ms':1,'jev':{}}
        plan=[dict(TAP),swipe,dict(DONE)]
        def decide(*_args,**_kwargs):
            events.append('decide')
            if events.count('decide')==2:second_decision.set()
            return plan[events.count('decide')-1]
        with tempfile.TemporaryDirectory() as directory:
            with patch('scout_mobile.runner.agent.AndroidDevice',return_value=fake),patch('scout_mobile.runner.agent.choose',side_effect=decide):
                result=Agent(RunConfig('example.app','fake',{'goal':'Reach the end'},Path(directory),expected_text='All set')).run()
            names=sorted(path.name for path in Path(directory).iterdir())
        self.assertEqual(result['status'],'Passed')
        step=next(entry for entry in result['steps'] if entry.get('operation')=='TAP')
        self.assertEqual(step['screenshot'],'001.png')
        self.assertTrue(step['timings_ms']['screenshot_deferred'])
        self.assertIn('001.png',names)
        self.assertFalse([name for name in names if name.endswith('.part')])
        # decide #2 runs while 001 is capturing; the swipe waits for the capture.
        self.assertEqual(events[:4],['decide','decide','capture 001','swipe'])

    def test_failed_background_capture_is_reported(self):
        fake=self.fake()
        def screenshot(path):
            if Path(path).name.startswith('001'):raise DeviceError('screencap failed')
            Path(path).write_bytes(b'png')
        fake.screenshot.side_effect=screenshot
        with tempfile.TemporaryDirectory() as directory:
            result=self.run_agent(fake,directory,[dict(TAP),dict(DONE)])
        self.assertEqual(result['status'],'Passed')
        self.assertIn('screenshot capture failed for 001.png',result['notes'])

    def test_failed_capture_stops_before_the_next_action(self):
        fake=self.fake();fake.observe.side_effect=[FIRST,SECOND,SECOND]
        def screenshot(path):
            if Path(path).name.startswith('001'):raise DeviceError('screencap failed')
            Path(path).write_bytes(b'png')
        fake.screenshot.side_effect=screenshot
        second_tap={'operation':'SWIPE_UP','target':None,'confidence':1,'model':'test','latency_ms':1,'jev':{}}
        with tempfile.TemporaryDirectory() as directory:
            result=self.run_agent(fake,directory,[dict(TAP),second_tap])
        self.assertEqual(result['status'],'Execution error')
        self.assertIn('Screenshot 001.png could not be captured',result['notes'])
        fake.swipe.assert_not_called()

    def test_capture_stays_synchronous_after_credentials_are_used(self):
        with tempfile.TemporaryDirectory() as directory:
            fake=self.fake();fake.screenshot.side_effect=lambda path:Path(path).write_bytes(b'png')
            with patch('scout_mobile.runner.agent.AndroidDevice',return_value=fake):
                agent=Agent(RunConfig('example.app','fake',{'goal':'x'},Path(directory)))
            agent.credential_used=True
            self.assertEqual(agent.screenshot_deferred(SECOND,4),'004.png')
            self.assertEqual(agent._pending_screenshots,[])
            self.assertTrue((Path(directory)/'004.png').is_file())


if __name__=='__main__':unittest.main()
