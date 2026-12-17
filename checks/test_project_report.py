"""Synthetic checks for the HTML project summary. No device or dashboard is involved."""
import json
import tempfile
import unittest
from pathlib import Path

from scout_mobile.jobs.project_report import design_outcome, evidence, reason_of, render, summary


def entry(status='Passed', title='TC-1 Case', **run):
    return {'item': {'title': title, 'suite': 'CA-1 LIVE', 'latest_run_status': status}, 'case': {'expected': 'It works', 'steps': 'Tap', 'checkpoints': [{'id': 'a', 'expected': 'Save', 'scope': 'final', 'required': True}]}, 'run': {'run': run, 'notes': run.pop('review_notes', [])} if run or status != 'Not run' else None}


class ReportTests(unittest.TestCase):
    def test_counts_and_attention_list_are_ordered_by_what_to_read_first(self):
        result = summary([entry('Passed'), entry('Inconclusive', 'B'), entry('Failed', 'C'), entry('Blocked', 'A', notes='x Reason code: prerequisite_missing.'), entry('Not run', 'D')])
        self.assertEqual(result['counts'], {'Failed': 1, 'Blocked': 1, 'Inconclusive': 1, 'Not run': 1, 'Passed': 1})
        self.assertEqual([row['status'] for row in result['needs_attention']], ['Failed', 'Blocked', 'Inconclusive'])
        self.assertEqual(result['needs_attention'][1]['reason'], 'test data missing')

    def test_unknown_reason_codes_are_shown_as_they_are(self):
        self.assertEqual(reason_of('Reason code: new_code.'), 'new_code')
        self.assertEqual(reason_of('nothing'), '')

    def test_page_shows_status_reason_and_cases_without_a_run(self):
        page = render('Project report', [entry('Blocked', 'A', notes='Reason code: account_mismatch.'), entry('Not run', 'B')])
        self.assertIn('Blocked · wrong account signed in', page)
        self.assertIn('not run', page)
        self.assertIn('Project report', page)

    def test_app_text_is_escaped(self):
        page = render('Report', [entry('Failed', '<script>alert(1)</script>', notes='<img src=x onerror=alert(1)>')])
        self.assertNotIn('<script>alert(1)', page)
        self.assertNotIn('<img src=x', page)

    def test_credentials_and_tokens_are_removed(self):
        token = 'eyJabcdefghijkl.mnopqrstuvwx.yz123'
        page = render('Report', [entry('Failed', 'Case', notes=f'password=hunter2 {token} tester@example.com')], ['tester@example.com'])
        for secret in ('hunter2', token, 'tester@example.com'):
            self.assertNotIn(secret, page)

    def test_review_notes_are_labelled_and_verdicts_stay(self):
        page = render('Report', [entry('Failed', 'Case', review_notes=[{'body': 'Expected on this account.'}])])
        self.assertIn('Review note, not a Scout verdict.', page)
        self.assertIn('data-status="Failed"', page)

    def test_app_logs_are_never_included(self):
        self.assertNotIn('SECRET-LOG', render('Report', [entry('Passed', 'Case', app_logs='SECRET-LOG')]))


TRACE = [
    {'step': 0, 'operation': 'OBSERVE', 'screenshot': '000.png'},
    {'step': 1, 'operation': 'TAP', 'label': 'Account', 'screenshot': '001.png'},
    {'step': 2, 'operation': 'REQUIRE', 'label': 'the owner account must be signed in', 'met': True, 'screenshot': '002.png'},
    {'step': 3, 'operation': 'TAP', 'action_id': 'got_it', 'skipped': True},
    {'step': 4, 'operation': 'TYPE_TEXT', 'label': '<editable field>', 'text': 'SECRET-TYPED-TEXT', 'screenshot': '004.png'},
    {'step': 5, 'operation': 'TAP', 'label': 'Evil', 'screenshot': '../../outside.png'},
    {'step': 6, 'operation': 'VERIFY_CHECKPOINTS', 'screenshot': None},
]


def run_dir(root, trace=TRACE, shots=('000', '001', '002', '004')):
    d = Path(root) / 'run'
    d.mkdir()
    (d / 'trace.json').write_text(json.dumps(trace))
    for name in shots:
        (d / f'{name}.png').write_bytes(b'\x89PNG fake')
    (Path(root) / 'outside.png').write_bytes(b'\x89PNG outside')
    return d


