"""Account switching against a simulated app built from screens seen in real runs. No device, login or dashboard is used."""
import os
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from scout_mobile.runner import account_switch
from scout_mobile.jobs import batch, library_sessions
from scout_mobile import mcp_server
from scout_mobile.runner.account_switch import SwitchFailed, Switcher
from checks.tool_patch import patch_tools

PACKAGE = 'com.torilab.twomi.uat'
TABS = ['Home', 'Buddies', 'Create', 'Inbox']


class FakeApp:
    """Stands in for a driver session: the same snapshot shape, and only the taps the real screens offer."""

    def __init__(self, logins, current=None, password_ok=True, known_email=True, promo=False, tip=False, permission=False, picker=False, stuck=False, kicked=False, agreement=False, consent=True, new_ui=False):
        # logins: {email: [(name, username), ...]}; current: (email, username) or None when signed out.
        self.logins, self.current, self.password_ok, self.known_email = logins, current, password_ok, known_email
        self.scrolled = 0
        self.package, self.stuck, self.backs, self.launches = PACKAGE, stuck, 0, 0
        self.agent = type('Agent', (), {'config': type('Config', (), {'allow_consent': consent})()})()
        self.agreed, self.agreement_next, self.new_ui = False, False, new_ui
        self.page, self.typed, self.taps, self.email = 'kicked' if kicked else 'agreement' if agreement else 'picker' if picker else 'permission' if permission else 'promo' if promo else 'tip' if tip else 'home', [], [], 'qa'

    def view(self):
        if self.page == 'kicked':return 'We Detected a New Login · Your account was accessed from another device. · OK · Login', ['OK', 'Login']
        if self.page == 'agreement':return 'User Agreement and Consent · By checking the I Agree box · I Agree · Start', ['I Agree', *(['Start'] if self.agreed else [])]
        if self.page == 'picker':return 'Select a photo · Recent · Downloads', ['Recent', 'Downloads']
        if self.page == 'permission':return 'Allow Twomi DEV to record audio? · While using the app · Only this time · Don\u2019t allow', ['While using the app', 'Only this time', 'Don\u2019t allow']
        if self.page == 'promo':return 'Winter Memories', ['Close']
        if self.page == 'tip':return 'Swipe up to see more · Live TV show', ['Account']
        if self.page == 'home':return 'Short videos · Live TV show', ['Account']
        if self.page == 'account' and not self.current:return 'Log in and start enjoying the world of Twomi!\nYou can also sign up from here. · Login', ['More options', 'Login', *TABS]
        if self.page == 'account' and self.new_ui:
            name = next(n for n, u in self.logins[self.current[0]] if u == self.current[1])
            return f'{self.current[1]} · {name} · 0 · Follower · Edit · Video', [self.current[1], 'More options', 'Edit', *TABS]
        if self.page == 'account':
            name = next(n for n, u in self.logins[self.current[0]] if u == self.current[1])
            return f'0 · Follower · Edit · {name} · {self.current[1]} · Video', ['Switch', 'More options', *TABS]
        if self.page == 'list':
            rows = [(n, u) for n, u in self.logins[self.current[0]] if u != self.current[1]][self.scrolled:][:3]
            return 'Switch account profile · ' + ''.join(f'{n} · {u} · 0 Followers · ' for n, u in rows) + 'Create avatar · Manage accounts', ['Close sheet', *[n for n, _ in rows], 'Create avatar', 'Manage accounts']
        if self.page == 'menu':return 'User Settings · Help Centre', ['User Settings', 'Help Centre']
        if self.page == 'settings':return 'User Settings · USER INFORMATION · Login', ['Back', 'Language']
        if self.page == 'settings_end':return 'User Settings · Delete Account · Log out', ['Back', 'Delete Account', 'Log out']
        if self.page == 'confirm':return 'Log out · Are you sure you want to log out? · Cancel · OK', ['Close sheet', 'Cancel', 'OK']
        if self.page == 'email':return 'Login or Register · Your email · Next', ['Back', '#', 'Next', 'Google']
        if self.page == 'password':return 'Enter your password · Forgot your password? · Login with code · Login', ['Back', '#', 'Login with code', 'Login']
        if self.page == 'code':return 'Enter the code we sent you', ['Back', '#', 'Register']

    def snapshot(self):
        text, labels = self.view()
        return {'text': text, 'fingerprint': text, 'foreground': 'com.android.permissioncontroller' if self.page == 'permission' else 'com.google.android.documentsui' if self.page == 'picker' else PACKAGE, 'elements': [
            {'ref': label, 'role': 'textbox', 'actions': ['TYPE_TEXT']} if label == '#' else {'ref': label, 'label': label, 'role': 'control', 'actions': ['TAP']} for label in labels]}

    def swipe(self, direction, text=None):
        if self.page == 'list' and text in self.view()[1]:self.scrolled = min(self.scrolled + 2, max(0, len(self.logins[self.current[0]]) - 4))
        if self.page == 'settings':self.page = 'settings_end'
        if self.page == 'tip':self.page = 'home'

    def back(self):
        self.backs += 1
        if self.page == 'picker' and not self.stuck:self.page = 'home'

    @property
    def device(self):
        app = self
        class Device:
            def launch(self, package):app.launches += 1;app.page = 'home'
            def wait_for_content(self, seconds):pass
        return Device()

    def type(self, ref, credential):
        self.typed.append(credential)

    def tap(self, label):
        assert label in self.view()[1] and self.page != 'tip', (self.page, label)
        self.taps.append(label)
        rows = dict(self.logins[self.current[0]]) if self.current else {}
        if self.page == 'kicked' and label == 'OK':self.current, self.page = None, 'agreement' if self.agreement_next else 'home';return
        if self.page == 'agreement':
            if label == 'I Agree':self.agreed = True
            else:self.page = 'home'
            return
        if self.page == 'account' and self.new_ui and self.current and label == self.current[1]:self.page = 'list';return
        if self.page == 'list' and label in rows:self.current, self.page = (self.current[0], rows[label]), 'home'
        elif self.page == 'confirm' and label == 'OK':self.current, self.page = None, 'home'
        elif self.page == 'email' and label == 'Next':self.page = 'password' if self.known_email else 'code'
        elif self.page == 'password' and label == 'Login':
            if self.password_ok:self.current, self.page = (self.email, self.logins[self.email][0][1]), 'home'
        else:self.page = {'Don\u2019t allow': 'home', 'Close': 'home', 'Close sheet': 'account', 'Account': 'account', 'Switch': 'list', 'More options': 'menu',
                          'User Settings': 'settings', 'Log out': 'confirm', 'Login': 'email'}[label]


