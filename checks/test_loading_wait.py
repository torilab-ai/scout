"""Synthetic unit tests for the loading-screen wait (no device)."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scout_mobile.devices.device import Screen
from scout_mobile.engine.nodes.guards import LoadingWait, LOADING_WAIT_SECONDS, loading

PKG = 'com.example.app'
EMPTY = Screen('<hierarchy/>', [], '', 'empty', 1080, 2340)
LOADED = Screen('<hierarchy/>', [], 'Is this the Mio you imagined? · Anime · Yes, that\'s Mio', 'loaded', 1080, 2340)
CREATING = Screen('<hierarchy/>', [], "Is this the Mio you imagined? · Edit · Creating Mio's face… · Usually a few seconds. · Back", 'creating', 1080, 2340)


def context(screens, foreground=PKG):
    device = SimpleNamespace(observe=lambda: screens.pop(0), foreground=lambda: foreground)
    agent = SimpleNamespace(config=SimpleNamespace(package=PKG), device=device, boundary=None, history=[], elapsed_ms=lambda: 0,
                            public_screen=lambda screen: {'text': screen.text}, screenshot=lambda screen, step: f'{step:03d}.png', assessed=[])
    agent.assess_checkpoints = lambda screen, step: agent.assessed.append((screen, step))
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

    def test_progress_text_waits_until_it_goes(self):
        ctx = context([CREATING, CREATING, LOADED])
        ctx.screen = CREATING
        self.assertIsNone(self.run_node(ctx))
        self.assertIs(ctx.screen, LOADED)
        self.assertEqual(ctx.agent.history[-1]['label'], 'Loading screen')

    def test_settled_screen_is_recorded_and_checked(self):
        # Twomi's face previews appear when "Creating Mio's face…" goes; the next action would replace that screen.
        ctx = context([CREATING, LOADED])
        ctx.screen = CREATING
        self.run_node(ctx)
        entry = ctx.agent.history[-1]
        self.assertEqual(entry['screen'], {'text': LOADED.text})
        self.assertEqual(entry['screenshot'], '007.png')
        self.assertEqual(ctx.agent.assessed, [(LOADED, 7)])

    def test_progress_wording(self):
        def screen(text): return Screen('<hierarchy/>', [], text, 'x', 1080, 2340)
        for text in ['Describe her · Refining… · Surprise me', "Mio's story · Writing Mio's story… · worth the wait", 'Bringing Mio to life · This can take a few minutes', 'Loading...']:
            self.assertTrue(loading(screen(text)), text)
        for text in ['Discard Changes · Are you sure you want to proceed? · Cancel · Confirm', 'Pick a style · Describe her · Refine again · 32 / 300', "Mio is ready · How was your day? · Say hi", 'Settings · Something… else entirely went here and is long enough']:
            self.assertFalse(loading(screen(text)), text)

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
