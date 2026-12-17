"""App health: accessibility lint and crash/ANR capture. Synthetic hierarchies and logcat text; no device is used."""
import unittest
from types import SimpleNamespace

from scout_mobile.contracts import a11y, app_failures
from scout_mobile import driver
from scout_mobile.devices.device import Screen
from scout_mobile.engine.nodes.health import AccessibilityAudit, AppFailureWatch

import test_driver as td
from test_driver import FakeDevice, PACKAGE, button, screen


# These tests check what the guards refuse; guards are off by default, so turn them on here.
_GUARDS_ON = __import__('unittest.mock', fromlist=['patch']).patch.dict(__import__('os').environ, {'SCOUT_GUARDS': 'on'})


def setUpModule():
    _GUARDS_ON.start()


def tearDownModule():
    _GUARDS_ON.stop()


# Pixel-like: 1080x2400 at 420 dpi, so 48 dp = 126 px.
ANDROID = f'''<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="{PACKAGE}" bounds="[0,0][1080,2400]" clickable="false">
    <node class="android.widget.ImageButton" package="{PACKAGE}" resource-id="{PACKAGE}:id/menu" content-desc="" text="" clickable="true" bounds="[40,100][166,226]"/>
    <node class="android.widget.Button" package="{PACKAGE}" text="Save" clickable="true" bounds="[300,120][380,180]"/>
    <node class="android.view.View" package="{PACKAGE}" clickable="true" bounds="[400,100][700,300]"><node class="android.widget.TextView" text="Profile" bounds="[420,120][680,180]"/></node>
    <node class="android.widget.Button" package="{PACKAGE}" text="Disabled" clickable="true" enabled="false" bounds="[800,100][840,140]"/>
    <node class="android.widget.FrameLayout" package="{PACKAGE}" clickable="true" bounds="[0,400][1080,2000]"/>
    <node class="androidx.recyclerview.widget.RecyclerView" package="{PACKAGE}" scrollable="true" bounds="[0,2000][1080,2300]">
      <node class="android.widget.CheckBox" package="{PACKAGE}" text="Cut" checkable="true" bounds="[40,2260][120,2300]"/>
    </node>
    <node class="android.widget.EditText" package="{PACKAGE}" hint="Email" bounds="[40,500][1040,640]"/>
  </node>
  <node class="android.widget.Button" package="com.google.android.inputmethod.latin" text="" clickable="true" bounds="[0,2300][60,2340]"/>
</hierarchy>'''

IOS = '''<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" x="0" y="0" width="390" height="844">
  <XCUIElementTypeButton type="XCUIElementTypeButton" name="close" label="" enabled="true" visible="true" x="10" y="50" width="30" height="30"/>
  <XCUIElementTypeButton type="XCUIElementTypeButton" name="Next" label="Next" enabled="true" visible="true" x="100" y="700" width="190" height="50"/>
  <XCUIElementTypeTextField type="XCUIElementTypeTextField" label="" placeholderValue="Search" enabled="true" visible="true" x="20" y="120" width="350" height="44"/>
  <XCUIElementTypeKeyboard type="XCUIElementTypeKeyboard" x="0" y="544" width="390" height="300">
    <XCUIElementTypeKey type="XCUIElementTypeKey" label="" x="0" y="600" width="20" height="20"/>
  </XCUIElementTypeKeyboard>
</XCUIElementTypeApplication></AppiumAUT>'''

LOG = f'''--------- beginning of events
1765790000.100  1000  1500 I am_crash: [12345,10123,com.other.app,1,java.lang.IllegalStateException,elsewhere,Other.java,9,0]
1765790010.250  1000  1500 I am_crash: [23456,10200,{PACKAGE},952647236,java.lang.NullPointerException,Attempt to invoke virtual method, on a null object,MainActivity.kt,42,0]
--------- beginning of crash
1765790010.200 23456 23456 E AndroidRuntime: FATAL EXCEPTION: main
1765790010.200 23456 23456 E AndroidRuntime: Process: {PACKAGE}, PID: 23456
1765790010.200 23456 23456 E AndroidRuntime: java.lang.NullPointerException: Attempt to invoke virtual method
1765790010.200 23456 23456 E AndroidRuntime: \tat {PACKAGE}.MainActivity.onClick(MainActivity.kt:42)
1765790020.000  1000  1500 I am_anr: [0,34567,{PACKAGE}:sync,952647236,Input dispatching timed out (Waiting to send key event)]
1765790030.000  6000  6000 F DEBUG   : *** *** *** *** *** *** *** *** *** *** *** *** *** *** *** ***
1765790030.000  6000  6000 F DEBUG   : pid: 45678, tid: 45690, name: RenderThread  >>> {PACKAGE} <<<
1765790030.000  6000  6000 F DEBUG   : signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0
1765789000.000 11111 11111 E AndroidRuntime: Process: {PACKAGE}, PID: 11111
'''