class Clock:
    """Makes waits instant: sleeping moves the clock."""
    def __init__(self):self.now = 0.0
    def monotonic(self):self.now += .01;return self.now
    def sleep(self, seconds):self.now += seconds


class SwitcherTest(unittest.TestCase):
    LOGINS = {'qa': [('Dog', 'qa_dog'), ('Cat', 'qa_cat')], 'other': [('Owl', 'someone')]}

    def setUp(self):
        patcher = patch.object(account_switch, 'time', Clock());patcher.start();self.addCleanup(patcher.stop)

    def app(self, current=None, **options):return FakeApp(self.LOGINS, current, **options)

    def test_already_in_place_needs_nothing(self):
        app = self.app(('qa', 'qa_dog'), promo=True)
        self.assertEqual(Switcher(app, False).ensure('QA_Dog'), 'already signed in')
        self.assertEqual((app.taps, app.typed), (['Close', 'Account'], []))

    def test_account_further_down_the_list_is_found(self):
        logins = {'qa': [(f'Name{n}', f'qa_{n}') for n in range(9)]}
        app = FakeApp(logins, ('qa', 'qa_0'))
        self.assertEqual(Switcher(app, False).ensure('qa_8'), 'picked in the Switch list')

    def test_permission_dialog_left_by_a_case_is_denied(self):
        app = self.app(('qa', 'qa_dog'), permission=True)
        self.assertEqual(Switcher(app, False).ensure('qa_dog'), 'already signed in')
        self.assertEqual(app.taps, ['Don\u2019t allow', 'Account'])  # never one of the grant buttons

    def test_photo_picker_left_by_a_case_is_closed_with_back(self):
        app = self.app(('qa', 'qa_dog'), picker=True)
        self.assertEqual(Switcher(app, False).ensure('qa_dog'), 'already signed in')
        self.assertEqual((app.backs, app.launches, app.taps), (1, 0, ['Account']))  # nothing chosen in the picker

    def test_app_is_relaunched_when_back_does_not_leave_another_app(self):
        app = self.app(('qa', 'qa_dog'), picker=True, stuck=True)
        self.assertEqual(Switcher(app, False).ensure('qa_dog'), 'already signed in')
        self.assertEqual((app.backs, app.launches), (3, 1))

    def test_swipe_up_tip_is_followed_before_tapping(self):
        self.assertEqual(Switcher(self.app(('qa', 'qa_dog'), tip=True), False).ensure('qa_dog'), 'already signed in')

    def test_new_login_dialog_and_agreement_after_a_reinstall(self):
        app = self.app(None, kicked=True)
        app.agreement_next = True
        self.assertEqual(Switcher(app, True).ensure('qa_dog'), 'signed in')
        self.assertEqual(app.taps[:3], ['OK', 'I Agree', 'Start'])
        self.assertEqual(app.current, ('qa', 'qa_dog'))

    def test_agreement_is_never_accepted_without_consent(self):
        with self.assertRaisesRegex(account_switch.SwitchFailed, 'consent is not allowed'):
            Switcher(self.app(('qa', 'qa_dog'), agreement=True, consent=False), False).ensure('qa_dog')

    def test_from_1_22_the_username_opens_the_account_list(self):
        app = self.app(('qa', 'qa_dog'), new_ui=True)
        self.assertEqual(Switcher(app, False).ensure('qa_dog'), 'already signed in')
        app = self.app(('qa', 'qa_dog'), new_ui=True)
        self.assertEqual(Switcher(app, False).ensure('qa_cat'), 'picked in the Switch list')
        self.assertIn('qa_dog', app.taps)  # the username at the top, not a Switch button

    def test_same_login_uses_the_switch_list_without_a_password(self):
        app = self.app(('qa', 'qa_dog'))
        self.assertEqual(Switcher(app, False).ensure('qa_cat'), 'picked in the Switch list')
        self.assertEqual((app.current, app.typed), (('qa', 'qa_cat'), []))
        self.assertNotIn('Log out', app.taps)

    def test_other_login_signs_out_and_in_once(self):
        app = self.app(('other', 'someone'))
        self.assertEqual(Switcher(app, True).ensure('qa_cat'), 'signed in')
        self.assertEqual((app.current, app.typed), (('qa', 'qa_cat'), ['email', 'password']))
        self.assertNotIn('Delete Account', app.taps)

    def test_without_a_saved_login_the_phone_is_never_signed_out(self):
        for target in ('qa_cat', None):
            app = self.app(('other', 'someone'))
            with self.assertRaises(SwitchFailed):Switcher(app, False).ensure(target)
            self.assertEqual(app.current, ('other', 'someone'))

    def test_guest_is_signed_out(self):
        app = self.app(('qa', 'qa_dog'))
        self.assertEqual(Switcher(app, True).ensure(None), 'signed out')
        self.assertIsNone(app.current)
        self.assertEqual(Switcher(app, False).ensure(None), 'already signed out')

    def test_wrong_password_is_tried_once(self):
        app = self.app(password_ok=False)
        with self.assertRaisesRegex(SwitchFailed, 'did not accept'):Switcher(app, True).ensure('qa_dog')
        self.assertEqual(app.typed, ['email', 'password'])

    def test_sign_up_or_code_screen_stops_before_anything_is_created(self):
        app = self.app(known_email=False)
        with self.assertRaisesRegex(SwitchFailed, 'did not ask for a password'):Switcher(app, True).ensure('qa_dog')
        self.assertEqual(app.typed, ['email'])
        self.assertNotIn('Register', app.taps)

    def test_username_must_match_whole(self):
        app = self.app(('qa', 'qa_dog'))
        with self.assertRaisesRegex(SwitchFailed, 'not under'):Switcher(app, False).ensure('qa_do')

    def test_signed_in_but_not_the_wanted_account(self):
        with self.assertRaisesRegex(SwitchFailed, 'not under the saved login'):Switcher(self.app(), True).ensure('someone')

    def test_steps_that_may_leave_another_account(self):
        for label in ('Log out', 'Switch', 'Create avatar', 'Bring Mio to life · 1 ticket'):
            self.assertTrue(account_switch.may_change_account([{'label': label}]), label)
        self.assertFalse(account_switch.may_change_account([{'label': 'Next'}, {'label': None}]))


