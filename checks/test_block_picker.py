"""Synthetic inputs: Jev's answers are faked here; this checks the code's decisions, not Jev's judgments."""
import unittest
from unittest import mock

from scout_mobile.judge import block_picker
from scout_mobile.judge.model import ModelError


def block(name, after=''):
    return {'name': name, 'after': after, 'starts_from': f'before {name}', 'ends_on': f'{name} screen', 'description': f'Walks to {name}.'}


BLOCKS = [block('create_step1'), block('create_step2', 'create_step1'), block('create_faces', 'create_step2'),
          block('open_inbox'), block('open_chat', 'open_inbox')]
CASE = {'id': 'c1', 'title': 'Undo my edits', 'goal': 'Undo edits on the story', 'preconditions': 'On Tell her more', 'steps': '1. Type', 'expected': 'Restored',
        'execution': {'actions': [{'id': 'go', 'operation': 'USE_BLOCK', 'package': 'com.example', 'block': 'open_inbox'}]}}


def answers(*values):
    return lambda url, key, body: {'answers': {f'needs_{i}': {'type': 'noul', 'noul': v} for i, v in enumerate(values)}}


class PickTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(block_picker, 'getenv', lambda name, default=None: 'key' if name == 'TYPESAFE_API_KEY' else default)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_noul_per_block_in_one_request(self):
        sent = []
        block_picker.pick(CASE, BLOCKS, post=lambda url, key, body: sent.append(body) or answers(*[0.9] * 5)(url, key, body))
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(sent[0]['questions']), 5)
        self.assertEqual({q['type'] for q in sent[0]['questions'].values()}, {'noul'})
        self.assertNotIn('execution', sent[0]['state']['case'])

    def test_keeps_needed_blocks_with_their_chain_and_used_ones(self):
        reply = block_picker.pick(CASE, BLOCKS, post=answers(0.05, 0.1, 0.92, 0.02, 0.01))
        self.assertEqual([b['name'] for b in reply['blocks']], ['create_step1', 'create_step2', 'create_faces', 'open_inbox'])
        self.assertEqual(reply['other_blocks'], [{'name': 'open_chat', 'ends_on': 'open_chat screen'}])
        self.assertEqual(reply['picked']['by'], 'jev')

    def test_unsettled_answer_is_kept(self):
        reply = block_picker.pick({**CASE, 'execution': {}}, BLOCKS, post=answers(0.1, 0.1, 0.1, 0.1, 0.45))
        self.assertEqual([b['name'] for b in reply['blocks']], ['open_inbox', 'open_chat'])

    def test_failed_or_partial_answer_shows_every_block(self):
        def down(url, key, body):raise ModelError('Model connection failed; no action executed: URLError.')
        for post in (down, answers(0.9, 0.1)):
            reply = block_picker.pick(CASE, BLOCKS, post=post)
            self.assertEqual(reply['blocks'], BLOCKS)
            self.assertEqual(reply['picked']['by'], 'none')
            self.assertNotIn('other_blocks', reply)

    def test_missing_key_shows_every_block(self):
        with mock.patch.object(block_picker, 'getenv', lambda name, default=None: default):
            reply = block_picker.pick(CASE, BLOCKS, post=answers(*[0.0] * 5))
        self.assertEqual(reply['blocks'], BLOCKS)
        self.assertIn('TYPESAFE_API_KEY', reply['picked']['note'])


if __name__ == '__main__':
    unittest.main()