class AccessibilityLintTests(unittest.TestCase):
    def test_android_flags_unnamed_and_small_controls_and_skips_the_rest(self):
        found = a11y.audit('Android', ANDROID, 1080, 2400, 420, PACKAGE)
        self.assertEqual(found['minimum_target'], '48 dp')
        unnamed = [item for item in found['items'] if item['issue'] == 'no_name']
        small = [item for item in found['items'] if item['issue'] == 'small_target']
        # The menu icon has no name but is 48 dp; the keyboard key belongs to another package.
        self.assertEqual([item.get('id') for item in unnamed], ['menu'])
        self.assertEqual(found['unnamed_controls'], 1)
        # Save is 30x23 dp. Profile (named by its child, 114x76 dp), the disabled button, the full-width container,
        # the checkbox cut by its list and the email field (named by its hint) are not flagged.
        self.assertEqual([(item.get('label'), item['size']) for item in small], [('Save', '30x23 dp')])
        self.assertIn('confirm on a screenshot', found['note'])

    def test_android_without_density_reports_names_only(self):
        found = a11y.audit('Android', ANDROID, 1080, 2400, 0, PACKAGE)
        self.assertEqual(found['small_targets'], 0)
        self.assertEqual(found['unnamed_controls'], 1)
        self.assertEqual(found['minimum_target'], 'unknown (no density)')

    def test_ios_uses_points_labels_and_placeholders_and_skips_the_keyboard(self):
        found = a11y.audit('iOS', IOS, 390, 844)
        self.assertEqual([(item['issue'], item['class'], item.get('id')) for item in found['items']],
                         [('no_name', 'Button', 'close'), ('small_target', 'Button', 'close')])
        self.assertEqual(found['items'][1]['size'], '30x30 pt')

    def test_clean_screen_web_and_bad_xml_pass(self):
        clean = f'<hierarchy><node class="android.widget.Button" package="{PACKAGE}" text="OK" clickable="true" bounds="[0,100][600,300]"/></hierarchy>'
        self.assertIsNone(a11y.audit('Android', clean, 1080, 2400, 420, PACKAGE))
        self.assertIsNone(a11y.audit('Web', ANDROID, 1080, 2400))
        self.assertIsNone(a11y.audit('Android', '<hierarchy', 1080, 2400, 420))

    def test_merge_lists_each_control_once_across_screens(self):
        first = a11y.audit('Android', ANDROID, 1080, 2400, 420, PACKAGE)
        merged = a11y.merge([first, None, first])
        self.assertEqual(merged['screens_with_findings'], 2)
        self.assertEqual((merged['unnamed_controls'], merged['small_targets']), (1, 1))
        self.assertIsNone(a11y.merge([None]))


class AppFailureParseTests(unittest.TestCase):
    def test_parses_crash_anr_and_native_crash_of_the_package_only(self):
        found = app_failures.parse(LOG, PACKAGE, since=1765789500.0)
        self.assertEqual([(item['kind'], item['pid']) for item in found], [('crash', 23456), ('anr', 34567), ('crash', 45678)])
        crash, anr, native = found
        # The message keeps its own comma; file, line and the recoverable flag are dropped.
        self.assertEqual(crash['summary'], 'java.lang.NullPointerException: Attempt to invoke virtual method, on a null object')
        self.assertEqual(crash['detail'][1], f'Process: {PACKAGE}, PID: 23456')
        self.assertEqual(anr['process'], f'{PACKAGE}:sync')
        self.assertIn('Input dispatching timed out', anr['summary'])
        self.assertTrue(native['summary'].startswith('Native crash: signal 11 (SIGSEGV)'))
        self.assertFalse(any('***' in line for line in native['detail']))

    def test_note_and_log_section(self):
        found = app_failures.parse(LOG, PACKAGE, since=1765789500.0)
        note = app_failures.describe(found, since=1765790000.0)
        self.assertTrue(note.startswith('App failures in the device log: crash of com.example.app at +10 s (java.lang.NullPointerException'))
        self.assertIn('ANR of com.example.app:sync at +20 s', note)
        section = app_failures.log_section(found)
        self.assertIn('--- CRASH com.example.app pid 23456', section)
        self.assertTrue(section.endswith('--- end of app failures\n'))
        self.assertEqual(app_failures.describe([]), '')

    def test_system_dialog_trigger(self):
        self.assertTrue(app_failures.SYSTEM_DIALOG.search("Example keeps stopping · App info · Close app"))
        self.assertTrue(app_failures.SYSTEM_DIALOG.search("Example isn’t responding"))
        self.assertFalse(app_failures.SYSTEM_DIALOG.search('Stop the timer'))


class HealthDevice(FakeDevice):
    """A fake Android device with the reads app health uses."""
    log = ''
    def epoch(self):return 1765789500.0
    def density(self):return 420
    def failure_log(self, since):
        self.log_reads = getattr(self, 'log_reads', 0) + 1
        return self.log


def health_screen(xml, text='Home'):
    return Screen(xml, [], text, str(hash((xml, text))), 1080, 2400)


