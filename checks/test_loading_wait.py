"""Synthetic unit tests for the loading-screen wait (no device)."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scout_mobile.device import Screen
from scout_mobile.engine.nodes.guards import LoadingWait, LOADING_WAIT_SECONDS

PKG = 'com.example.app'
EMPTY = Screen('<hierarchy/>', [], '', 'empty', 1080, 2340)
LOADED = Screen('<hierarchy/>', [], 'Creating Mio', 'loaded', 1080, 2340)


def context(screens, foreground=PKG):
    device = SimpleNamespace(observe=lambda: screens.pop(0), foreground=lambda: foreground)
    agent = SimpleNamespace(config=SimpleNamespace(package=PKG), device=device, boundary=None, history=[], elapsed_ms=lambda: 0)
    return SimpleNamespace(agent=agent, config=SimpleNamespace(should_stop=None), screen=EMPTY, foreground=foreground, step=7)


class LoadingWaitTests(unittest.TestCase):
    def run_node(self, ctx):
        clock = iter(range(0, 1000))
        with patch('time.sleep'), patch('time.monotonic', lambda: next(clock)):
            return LoadingWait().run(ctx)

    def test_empty_screen_waits_until_content_appears(self):
        ctx = context([EMPTY, EMPTY, LOADED])
        self.assertIsNone(self.run_node(ctx))
        self.assertIs(ctx.screen, LOADED)
        self.assertEqual(ctx.agent.history[-1]['label'], 'Loading screen')

    def test_screen_that_stays_empty_is_left_to_the_decision_agent(self):
        ctx = context([EMPTY] * (LOADING_WAIT_SECONDS + 5))
        self.assertIsNone(self.run_node(ctx))
        self.assertIs(ctx.screen, EMPTY)
        self.assertEqual(ctx.agent.history, [])

    def test_screen_with_content_is_not_delayed(self):
        ctx = context([])
        ctx.screen = LOADED
        self.assertIsNone(self.run_node(ctx))
        self.assertIs(ctx.screen, LOADED)

    def test_other_app_in_front_is_not_waited_for(self):
        ctx = context([], foreground='com.other')
        self.assertIsNone(self.run_node(ctx))
        self.assertIs(ctx.screen, EMPTY)


if __name__ == '__main__':
    unittest.main()
