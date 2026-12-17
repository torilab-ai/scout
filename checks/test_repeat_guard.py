"""RepeatGuard stops a run whose action leaves the screen unchanged. Synthetic history, no device.

Seen in CA-5567 TC-5567-FLW-03: after the saved path broke, the decision model pressed Back 20+ times on the
"Mio is ready" screen, which ignores Back, until the step limit ended the run."""
import unittest
from types import SimpleNamespace

from scout_mobile.runner.agent import Agent
from scout_mobile.engine.nodes.guards import RepeatGuard

READY = SimpleNamespace(fingerprint='ready')


def back(before='ready', after='ready'):
    return {'operation': 'BACK', 'before_fingerprint': before, 'after_fingerprint': after}


class Ctx:
    def __init__(self, history, op):
        self.agent = SimpleNamespace(history=list(history), repeated_without_progress=lambda *a: False)
        self.agent.no_effect_count = lambda operation, screen: Agent.no_effect_count(self.agent, operation, screen)
        self.op, self.selected, self.screen, self.entry, self.finished = op, None, READY, {'operation': op}, None

    def finish(self, status, reason, screen=None):
        self.finished = (status, reason)
        return self.finished


class RepeatGuardTest(unittest.TestCase):
    def test_back_the_screen_ignores_stops_after_two(self):
        ctx = Ctx([back(), back()], 'BACK')
        RepeatGuard().run(ctx)
        self.assertEqual(ctx.finished[0], 'Inconclusive')
        self.assertIn('unchanged 2 times', ctx.finished[1])

    def test_one_ignored_back_may_be_retried(self):
        ctx = Ctx([back()], 'BACK')
        self.assertIsNone(RepeatGuard().run(ctx))

    def test_back_that_navigates_is_never_stopped(self):
        ctx = Ctx([back('a', 'ready'), back('b', 'ready')], 'BACK')
        self.assertIsNone(RepeatGuard().run(ctx))

    def test_another_step_in_between_resets_the_count(self):
        ctx = Ctx([back(), {'operation': 'TAP', 'before_fingerprint': 'ready', 'after_fingerprint': 'ready'}, back()], 'BACK')
        self.assertIsNone(RepeatGuard().run(ctx))

    def test_swipe_at_the_end_of_a_list(self):
        swipe = {'operation': 'SWIPE_UP', 'before_fingerprint': 'ready', 'after_fingerprint': 'ready'}
        ctx = Ctx([swipe, swipe], 'SWIPE_UP')
        RepeatGuard().run(ctx)
        self.assertEqual(ctx.finished[0], 'Inconclusive')


if __name__ == '__main__':
    unittest.main()