def case(title):
    return {'id': str(uuid.uuid4()), 'revision': 1, 'title': title, 'goal': 'G', 'steps': 'S', 'expected': 'E', 'app_id': PACKAGE, 'platform': 'Android', 'project': 'P', 'suite': 'S'}


class ActorRunTest(unittest.TestCase):
    def run_plan(self, shape, results, checks, steps=None, edit=None, phones=None, **changes):
        """shape: [(actor, username, count)]; results: statuses in order; checks: {username: ok}."""
        cases, plan = [], []
        for actor, username, count in shape:
            group = [case(f'{actor}-{n}') for n in range(count)]
            cases += group;plan.append({'actor': actor, 'username': username, 'case_ids': [c['id'] for c in group]})
        for item in cases:item.update((edit or {}).get(item['title'], {}))
        client = Mock(url='http://localhost:5173');client.request.return_value = {'cases': cases};client.library.return_value = {'items': []}
        started, checked, order = [], [], iter(results)

        def start(payload, lock):
            started.append(payload);return str(len(started))

        def snapshot(run_id):
            return {'status': 'completed', 'cleanup_complete': True, 'result': {'status': statuses[int(run_id) - 1], **({'reason_code': 'model_unsure'} if statuses[int(run_id) - 1] == 'Inconclusive' else {})}, 'steps': (steps or {}).get(int(run_id), [])}
        statuses = list(order)

        def ensure(platform, package, serial, adb, actor, username, any_login, account=None):
            checked.append(username);return {'actor': actor, 'username': username, 'ok': checks.get(username, True), 'run_id': f'check-{len(checked)}', 'why': 'No login is saved.'}
        packet = {'request_id': str(uuid.uuid4()), 'dashboard_url': client.url, 'workspace_id': str(uuid.uuid4()), 'cases': [{'id': c['id'], 'revision': 1} for c in cases],
                  'serial': 'phone', 'conditions_confirmed': True, 'start_mode': 'relaunch', 'actor_plan': plan, **changes}
        with tempfile.TemporaryDirectory() as folder, patch.object(library_sessions, 'STORE', Path(folder)), patch.object(library_sessions, 'DashboardClient', return_value=client), \
                patch.object(library_sessions, 'connected', **({'side_effect': phones} if phones else {'return_value': ['phone']})), patch.object(library_sessions, 'PAUSE_SECONDS', 0), \
                patch.object(batch, 'free_bytes', return_value=batch.MIN_FREE_BYTES), patch.object(library_sessions, 'load_local_env'), patch.object(library_sessions, 'sync_run', return_value={}), \
                patch.object(library_sessions.dashboard_jobs, 'start', start), patch.object(library_sessions.dashboard_jobs, 'snapshot', snapshot), \
                patch.object(account_switch, 'ensure_account', ensure), patch.object(account_switch, 'any_login_possible', lambda plan: True), \
                patch.object(account_switch, 'credentials', lambda actor, username=None: (f'{actor}@x.test', 'Pw-123')):
            sessions, lock = library_sessions.Sessions(), threading.Lock()
            identity = sessions.start(packet, lock)['session_id']
            deadline = time.monotonic() + 10
            while lock.locked() and time.monotonic() < deadline:time.sleep(.01)
            self.assertFalse(lock.locked())
            saved = (Path(folder) / f'{identity}.json').read_text()
            return sessions.snapshot(identity), started, checked, saved, client

    def test_one_check_per_account_and_failures_do_not_stop_the_run(self):
        session, started, checked, saved, _ = self.run_plan([('creator', 'qa_dog', 3), ('guest', None, 1)], ['Failed', 'Blocked', 'Passed', 'Passed'], {})
        self.assertEqual([row['status'] for row in session['outcomes']], ['Failed', 'Blocked', 'Passed', 'Passed'])
        self.assertEqual(checked, ['qa_dog', None])
        self.assertEqual([item['account_username'] for item in started], ['qa_dog'] * 3 + [''])
        self.assertEqual([item['_account_check'] for item in started], [('check-1',)] * 3 + [('check-2',)])
        self.assertEqual((session['status'], session['held'], session['skipped_case_ids']), ('completed', [], []))
        self.assertNotIn('Pw-123', saved);self.assertNotIn('@x.test', saved)

    def test_failed_account_holds_only_its_own_cases(self):
        session, started, checked, _, client = self.run_plan([('creator', 'qa_dog', 2), ('newcomer', 'qa_new', 2)], ['Passed', 'Passed'], {'qa_dog': False})
        self.assertEqual(checked, ['qa_dog', 'qa_new', 'qa_dog'])  # One more try at the end.
        self.assertEqual([item['case']['title'] for item in started], ['newcomer-0', 'newcomer-1'])
        self.assertEqual([(item['actor'], len(item['case_ids'])) for item in session['held']], [('creator', 2)])
        notes = [call.args[1]['body'] for call in client.request.call_args_list if call.args[0] == '/api/notes']
        self.assertEqual(len(notes), 2);self.assertIn('No login is saved.', notes[0])

    def test_account_is_checked_again_after_a_case_that_may_change_it(self):
        _, _, checked, _, _ = self.run_plan([('creator', 'qa_dog', 3)], ['Passed'] * 3, {}, steps={1: [{'label': 'Bring Mio to life'}]})
        self.assertEqual(checked, ['qa_dog', 'qa_dog'])

    def test_one_lost_case_does_not_stop_the_rest_but_repeated_errors_do(self):
        session, started, _, _, _ = self.run_plan([('creator', 'qa_dog', 5)], ['Execution error'] * 4 + ['Passed'] * 5, {})
        self.assertEqual((len(started), session.get('stop_reason')), (9, None))
        self.assertEqual((session['report']['counts'], session['report']['retried']), ({'passed': 5, 'failed': 0, 'could_not_run': 0}, 4))
        session, started, _, _, client = self.run_plan([('creator', 'qa_dog', 8)], ['Execution error'] * 8, {})
        self.assertEqual((len(started), session['stop_reason'], len(session['skipped_case_ids'])), (6, 'repeated_errors', 2))
        self.assertEqual(session['report']['counts'], {'passed': 0, 'failed': 0, 'could_not_run': 8})

    def test_unclear_case_gets_one_more_try_unless_it_may_spend(self):
        spends = {'creator-1': {'preconditions': 'Signed in. Spends about 2 tickets.'}}
        session, started, _, _, _ = self.run_plan([('creator', 'qa_dog', 3)], ['Inconclusive', 'Inconclusive', 'Failed', 'Passed'], {}, edit=spends, ticket_limit=2)
        self.assertEqual([item['case']['title'] for item in started], ['creator-0', 'creator-1', 'creator-2', 'creator-0'])
        self.assertEqual([item['_spend'][0] for item in started], [0, 2, 0, 0])
        self.assertEqual(session['report']['counts'], {'passed': 1, 'failed': 1, 'could_not_run': 1})
        self.assertEqual(session['report']['could_not_run'][0]['why'], batch.WHY['model_unsure'])
        self.assertEqual(session['outcomes'][0]['first_run_id'], '1')

    def test_cases_over_the_ticket_limit_are_set_aside_with_a_reason(self):
        edit = {f'creator-{n}': {'preconditions': 'Signed in. Spends about 2 tickets.'} for n in range(2)}
        session, started, _, _, client = self.run_plan([('creator', 'qa_dog', 3)], ['Passed'] * 2, {}, edit=edit, ticket_limit=3)
        self.assertEqual([item['case']['title'] for item in started], ['creator-0', 'creator-2'])
        self.assertIn('1 of the 3 approved are left', session['report']['could_not_run'][0]['why'])
        self.assertIn('[Scout]\nNot run: It spends about 2', [c.args[1]['body'] for c in client.request.call_args_list if c.args[0] == '/api/notes'][0])

    def test_unplugged_phone_pauses_the_batch(self):
        with patch.object(library_sessions, 'PHONE_WAIT_SECONDS', .05):
            session, started, _, _, _ = self.run_plan([('creator', 'qa_dog', 2)], ['Passed'] * 2, {}, phones=[['phone'], ['phone'], [], ['phone']])
            self.assertEqual((len(started), session['waiting_for'], session['report']['counts']['passed']), (2, None, 2))
            session, started, _, _, _ = self.run_plan([('creator', 'qa_dog', 2)], ['Passed'], {}, phones=[['phone'], ['phone']] + [[]] * 50)
        self.assertEqual((len(started), session['stop_reason']), (1, 'phone_lost'))
        self.assertEqual(session['report']['could_not_run'][0]['why'], library_sessions.ENDED['phone_lost'])

    def test_a_case_cut_off_by_the_phone_dropping_runs_again_once(self):
        # At the start and before the first case: present; after the error: gone (the drop), then back.
        with patch.object(library_sessions, 'PHONE_WAIT_SECONDS', .05):
            session, started, _, _, _ = self.run_plan([('creator', 'qa_dog', 2)], ['Execution error', 'Passed', 'Passed'], {},
                                                      phones=[['phone'], ['phone'], [], [], ['phone']] + [['phone']] * 20)
        self.assertEqual([item['case']['title'] for item in started], ['creator-0', 'creator-0', 'creator-1'])
        self.assertEqual((session['report']['counts']['passed'], session['outcomes'][0]['first_run_id']), (2, '1'))

    def test_a_case_that_may_have_spent_is_not_run_again_after_a_drop(self):
        spends = {'creator-0': {'preconditions': 'Signed in. Spends about 1 ticket.'}}
        with patch.object(library_sessions, 'PHONE_WAIT_SECONDS', .05):
            session, started, _, _, _ = self.run_plan([('creator', 'qa_dog', 2)], ['Execution error', 'Passed'], {}, edit=spends, ticket_limit=1,
                                                      phones=[['phone'], ['phone'], [], ['phone']] + [['phone']] * 20)
        self.assertEqual([item['case']['title'] for item in started], ['creator-0', 'creator-1'])
        self.assertEqual(session['report']['could_not_run'][0]['why'], batch.WHY['phone_dropped'])

    def test_a_nearly_full_disk_is_refused_before_anything_runs(self):
        with patch.object(batch, 'MIN_FREE_BYTES', 10 ** 18), patch.object(batch, 'free_bytes', return_value=0):
            sessions = library_sessions.Sessions()
            client = Mock(url='u');client.request.return_value = {'cases': [one := case('x')]}
            with patch.object(library_sessions, 'DashboardClient', return_value=client), self.assertRaisesRegex(ValueError, 'Free some space'):
                sessions.start({'request_id': str(uuid.uuid4()), 'dashboard_url': 'u', 'workspace_id': str(uuid.uuid4()), 'cases': [{'id': one['id'], 'revision': 1}],
                                'serial': 'phone', 'conditions_confirmed': True, 'start_mode': 'relaunch', 'keep_going': True}, threading.Lock())

    def test_unsafe_plans_are_refused(self):
        for changes in ({'start_mode': 'current'}, {'account_username': 'x'}, {'test_account': {'email': 'a@x.test', 'password': 'Pw-1234'}}, {'actor_plan': []},
                        {'actor_plan': [{'actor': 'creator', 'username': 'qa_dog', 'case_ids': ['other']}]}):
            with self.assertRaises(ValueError, msg=changes):self.run_plan([('creator', 'qa_dog', 1)], ['Passed'], {}, **changes)


