"""Unattended batch decisions: ticket limit, saving a path, and unstated accounts. Synthetic data; no device is used."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scout_mobile.contracts import actors, skill_import
from scout_mobile.jobs import batch
from scout_mobile.contracts.safety import spend_refusal, ticket_price

PACKAGE = 'com.torilab.twomi.uat'
LABELS = tuple(actors.spend_labels(PACKAGE))


def tap(label, **extra):
    return {'operation': 'TAP', 'label': label, **extra}


class TicketLimitTest(unittest.TestCase):
    def test_prices(self):
        for label, price in (('Bring Mio to life · 1', 1), ('Unlock emotions · 2', 2), ('Unlock', None), ('Continue for 3 tickets', 3), ('Create avatar', 0), ('Season 2', 0)):
            self.assertEqual(ticket_price(label, LABELS), price, label)

    def test_limit_counts_tickets_not_taps(self):
        refuse = lambda label, history, limit: bool(spend_refusal(label, history, LABELS, limit))
        self.assertFalse(refuse('Unlock emotions · 2', [], None))
        self.assertFalse(refuse('Next', [], 0))
        self.assertTrue(refuse('Unlock emotions · 2', [], 0))
        self.assertTrue(refuse('Unlock emotions · 2', [], 1))
        self.assertFalse(refuse('Unlock emotions · 2', [], 2))
        self.assertTrue(refuse('Unlock emotions · 2', [tap('Bring Mio to life · 1')], 2))
        self.assertFalse(refuse('Unlock emotions · 2', [tap('Unlock emotions · 2', error='not sent')], 2))
        self.assertFalse(refuse('Unlock', [], 2))
        self.assertTrue(refuse('Unlock', [tap('Unlock')], 2))

    def test_other_apps_have_no_rules_of_their_own(self):
        self.assertEqual(actors.spend_labels('com.example.other'), [])


class DefaultActorTest(unittest.TestCase):
    def test_only_fills_in_what_a_case_does_not_say(self):
        known = actors.load()
        rows = actors.check_cases([{'id': 'a', 'title': 'a', 'preconditions': ''}], known, {'creator': ['qa_dog']}, None, [], 'creator')['cases']
        self.assertEqual(rows[0]['actor'], 'creator')
        rows = actors.check_cases([{'id': 'a', 'title': 'a', 'preconditions': ''}], known, {'creator': ['qa_dog']}, None, [])['cases']
        self.assertEqual((rows[0]['actor'], rows[0]['status']), (None, 'needs_fix'))


class SavePathTest(unittest.TestCase):
    def setUp(self):
        self.case = {'id': 'c', 'workspace_id': 'w', 'revision': 1, 'platform': 'Android', 'app_id': PACKAGE, 'title': 'TC-1-01 x', 'starting_conditions': {},
                     'preconditions': f'Signed in with an avatar.\n\n{skill_import.SOURCE_LABEL} ID: TC-1-01; Source: 0123456789abcdef; {skill_import.SPEC_STEPS}'}

    def save(self, trace, **changes):
        saved = {**self.case, **changes}
        client = Mock();client.library.return_value = {'case': saved}
        with tempfile.TemporaryDirectory() as folder, patch.object(batch, 'ROOT', Path(folder)), patch.object(skill_import, 'saved_source', return_value='x'):
            run = Path(folder) / 'runner-output' / 'r1';run.mkdir(parents=True);(run / 'trace.json').write_text(json.dumps(trace))
            return batch.save_path(client, self.case, 'r1', 'creator'), client

    def test_passing_run_becomes_the_saved_path(self):
        trace = [{'step': 0, 'operation': 'OBSERVE', 'screen': {'text': 'Home'}}, {'step': 1, 'operation': 'TAP', 'label': 'Buddies', 'page_changed': True, 'screen': {'text': 'Home · My avatars'}}]
        with patch.object(skill_import, '_STEPS_NOTE', skill_import.re.compile(skill_import.re.escape(skill_import.SPEC_STEPS))):
            why, client = self.save(trace)
        self.assertEqual(why, '')
        item = client.request.call_args.args[1]['items'][0]
        self.assertEqual(item['case']['execution']['actions'][0]['selector']['text'], 'Buddies')
        self.assertEqual(item['expected_revision'], 1)

    def test_nothing_is_saved_from_steps_it_cannot_repeat_or_an_edited_case(self):
        why, client = self.save([{'step': 1, 'operation': 'DRAG', 'screen': {'text': 'x'}}])
        self.assertIn('DRAG', why);client.request.assert_not_called()
        why, client = self.save([{'step': 1, 'operation': 'TAP', 'label': 'Buddies', 'page_changed': True, 'screen': {'text': 'x'}}], revision=2)
        self.assertIn('edited', why);client.request.assert_not_called()


if __name__ == '__main__':
    unittest.main()


class LargeBatchFreezeTest(unittest.TestCase):
    """A batch larger than the dashboard's 100-case freeze limit is frozen in parts, in order (synthetic client)."""

    def test_freeze_in_parts(self):
        from scout_mobile.jobs import library_sessions
        calls = []

        class Client:
            def request(self, path, body=None):
                calls.append(len(body['cases']))
                return {'cases': [{'id': item['id']} for item in body['cases']]}

        selected = [{'id': f'c{index}', 'revision': 1} for index in range(230)]
        frozen = library_sessions.freeze_cases(Client(), 'ws', selected)
        self.assertEqual(calls, [100, 100, 30])
        self.assertEqual([case['id'] for case in frozen], [item['id'] for item in selected])
        self.assertGreaterEqual(library_sessions.MAX_BATCH_CASES, 230)