class EvidenceTests(unittest.TestCase):
    def test_steps_with_screenshots_are_copied_in_order(self):
        with tempfile.TemporaryDirectory() as root:
            out = Path(root) / 'reports' / 'p-evidence'
            steps = evidence(run_dir(root), out, 'run-1')
            self.assertEqual([s['step'] for s in steps], [0, 1, 2, 4])
            self.assertEqual(steps[1]['operation'], 'TAP')
            self.assertEqual(steps[1]['label'], 'Account')
            for s in steps:
                self.assertTrue(s['image'].startswith('p-evidence/run-1/'))
                self.assertTrue((out.parent / s['image']).is_file())

    def test_traversal_screenshots_and_typed_text_are_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            steps = evidence(run_dir(root), Path(root) / 'reports' / 'p-evidence', 'run-1')
            self.assertNotIn(5, [s['step'] for s in steps])
            self.assertNotIn('SECRET-TYPED-TEXT', json.dumps(steps))

    def test_missing_or_broken_trace_gives_no_steps(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root) / 'run'
            d.mkdir()
            self.assertEqual(evidence(d, Path(root) / 'e', 'r'), [])
            (d / 'trace.json').write_text('not json')
            self.assertEqual(evidence(d, Path(root) / 'e', 'r'), [])
            self.assertEqual(evidence(None, Path(root) / 'e', 'r'), [])

    def test_long_runs_are_capped(self):
        with tempfile.TemporaryDirectory() as root:
            trace = [{'step': i, 'operation': 'TAP', 'label': f'S{i}', 'screenshot': f'{i:03d}.png'} for i in range(60)]
            steps = evidence(run_dir(root, trace, [f'{i:03d}' for i in range(60)]), Path(root) / 'e', 'r', limit=40)
            self.assertEqual(len(steps), 40)
            self.assertEqual(steps[-1]['step'], 59)   # keeps the first and the last steps

    def test_page_shows_each_step_with_its_screenshot(self):
        steps = [{'step': 1, 'operation': 'TAP', 'label': 'Account', 'image': 'p-evidence/run-1/001.png'},
                 {'step': 2, 'operation': 'TAP', 'label': '<b>x</b> tester@example.com', 'image': 'p-evidence/run-1/002.png'}]
        page = render('Report', [{**entry('Passed', 'Case'), 'steps': steps}], ['tester@example.com'])
        self.assertIn('Evidence · 2 steps', page)
        self.assertIn('src="p-evidence/run-1/001.png"', page)
        self.assertIn('1 · TAP · Account', page)
        self.assertNotIn('<b>x</b>', page)
        self.assertNotIn('tester@example.com', page)

    def test_cases_without_evidence_have_no_evidence_section(self):
        self.assertNotIn('Evidence ·', render('Report', [entry('Passed', 'Case')]))


if __name__ == '__main__':
    unittest.main()


def comparison(cid, overall, at, screen='Promo card', status='recorded', summary_text='', screenshot='014.png'):
    return {'comparison_id': cid, 'status': status, 'screenshot': screenshot, 'recorded_at': at, 'overall': overall,
            'summary': summary_text, 'design': {'design': 'Exclusive.dc.html', 'image': 'design-01.png', 'screen': screen, 'clicks': []}}


class DesignBadgeTests(unittest.TestCase):
    """Synthetic design-comparison.json files shaped like record_design_comparison output."""

    def outcome(self, comparisons, version=1):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'design-comparison.json').write_text(json.dumps({'schema_version': version, 'comparisons': comparisons}))
            return design_outcome(Path(folder))

    def test_no_file_or_nothing_recorded_gives_no_badge(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(design_outcome(Path(folder)))
        self.assertIsNone(design_outcome(None))
        self.assertIsNone(self.outcome([comparison('p', None, '', status='prepared')]))
        self.assertIsNone(self.outcome([comparison('a', 'match', 't')], version=2))

    def test_any_deviating_screen_makes_the_run_deviate_and_the_latest_verdict_per_screen_wins(self):
        result = self.outcome([comparison('a', 'inconclusive', '2026-12-01T09:00'), comparison('b', 'deviation', '2026-12-01T09:05'),
                               comparison('c', 'match', '2026-12-01T09:06', screen='Detail')])
        self.assertEqual((result['overall'], result['deviations'], len(result['screens'])), ('deviation', 1, 2))
        self.assertEqual(self.outcome([comparison('a', 'match', 't1'), comparison('b', 'match', 't2', screen='Detail')])['overall'], 'match')
        self.assertEqual(self.outcome([comparison('a', 'match', 't1'), comparison('b', 'inconclusive', 't2', screen='Detail')])['overall'], 'inconclusive')
        self.assertEqual(self.outcome([comparison('a', 'deviation', 't1'), comparison('b', 'inconclusive', 't2')])['overall'], 'deviation',
                         'a later inconclusive on the same screen does not hide a definite verdict')
        self.assertEqual(self.outcome([comparison('a', 'deviation', 't1'), comparison('b', 'match', 't2')])['overall'], 'match')

    def test_badge_sits_beside_the_status_without_changing_it(self):
        row = entry('Passed', 'Promo card')
        row['design'] = {'overall': 'deviation', 'deviations': 1, 'screens': [{'screen': 'Promo card', 'overall': 'deviation', 'summary': 'Badge <b>missing</b>'}]}
        page = render('Report', [row, entry('Failed', 'Other')])
        self.assertIn('<span class="s s-passed">Passed</span><span class="d d-deviation">Design: deviation</span>', page)
        self.assertIn('Badge &lt;b&gt;missing&lt;/b&gt;', page)
        result = summary([row, entry('Failed', 'Other')])
        self.assertEqual(result['counts'], {'Failed': 1, 'Passed': 1})
        self.assertEqual(result['design_counts'], {'deviation': 1})
        self.assertEqual([r['title'] for r in result['design_deviations']], ['Promo card'])
        self.assertEqual([r['title'] for r in result['needs_attention']], ['Other'])
        self.assertNotIn('design_counts', summary([entry('Passed')]))