class ToolTest(unittest.TestCase):
    def report(self):
        rows = [('a', 'creator', 'main', 'ready'), ('b', 'creator', 'spare', 'ready'), ('c', 'creator', 'main', 'ready'), ('d', 'guest', None, 'ready'), ('e', 'newcomer', None, 'needs_fix')]
        return ({'cases': [{'case_id': i, 'title': i, 'actor': actor, 'account': account, 'status': status, 'why': ''} for i, actor, account, status in rows],
                 'counts': {}, 'database': '', 'fixes': [], 'ticket_warnings': [], 'logins_missing': [], 'auto_picked': []}, {i: {'id': i, 'title': i, 'revision': 3, 'preconditions': 'Spends 2 tickets.' if i == 'c' else ''} for i in 'abcde'})

    def call(self, **options):
        with patch_tools('_check_suite', return_value=self.report()), patch_tools('_library_dashboard', return_value=Mock(url='u')), \
                patch_tools('_bridge_request', return_value={'session_id': 's'}) as bridge, \
                patch.object(batch, 'phone_readiness', return_value=[]):
            return mcp_server.run_suite_by_actor('w', 'P', 'S', 'phone', **options), bridge

    def test_phone_warnings_name_what_would_stop_a_batch(self):
        self.assertEqual(batch.phone_warnings('device', '3', 'Awake', 80, True), [])
        self.assertIn('not ready over USB (unauthorized)', batch.phone_warnings('unauthorized', '', '', None, False)[0])
        warnings = batch.phone_warnings('device', '0', 'Asleep', 12, False)
        self.assertEqual([w.split('.')[0] for w in warnings], ['The phone may lock during the batch', 'The phone screen is off', 'The battery is at 12% and not charging'])
        self.assertEqual(batch.phone_warnings('device', '7', '', None, False), [])  # Unreadable values give no warning.

    def test_dry_run_starts_nothing(self):
        result, bridge = self.call(ticket_limit=2)
        bridge.assert_not_called()
        self.assertEqual([(g['actor'], g['username'], g['case_ids']) for g in result['plan']], [('creator', 'main', ['a', 'c']), ('creator', 'spare', ['b']), ('guest', None, ['d'])])
        self.assertEqual((result['tickets_needed'], [item['case_id'] for item in result['left_out']]), (2, ['e']))
        self.assertEqual([item['case_id'] for item in self.call(ticket_limit=0)[0]['left_out']], ['e', 'c'])
        self.assertEqual((self.call()[0]['ticket_limit'], [item['case_id'] for item in self.call()[0]['left_out']]), (2, ['e']))  # The limit defaults to what the cases need.

    def balanced(self, balances, database=''):
        report, saved = self.report()
        return ({**report, 'ticket_balances': balances, 'database': database}, saved)

    def start(self, balances, database=''):
        with patch_tools('_check_suite', return_value=self.balanced(balances, database)), patch_tools('_library_dashboard', return_value=Mock(url='u')), \
                patch_tools('_bridge_request', return_value={'session_id': 's'}) as bridge, \
                patch.object(batch, 'phone_readiness', return_value=[]):
            return mcp_server.run_suite_by_actor('w', 'P', 'S', 'phone', dry_run=False, conditions_confirmed=True), bridge

    def test_a_batch_the_accounts_can_pay_for_starts_without_asking(self):
        result, bridge = self.start([{'account': 'main', 'tickets': 5, 'needed': 2, 'enough': True}])
        bridge.assert_called_once()
        self.assertEqual((result['top_up'], bridge.call_args.args[1]['ticket_limit']), ([], 2))

    def test_a_short_balance_stops_the_batch_and_says_how_much_to_add(self):
        result, bridge = self.start([{'account': 'main', 'tickets': 1, 'needed': 2, 'enough': False}])
        bridge.assert_not_called()
        self.assertEqual((result['execution_started'], result['stopped_for']), (False, 'tickets'))
        self.assertIn('main has 1 tickets', result['top_up'][0])
        self.assertIn('at least 1 more', result['top_up'][0])

    def test_an_unreadable_balance_also_stops_the_batch(self):
        result, bridge = self.start([{'account': 'main', 'tickets': None, 'needed': 2, 'enough': False}], 'The database is not set.')
        bridge.assert_not_called()
        self.assertIn('Could not read the ticket balance of main', result['top_up'][0])

    def test_start_uses_the_path_old_bridges_refuse(self):
        _, bridge = self.call(dry_run=False, conditions_confirmed=True, ticket_limit=2)
        path, packet = bridge.call_args.args
        self.assertEqual((path, packet['keep_going'], packet['ticket_limit'], packet['left_out'][0]['case_id']), ('/batch-sessions', True, 2, 'e'))
        self.assertEqual([item['id'] for item in packet['cases']], ['a', 'c', 'b', 'd'])
        self.assertEqual(packet['start_mode'], 'relaunch')


