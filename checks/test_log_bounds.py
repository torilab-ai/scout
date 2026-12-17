"""App log bounding against the dashboard's UTF-16 length limits. Synthetic inputs only; no device or dashboard."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scout_mobile.contracts.log_bounds import INVESTIGATION_APP_LOGS_LIMIT, RUN_APP_LOGS_LIMIT, bound_investigation_logs, bound_log_tail, utf16_length


class LogBoundsTest(unittest.TestCase):
    def test_short_logs_are_unchanged(self):
        self.assertEqual(bound_log_tail('line 1\nline 2'), 'line 1\nline 2')
        self.assertEqual(bound_log_tail(None), '')
        self.assertEqual(bound_log_tail('x' * RUN_APP_LOGS_LIMIT), 'x' * RUN_APP_LOGS_LIMIT)

    def test_emoji_log_cut_by_code_points_still_fits_in_utf16_units(self):
        # The failing shape: 20000 code points, ten of them emoji, so 20010 UTF-16 units.
        log = 'HEAD ' + 'a' * 19985 + '😂' * 10
        self.assertEqual(len(log), 20000)
        self.assertEqual(utf16_length(log), 20010)
        bounded = bound_log_tail(log)
        self.assertLessEqual(utf16_length(bounded), RUN_APP_LOGS_LIMIT)
        self.assertTrue(bounded.endswith('😂' * 10), 'the tail is kept')
        self.assertNotIn('HEAD', bounded)
        first, rest = bounded.split('\n', 1)
        self.assertRegex(first, r'^\[truncated \d+ chars\]$')
        self.assertEqual(int(first.split()[1]), len(log) - len(rest), 'the marker counts dropped characters')

    def test_cut_never_splits_a_surrogate_pair(self):
        for limit in (50, 51, 52, 53):
            bounded = bound_log_tail('😄' * 100, limit)
            self.assertLessEqual(utf16_length(bounded), limit)
            self.assertTrue(bounded.split('\n', 1)[1].strip('😄') == '')

    def test_investigation_logs_are_bounded_and_other_fields_kept(self):
        results = [{'id': 'a', 'investigation': {'foreground': 'app', 'app_logs': '😁' * 6000}}, {'id': 'b'}, 'junk']
        bounded = bound_investigation_logs(results)
        self.assertLessEqual(utf16_length(bounded[0]['investigation']['app_logs']), INVESTIGATION_APP_LOGS_LIMIT)
        self.assertEqual(bounded[0]['investigation']['foreground'], 'app')
        self.assertEqual(bounded[1:], [{'id': 'b'}, 'junk'])
        self.assertEqual(utf16_length(results[0]['investigation']['app_logs']), 12000, 'the input is not mutated')

    def test_sync_run_sends_bounded_logs(self):
        from scout_mobile.jobs import dashboard_client
        sent = {}

        class Client:
            url = 'http://dashboard.test'

            def request(self, path, body=None, **_):
                if path == '/api/library':
                    sent.update(body['run'])
                    return {'id': 'saved'}
                return []

            def upload(self, *_):
                return None

        with tempfile.TemporaryDirectory() as tmp, patch.object(dashboard_client, 'ROOT', Path(tmp)):
            folder = Path(tmp) / 'runner-output' / 'run1'
            folder.mkdir(parents=True)
            (folder / '.saved-case.json').write_text(json.dumps({'workspace_id': 'w', 'id': 'c', 'revision': 1}))
            steps = [{'step': 0, 'operation': 'TAP', 'checkpoint_results': [{'id': 'x', 'investigation': {'app_logs': '😂' * 4000}}]}]
            (folder / 'result.json').write_text(json.dumps({'case_id': 'c', 'revision': 1, 'status': 'Passed', 'steps': steps,
                                                             'app_logs': 'a' * 19990 + '😂' * 10}))
            dashboard_client.sync_run(Client(), 'run1', 'w')
        self.assertLessEqual(utf16_length(sent['app_logs']), RUN_APP_LOGS_LIMIT)
        self.assertTrue(sent['app_logs'].startswith('[truncated '))
        self.assertLessEqual(utf16_length(sent['trace'][0]['checkpoint_results'][0]['investigation']['app_logs']), INVESTIGATION_APP_LOGS_LIMIT)


if __name__ == '__main__':
    unittest.main()
