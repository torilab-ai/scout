"""Synthetic unit tests for refusing a weak DONE while required checkpoints are unseen (no device)."""
import unittest
from types import SimpleNamespace

from scout_mobile.engine.nodes.decide import refuse_done, DONE_REFUSALS


def agent(verdicts, history=(), max_steps=40):
    checkpoints = [{'id': key, 'expected': f'{key} shows', 'required': required, 'scope': 'during_run'} for key, (_, required) in verdicts.items()]
    return SimpleNamespace(checkpoints=checkpoints, checkpoint_verdicts={key: {'verdict': verdict, 'required': required} for key, (verdict, required) in verdicts.items()},
                           history=list(history), config=SimpleNamespace(max_steps=max_steps))


class RefuseDoneTests(unittest.TestCase):
    def test_weak_done_with_unseen_required_checks_is_refused(self):
        found = refuse_done(agent({'a': ('satisfied', True), 'b': ('not_reached', True), 'c': ('not_reached', False)}), {'confidence': 0.09}, 5)
        self.assertEqual(found, ['b shows'])

    def test_confident_done_is_accepted(self):
        self.assertEqual(refuse_done(agent({'b': ('not_reached', True)}), {'confidence': 0.8}, 5), [])

    def test_done_with_every_required_check_seen_is_accepted(self):
        self.assertEqual(refuse_done(agent({'a': ('satisfied', True), 'b': ('violated', True)}), {'confidence': 0.1}, 5), [])

    def test_done_on_the_last_step_is_accepted(self):
        self.assertEqual(refuse_done(agent({'b': ('not_reached', True)}, max_steps=10), {'confidence': 0.1}, 9), [])

    def test_refusals_are_limited(self):
        history = [{'operation': 'DONE_REFUSED'}] * DONE_REFUSALS
        self.assertEqual(refuse_done(agent({'b': ('not_reached', True)}, history), {'confidence': 0.1}, 5), [])

    def test_case_without_checkpoints_is_untouched(self):
        self.assertEqual(refuse_done(SimpleNamespace(checkpoints=[]), {'confidence': 0.0}, 1), [])


if __name__ == '__main__':
    unittest.main()
