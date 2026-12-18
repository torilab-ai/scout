"""Synthetic checks for the QC results export. No device, dashboard or Jira is involved."""
import copy
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from scout_mobile.jobs import qc_report as qc

PNG = b'\x89PNG\r\n\x1a\nnot a real picture'
TRACE = [
    {'operation': 'OBSERVE', 'screenshot': '000.png', 'screen': {'text': 'Home'}},
    {'operation': 'TAP', 'label': 'Create', 'screenshot': '001.png', 'screen': {'text': 'Create a show'}},
    {'operation': 'TYPE_TEXT', 'label': 'Name', 'text': 'SECRET-TYPED', 'screenshot': None},
    {'operation': 'TAP', 'label': 'Login', 'screenshot': '003.png', 'screen': {'text': 'Enter your password'}},
]
CASE = {'number': '1', 'section': 'Main', 'title': 'Create <b>show</b>', 'steps': '1. Tap', 'expected': 'Opens', 'preconditions': '',
        'result': 'Pass', 'note': '', 'shots': [{'run': 'run-1', 'steps': '0-3'}], 'no_shots_reason': ''}
DATA = {'ticket': 'CA-1', 'title': 'Feature', 'environment': 'UAT', 'build_tested': 'debug', 'cases': [CASE]}


class QcReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        run = self.base / 'runs' / 'run-1'
        run.mkdir(parents=True)
        (run / 'trace.json').write_text(json.dumps(TRACE))
        (run / 'result.json').write_text(json.dumps({'case_title': 'Session', 'status': 'Inconclusive'}))
        for name in ('000.png', '001.png', '003.png'):
            (run / name).write_bytes(PNG)

    def build(self, **changes):
        data = copy.deepcopy(DATA)
        data['cases'][0].update(changes)
        return qc.build(data, self.base, self.base / 'out', self.base / 'runs')

    def test_zip_holds_the_case_with_its_screenshots_in_order(self):
        result = self.build()
        names = zipfile.ZipFile(result['zip']).namelist()
        self.assertIn('CA-1-test-report/index.html', names)
        page = (Path(result['folder']) / 'index.html').read_text()
        self.assertLess(page.index('1 · Screen at this point'), page.index('2 · Tap “Create”'))
        self.assertNotIn('<b>show</b>', page)

    def test_login_screens_and_typed_text_never_leave_the_machine(self):
        result = self.build()
        self.assertEqual(len(result['left_out']), 2)
        names = ' '.join(zipfile.ZipFile(result['zip']).namelist())
        self.assertNotIn('003', names)
        for path in Path(result['folder']).glob('*.html'):
            self.assertNotIn('SECRET-TYPED', path.read_text())

    def test_unfinished_results_are_refused(self):
        for changes in ({'result': ''}, {'result': 'Blocked'}, {'shots': []}):
            with self.assertRaises(ValueError):
                self.build(**changes)
        self.assertEqual(self.build(shots=[], no_shots_reason='checked in the log')['with_screenshots'], 0)

    def test_a_folder_it_did_not_make_is_not_replaced(self):
        (self.base / 'out' / 'CA-1-test-report').mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.build()

    def test_steps_outside_the_run_are_refused(self):
        with self.assertRaises(ValueError):
            self.build(shots=[{'run': 'run-1', 'steps': '9'}])
        with self.assertRaises(ValueError):
            self.build(shots=[{'run': '../run-1', 'steps': '0'}])

    def test_sheet_with_sections_beside_or_above_cases(self):
        text = 'Module,X\n#,Test case,Pre-condition,Steps,Expected\nLogin,First,,tap,ok\n,Second,,tap,ok\nPROFILE PART,,,,\n,Third,,tap,ok\n'
        self.assertEqual([(case['number'], case['section'], case['title']) for case in qc.read_cases(text)],
                         [('1', 'Login', 'First'), ('2', 'Login', 'Second'), ('3', 'PROFILE PART', 'Third')])

    def test_qc_markdown_table(self):
        text = '| # | Test Case | Pre-condition | Steps | Expected | Test Data | Priority |\n|---|---|---|---|---|---|---|\n| STY-01 | Opens | None | tap | ok | None | High |\n'
        self.assertEqual([(case['number'], case['title']) for case in qc.read_cases(text)], [('STY-01', 'Opens')])

    def start(self, **options):
        text = '#,Test case,Steps,Expected\n1,First,tap,ok\n2,Second,tap,ok\n'
        return qc.start('CA-1', text, {'title': 'Feature', 'environment': 'UAT', 'build_tested': 'debug'}, ['run-1'], reports=self.base, runs=self.base / 'runs', **options)

    def test_named_checks_link_screenshots_to_their_case(self):
        rows = [{'operation': 'OBSERVE'}, {'operation': 'CHECK', 'check_id': 'qc1_a'}, {'operation': 'TAP'}, {'operation': 'CHECK', 'check_id': 'qc1_b'},
                {'operation': 'TAP'}, {'operation': 'CHECK', 'check_id': 'qc2_a'}, {'operation': 'CHECK', 'check_id': 'other'}, {'operation': 'CHECK', 'check_id': 'qc9_a'}]
        (self.base / 'runs' / 'run-1' / 'trace.json').write_text(json.dumps(rows))
        result = self.start()
        self.assertEqual((result['screenshots_linked'], result['checks_for_unknown_cases']), (['1', '2'], ['9']))
        self.assertEqual([case['shots'][0]['steps'] for case in qc.load('CA-1', self.base)['cases']], ['0-3', '4-5'])

    def test_update_is_all_or_nothing_then_exports_with_a_comment(self):
        self.start()
        with self.assertRaises(ValueError):
            self.start()
        def update(cases):
            return qc.update('CA-1', cases, {}, self.base, self.base / 'runs')
        first = {'number': '1', 'result': 'Pass', 'shots': [{'run': 'run-1', 'steps': '1'}]}
        for bad in ({'number': '7', 'result': 'Pass'}, {'number': '2', 'result': 'Passable'}, {'number': '2', 'shots': [{'run': 'run-1', 'steps': '50'}]}, {'number': '2', 'reslt': 'Pass'}):
            with self.assertRaises(ValueError):
                update([first, bad])
        self.assertEqual(qc.load('CA-1', self.base)['cases'][0]['result'], '')
        self.assertEqual(update([first])['left_to_do_count'], 2)
        with self.assertRaises(ValueError):
            qc.export('CA-1', self.base, self.base / 'runs')
        update([{'number': '#2', 'result': 'Fail (app bug)', 'note': 'Crashes | always', 'no_shots_reason': 'crash log only'}])
        result = qc.export('CA-1', self.base, self.base / 'runs')
        self.assertIn('| #2 | Fail (app bug) | Crashes \\| always |', result['ticket_comment'])
        self.assertTrue(Path(result['zip']).is_file())

    def test_steps_hide_login_screens_and_only_pictures_are_accepted(self):
        listed = qc.steps('run-1', runs=self.base / 'runs')['steps']
        self.assertEqual((listed[3]['screen'], 'no_screenshot' in listed[3]), ('', True))
        self.assertNotIn('SECRET-TYPED', json.dumps(listed))
        secret = self.base / 'secret.txt'
        secret.write_text('x')
        with self.assertRaises(ValueError):
            qc.resolve([{'file': str(secret), 'caption': 'x'}], self.base)

    def test_tools_are_registered(self):
        from scout_mobile.mcp_server import mcp
        names = {tool.name for tool in mcp._tool_manager.list_tools()}
        self.assertLessEqual({'start_qc_report', 'list_run_steps', 'update_qc_report', 'preview_qc_report', 'export_qc_report'}, names)


if __name__ == '__main__':
    unittest.main()