class HealthNodeTests(unittest.TestCase):
    def agent(self, device, platform='Android'):
        from scout_mobile.runner.agent import Agent
        agent = Agent.__new__(Agent)
        agent.platform, agent.device, agent.secrets = platform, device, ['tester@example.com']
        agent.config = SimpleNamespace(package=PACKAGE)
        agent.failure_since, agent._failures_seen, agent.accessibility_found, agent.last_accessibility = None, set(), [], None
        return agent

    def test_failure_watch_reads_the_log_only_when_the_app_left_or_a_dialog_shows(self):
        device = HealthDevice(None)
        device.log = LOG
        agent = self.agent(device)
        agent.start_failure_watch()
        node, entry = AppFailureWatch(), {}
        ctx = SimpleNamespace(agent=agent, entry=entry, next_screen=health_screen('<hierarchy/>'), settled_foreground=PACKAGE)
        node.run(ctx)
        self.assertEqual((entry, getattr(device, 'log_reads', 0)), ({}, 0))
        ctx.settled_foreground = 'com.android.launcher3'
        node.run(ctx)
        self.assertEqual([item['pid'] for item in entry['app_failures']], [23456, 34567, 45678])
        # Already reported failures are not reported again on a later step.
        later = {}
        node.run(SimpleNamespace(agent=agent, entry=later, next_screen=health_screen('<hierarchy/>', 'Example keeps stopping'), settled_foreground=PACKAGE))
        self.assertEqual(later, {})
        # The run's result still lists them all.
        self.assertEqual(len(agent.app_failures()), 3)

    def test_failure_watch_is_off_on_ios_and_without_a_start_time(self):
        agent = self.agent(HealthDevice(None), platform='iOS')
        agent.start_failure_watch()
        self.assertIsNone(agent.failure_since)
        self.assertEqual(agent.app_failures(), [])

    def test_accessibility_node_records_a_screen_once(self):
        agent = self.agent(HealthDevice(None))
        node = AccessibilityAudit()
        first, second = {}, {}
        node.run(SimpleNamespace(agent=agent, entry=first, next_screen=health_screen(ANDROID)))
        node.run(SimpleNamespace(agent=agent, entry=second, next_screen=health_screen(ANDROID, 'Home again')))
        self.assertEqual(first['accessibility']['unnamed_controls'], 1)
        self.assertNotIn('accessibility', second)
        self.assertEqual(len(agent.accessibility_found), 1)

    def test_a_failing_device_read_never_breaks_the_step(self):
        class Broken(HealthDevice):
            def density(self):raise OSError('adb gone')
            def failure_log(self, since):raise OSError('adb gone')
        agent = self.agent(Broken(None))
        agent.failure_since = 1.0
        self.assertIsNone(agent.accessibility(health_screen(ANDROID)))
        self.assertEqual(agent.app_failures(), [])


class DriverHealthTests(td.DriverTests):
    """Reuses the driver test harness with a device that has a log and a density."""
    def start_health(self, first):
        fake = HealthDevice(first)
        original = driver.DriverSession.__init__

        def init(session, *args, **kwargs):
            original(session, *args, **kwargs)
            session.agent.device = session.device = fake
        from unittest.mock import patch
        with patch.object(driver.DriverSession, '__init__', init):
            reply = driver.start('Android', PACKAGE, 'fake-health')
        return reply, fake

    def test_snapshot_reports_accessibility_once_and_a_crash_after_an_action(self):
        first = screen(button('Continue', 'app:id/continue'))
        first.xml = ANDROID
        reply, fake = self.start_health(first)
        self.assertEqual(reply['data']['snapshot']['accessibility']['unnamed_controls'], 1)
        session = reply['data']['session_id']
        again = driver.call(session, 'snapshot', 'snapshot')
        self.assertNotIn('accessibility', again['data'])
        tap = fake.tap

        def crash_on_tap(target, screen=None):
            tap(target, screen)
            fake.log, fake.package = LOG, 'com.android.launcher3'  # the app crashed and is gone from the front
        fake.tap = crash_on_tap
        tapped = driver.call(session, 'tap', 'tap', self.ref(reply, 'Continue'))
        failures = tapped['data']['snapshot']['app_failures']
        self.assertEqual([item['kind'] for item in failures], ['crash', 'anr', 'crash'])
        self.assertIn('crashed or stopped responding', tapped['data']['snapshot']['warning'])
        # The next refused action's snapshot does not repeat them.
        refused = driver.call(session, 'tap', 'tap', self.ref(reply, 'Continue'))
        self.assertEqual(refused['error']['code'], 'APP_BOUNDARY')
        self.assertNotIn('app_failures', refused['snapshot'])
        ended = driver.end(session)
        result = __import__('json').loads(next(self.root.glob('runner-output/*/result.json')).read_text())
        self.assertEqual(len(result['app_failures']), 3)
        self.assertIn('App failures in the device log: crash of com.example.app', result['notes'])
        self.assertIn('--- CRASH com.example.app pid 23456', result['app_logs'])
        self.assertEqual(result['accessibility']['unnamed_controls'], 1)
        self.assertEqual(ended['data']['status'] if 'data' in ended else ended['status'], 'Inconclusive')


# Do not rerun every inherited driver test under this module.
for _name in [name for name in vars(td.DriverTests) if name.startswith('test_')]:
    setattr(DriverHealthTests, _name, None)


if __name__ == '__main__':
    unittest.main()