class SharedPasswordTest(unittest.TestCase):
    """The salted-MD5 match (md5(password || salt)) that learns an account's password and reads its email."""
    import hashlib as _hashlib

    def stored(self, password, salt):
        return self._hashlib.md5((password + salt).encode()).hexdigest()

    def test_password_for_picks_the_matching_shared_password(self):
        with patch.object(account_switch, 'fixed_uat_passwords', lambda: ['Alpha-1', 'Beta-2']):
            self.assertEqual(account_switch.password_for('a1b2', self.stored('Beta-2', 'a1b2')), 'Beta-2')
            self.assertEqual(account_switch.password_for('a1b2', 'deadbeef' * 4), '')  # no candidate matches

    def test_loginnable_keeps_only_accounts_whose_hash_matches(self):
        rows = {'good': ('ab', self.stored('Beta-2', 'ab')), 'other_pw': ('cd', self.stored('Nope-9', 'cd'))}
        with patch.object(account_switch, 'fixed_uat_passwords', lambda: ['Beta-2']), \
                patch.object(account_switch.uat_accounts, 'logins', lambda names: {n: rows[n] for n in names if n in rows}):
            self.assertEqual(account_switch.loginnable(['good', 'other_pw']), {'good'})
        with patch.object(account_switch, 'fixed_uat_passwords', lambda: []):
            self.assertEqual(account_switch.loginnable(['good']), set())  # no shared password configured

    def test_credentials_returns_db_email_with_the_matched_password(self):
        with patch.object(account_switch, 'fixed_uat_passwords', lambda: ['Alpha-1', 'Beta-2']), \
                patch.object(account_switch.uat_accounts, 'emails', lambda names: {'dog': 'dog@uat.test'}), \
                patch.object(account_switch.uat_accounts, 'logins', lambda names: {'dog': ('ab', self.stored('Beta-2', 'ab'))}):
            self.assertEqual(account_switch.credentials('creator', 'dog'), ('dog@uat.test', 'Beta-2'))

    def test_credentials_falls_back_to_a_per_actor_env_login(self):
        with patch.object(account_switch, 'fixed_uat_passwords', lambda: []), \
                patch.object(account_switch, 'named_account', lambda actor: ('creator@x.test', 'Pw-123')):
            self.assertEqual(account_switch.credentials('creator', 'dog'), ('creator@x.test', 'Pw-123'))


