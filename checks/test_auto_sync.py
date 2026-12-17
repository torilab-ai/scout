"""Saving ended runs to the dashboard. Synthetic results and a fake dashboard; no device is used."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scout_mobile.jobs import dashboard_client
from scout_mobile import driver, mcp_server
from checks.tool_patch import patch_tools
from scout_mobile.mcp_tools import app as mcp_tools_app

WORKSPACE = '11111111-1111-4111-8111-111111111111'
CASE = '22222222-2222-4222-8222-222222222222'


class FakeDashboard:
    url = 'http://localhost:5173'

    def __init__(self, workspaces=('Example App',)):
        self.workspaces = [{'id': WORKSPACE if i == 0 else f'w{i}', 'name': name} for i, name in enumerate(workspaces)]
        self.cases, self.runs, self.files = [], {}, []

    projects = {}  # workspace id -> project names that have cases there

    def library(self, **params):
        if params.get('action') == 'suites':
            return {'items': [{'project': params['project']}] if params['project'] in self.projects.get(params['workspace'], ()) else []}
        return {'items': self.workspaces}

    def request(self, path, packet=None, *, headers=None, **_):
        if path == '/api/cases' and packet is None:
            return self.cases
        if path == '/api/cases':
            assert headers == {'X-Scout-Contract': '2'}
            # The dashboard fills in defaults the runner leaves out.
            self.cases.append({**packet, 'id': CASE, 'revision': 1, 'comparison_key': '',
                               'starting_conditions': {**packet['starting_conditions'], 'visible_text': [], 'signed_out': False}})
            return self.cases[-1]
        if path == '/api/runs':
            duplicate = packet['externalRunId'] in self.runs
            self.runs.setdefault(packet['externalRunId'], packet)
            return {'id': 'run-' + packet['externalRunId'], 'duplicate': duplicate}
        return [{'name': name} for name in self.files]

    def upload(self, run_id, path):
        self.files.append(path.name)


class SyncLocalRunTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patcher = mock.patch.object(dashboard_client, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, run_id='run1', **changes):
        folder = self.root / 'runner-output' / run_id
        folder.mkdir(parents=True)
        result = {'case_id': 'driver-d1', 'revision': 1, 'project': 'Example App', 'platform': 'Android', 'package': 'com.example', 'status': 'Passed',
                  'case_title': 'Edit caption', 'suite': 'Driver sessions', 'goal': 'Explore', 'starting_conditions': {}, 'checkpoints': [],
                  'notes': 'ok', 'steps': [{'step': 0, 'operation': 'OBSERVE', 'elapsed_ms': 1}], **changes}
        (folder / 'result.json').write_text(json.dumps(result))
        return folder

    def test_driver_session_is_saved_once_with_evidence(self):
        self.write()
        client = FakeDashboard()
        first = dashboard_client.sync_local_run(client, 'run1')
        self.assertEqual(first['dashboard_run_id'], 'run-run1')
        self.assertIn('result.json', first['uploaded_evidence'])
        self.assertEqual(client.runs['run1']['source'], 'Driver session')
        second = dashboard_client.sync_local_run(client, 'run1')
        self.assertEqual(second['uploaded_evidence'], [])
        self.assertEqual((len(client.cases), len(client.runs)), (1, 1))

    def test_a_project_inside_a_workspace_files_the_run_there(self):
        self.write(project='AI Avatar')
        client = FakeDashboard(workspaces=('Twomi UAT', 'Other'))
        client.projects = {WORKSPACE: {'AI Avatar'}}
        dashboard_client.sync_local_run(client, 'run1')
        self.assertEqual(client.cases[0]['workspace_id'], WORKSPACE)
        client.projects = {WORKSPACE: {'AI Avatar'}, 'w1': {'AI Avatar'}}
        self.write('run2', project='AI Avatar')
        with self.assertRaisesRegex(ValueError, 'Choose a workspace'):dashboard_client.sync_local_run(client, 'run2')

    def test_a_long_run_fits_the_dashboard_trace_limit_and_keeps_every_step(self):
        audit = lambda i: {'request': {'model': 'jev', 'questions': {f'q{n}': 'x' * 3000 for n in range(4)}}, 'response': {'q0': 'yes'}, 'latency_ms': i}
        steps = [{'step': i, 'operation': 'TAP', 'label': f'Step {i}', 'elapsed_ms': i, 'jev': audit(i)} for i in range(60)]
        body = dashboard_client._run_body({'steps': steps, 'status': 'Passed'}, 'run1', CASE, 1, 'Scout import')
        self.assertLessEqual(len(json.dumps(body['trace'])), dashboard_client.TRACE_LIMIT)
        self.assertEqual([e['label'] for e in body['trace']], [f'Step {i}' for i in range(60)])
        self.assertEqual(body['trace'][0]['jev']['response'], {'q0': 'yes'})
        self.assertEqual(body['trace'][0]['jev']['request']['questions'], ['q0', 'q1', 'q2', 'q3'])
        short = dashboard_client._run_body({'steps': steps[:2], 'status': 'Passed'}, 'run1', CASE, 1, 'Scout import')
        self.assertEqual(short['trace'][0]['jev']['request']['questions']['q0'], 'x' * 3000)

    def test_exported_case_run_is_saved_too(self):
        self.write(case_id='local-path', suite='CA-1')
        client = FakeDashboard()
        dashboard_client.sync_local_run(client, 'run1')
        self.assertEqual(client.runs['run1']['source'], 'Scout import')

    def test_different_checks_make_a_different_case(self):
        self.write('run1')
        self.write('run2', checkpoints=[{'id': 'a', 'expected': 'Saved', 'method': 'text_present', 'scope': 'during_run', 'required': True}])
        client = FakeDashboard()
        dashboard_client.sync_local_run(client, 'run1')
        dashboard_client.sync_local_run(client, 'run2')
        self.assertEqual(len(client.cases), 2)

    def test_saved_case_must_match_revision(self):
        self.write(case_id=CASE, revision=1)
        client = FakeDashboard()
        client.cases.append({'id': CASE, 'workspace_id': WORKSPACE, 'revision': 2})
        with self.assertRaisesRegex(ValueError, 'revised'):
            dashboard_client.sync_local_run(client, 'run1')
        self.assertEqual(client.runs, {})

    def test_ambiguous_workspace_is_not_guessed(self):
        self.write(project='Other')
        with self.assertRaisesRegex(ValueError, 'Choose a workspace'):
            dashboard_client.sync_local_run(FakeDashboard(('One', 'Two')), 'run1')

    def covered(self, case_id, status='Passed'):
        return {'case_id': case_id, 'workspace_id': WORKSPACE, 'revision': 3, 'title': 'TC06', 'status': status, 'notes': 'n',
                'checkpoint_results': [{'id': 'a', 'verdict': 'satisfied'}]}

    def test_covered_cases_get_their_own_run_instead_of_a_session_case(self):
        other = '33333333-3333-4333-8333-333333333333'
        self.write(covered_cases=[self.covered(CASE), self.covered(other, 'Failed')],
                   steps=[{'step': 0, 'operation': 'CHECK', 'case_id': CASE}, {'step': 1, 'operation': 'CHECK', 'case_id': other}])
        client = FakeDashboard()
        reply = dashboard_client.sync_local_run(client, 'run1')
        self.assertEqual(client.cases, [])
        self.assertEqual([(run['caseId'], run['revision'], run['status']) for run in client.runs.values()], [(CASE, 3, 'Passed'), (other, 3, 'Failed')])
        first = client.runs['run1-' + CASE[:8] + '-v3']
        self.assertEqual([step['operation'] for step in first['trace']], ['CHECK', 'VERIFY_CHECKPOINTS'])
        self.assertEqual(first['trace'][-1]['checkpoint_results'][0]['id'], 'a')
        self.assertEqual(len(reply['covered_cases']), 2)

    def test_an_optional_extra_check_does_not_stop_the_cases_from_filing(self):
        extra = {'id': 'before', 'expected': 'x', 'scope': 'final', 'required': False, 'method': 'text_present'}
        self.write(covered_cases=[self.covered(CASE)], checkpoints=[extra], steps=[{'step': 0, 'operation': 'CHECK', 'case_id': CASE}])
        client = FakeDashboard()
        reply = dashboard_client.sync_local_run(client, 'run1')
        self.assertEqual(client.cases, [])
        self.assertEqual([run['caseId'] for run in client.runs.values()], [CASE])
        self.assertIn('optional checks stay', reply['note'])

    def test_a_case_edited_during_the_session_is_reported_and_others_still_save(self):
        self.write(covered_cases=[self.covered(CASE), self.covered('33333333-3333-4333-8333-333333333333')])
        client = FakeDashboard()
        original = client.request
        def request(path, packet=None, **kwargs):
            if path == '/api/runs' and packet['caseId'] == CASE:raise ValueError('The test changed.')
            return original(path, packet, **kwargs)
        client.request = request
        rows = dashboard_client.sync_local_run(client, 'run1')['covered_cases']
        self.assertIn('The test changed', rows[0]['sync_error'])
        self.assertIn('dashboard_run_id', rows[1])

    def test_cases_a_session_cannot_cover_are_refused(self):
        case = {'id': CASE, 'workspace_id': WORKSPACE, 'revision': 1, 'title': 'TC', 'platform': 'Android', 'app_id': 'com.example',
                'checkpoints': [{'id': 'a', 'expected': 'x', 'scope': 'final', 'required': True, 'method': 'text_present'}],
                'starting_conditions': {'login_state': 'any', 'required_data': []}, 'sandbox': None, 'execution': None}
        for change, message in (({}, ''), ({'platform': 'iOS'}, 'not this session'), ({'checkpoints': []}, 'no checkpoints'), ({'sandbox': {'id': 's'}}, 'fixtures'),
                                ({'execution': {'temporal_assertions': [{}]}}, 'timed')):
            with patch_tools('_library_dashboard', return_value=mock.Mock(request=mock.Mock(return_value=[{**case, **change}]))):
                if message:
                    with self.assertRaisesRegex(ValueError, message):mcp_server._covered_cases([CASE], 'Android', 'com.example')
                else:
                    covers = mcp_server._covered_cases([CASE], 'Android', 'com.example')
                    self.assertEqual((covers[0]['revision'], covers[0]['has_starting_conditions']), (1, False))

    def saved_case(self, *points, **extra):
        return {'id': CASE, 'workspace_id': WORKSPACE, 'revision': 4, 'title': 'TC06', 'platform': 'Android', 'package': 'com.example',
                'checkpoints': [{'scope': 'during_run', 'required': True, **point} for point in points], **extra}

    def session(self, **extra):
        check = lambda identity, expected, method='text_present', verdict='satisfied', **more: {
            'id': identity, 'expected': expected, 'method': method, 'verdict': verdict, 'confidence': 1.0, 'reason': 'r', 'evidence_steps': [1], 'observed': '', **more}
        self.write(checkpoint_results=[check('opens', 'Highlight'), check('bad', 'Live', verdict='violated'), check('gone', 'Old', 'text_absent')], **extra)

    def record(self, case, checks):
        client = FakeDashboard()
        return dashboard_client.record_session_on_case(client, 'run1', case, checks), client

    def test_finished_session_passes_a_case_only_on_matching_checks(self):
        self.session()
        a = {'id': 'a', 'expected': 'Highlight', 'method': 'text_present'}
        reply, client = self.record(self.saved_case(a), {'a': 'opens'})
        self.assertEqual((reply['status'], client.runs['run1-' + CASE[:8] + '-v4']['status']), ('Passed', 'Passed'))
        # A checkpoint added after the session keeps the case from passing on old evidence.
        added = {'id': 'send', 'expected': 'Send', 'method': 'control_state', 'state': 'enabled'}
        self.assertEqual(self.record(self.saved_case(a, added), {'a': 'opens'})[0]['status'], 'Inconclusive')
        # Absence cannot be confirmed afterwards.
        gone = {'id': 'gone', 'expected': 'Old', 'method': 'text_absent'}
        self.assertEqual(self.record(self.saved_case(a, gone), {'a': 'opens', 'gone': 'gone'})[0]['status'], 'Inconclusive')

    def test_finished_session_keeps_a_violation_and_refuses_mismatches(self):
        self.session()
        self.assertEqual(self.record(self.saved_case({'id': 'a', 'expected': 'Live', 'method': 'text_present'}), {'a': 'bad'})[0]['status'], 'Failed')
        for case, checks, message in (
                (self.saved_case({'id': 'a', 'expected': 'Other', 'method': 'text_present'}), {'a': 'opens'}, 'something different'),
                (self.saved_case({'id': 'a', 'expected': 'Highlight', 'method': 'text_present'}), {'a': 'nope'}, 'Unknown'),
                (self.saved_case({'id': 'a', 'expected': 'Highlight', 'method': 'text_present'}, package='com.other'), {'a': 'opens'}, 'different platform')):
            with self.assertRaisesRegex(ValueError, message):self.record(case, checks)

    def test_only_driver_sessions_can_be_recorded(self):
        self.session(case_id='prompt-1')
        with self.assertRaisesRegex(ValueError, 'driver session'):
            self.record(self.saved_case({'id': 'a', 'expected': 'Highlight', 'method': 'text_present'}), {'a': 'opens'})

    def test_not_run_reason_is_a_labeled_note(self):
        client = mock.Mock()
        with patch_tools('_library_dashboard', return_value=client):
            mcp_server.record_not_run_reason(WORKSPACE, CASE, 'needs_live_event', 'Nobody was on air.')
            with self.assertRaises(ValueError):mcp_server.record_not_run_reason(WORKSPACE, CASE, 'other', '  ')
        self.assertEqual(client.request.call_args.args[1]['body'], '[Assistant analysis]\nNot run: needs a live event. Nobody was on air.')

    def test_suite_explains_skipped_cases_that_never_ran(self):
        from scout_mobile.jobs.library_sessions import SESSIONS
        client = mock.Mock()
        client.library.side_effect = [{'items': []}, {'items': [{'id': 'r'}]}]
        session = {'kind': 'regression', 'status': 'completed', 'stop_reason': 'starting_conditions_blocked', 'workspace_id': WORKSPACE,
                   'skipped_case_ids': ['b', 'c'], 'outcomes': [{'case_id': 'a'}]}
        SESSIONS.explain_skipped(session, [{'id': 'a', 'title': 'TC01'}, {'id': 'b', 'title': 'TC02'}, {'id': 'c', 'title': 'TC03'}], client)
        self.assertEqual(client.request.call_count, 1)
        self.assertEqual(client.request.call_args.args[1]['body'], '[Scout]\nNot run: the suite stopped because "TC01" was blocked before reaching this case.')

    def test_failure_is_reported_not_raised(self):
        with patch_tools('_library_dashboard', side_effect=ValueError('Local dashboard unavailable.')):
            self.assertIn('Local dashboard unavailable', mcp_server._sync_finished('run1')['sync_error'])

    def test_imports_never_write_to_the_dashboard(self):
        self.assertFalse(mcp_tools_app.AUTO_SYNC)
        self.assertIsNone(driver.on_session_end)


class SessionEndTest(unittest.TestCase):
    def test_ending_a_session_reports_where_it_was_saved(self):
        session = mock.MagicMock(run_id='run1')
        session.close.return_value = {'run_id': 'run1', 'status': 'Passed'}
        with mock.patch.dict(driver._SESSIONS, {'s': session}), mock.patch.object(driver, 'on_session_end', return_value={'dashboard_run_id': 'x'}) as hook:
            reply = driver.end('s')
        hook.assert_called_once_with('run1')
        self.assertEqual(reply['data']['dashboard'], {'dashboard_run_id': 'x'})
        self.assertEqual(reply['data']['status'], 'Passed')


if __name__ == '__main__':
    unittest.main()