if __name__ == '__main__':
    unittest.main()


class SharedPasswordListTest(unittest.TestCase):
    """Any account may use any of QA's shared passwords; Scout reads them all and keeps their order."""
    def test_any_number_of_numbered_passwords(self):
        from scout_mobile.core import config
        env = {'SCOUT_UAT_TEST_PASSWORD': 'Alpha-1', 'SCOUT_UAT_TEST_PASSWORD_3': 'Gamma-3', 'SCOUT_UAT_TEST_PASSWORD_2': 'Beta-2',
               'SCOUT_UAT_TEST_PASSWORD_10': 'Kappa-10', 'SCOUT_UAT_TEST_PASSWORD_4': 'Alpha-1'}
        with patch.dict(os.environ, env, clear=False):
            for name in [n for n in os.environ if n.startswith(('SCOUT_UAT_TEST_PASSWORD', 'JEV_UAT_TEST_PASSWORD')) and n not in env]:
                os.environ.pop(name)
            self.assertEqual(config.fixed_uat_passwords(), ['Alpha-1', 'Beta-2', 'Gamma-3', 'Kappa-10'])

    def test_third_password_signs_its_account_in(self):
        import hashlib
        stored = hashlib.md5(('Gamma-3' + 'salt').encode()).hexdigest()
        with patch.object(account_switch, 'fixed_uat_passwords', lambda: ['Alpha-1', 'Beta-2', 'Gamma-3']):
            self.assertEqual(account_switch.password_for('salt', stored), 'Gamma-3')
