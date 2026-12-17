"""Look around before acting on a guess or giving up. Synthetic screens modelled on Twomi's face screen; no device."""
import unittest
from types import SimpleNamespace

from scout_mobile.devices.device import Element, Screen
from scout_mobile.engine import look_around as la
from scout_mobile.engine.nodes.guards import RevealNamedControl

STEPS = ("Setup (done by the saved path before these steps; do not repeat it): The 4 face previews.\n\n"
         "Then run the case:\n1. Tap a small preview.\n2. Tap Show me 4 more.\n"
         "3. While it loads, try to tap Show me 4 more, Edit and the main button.\n4. When it ends, tap a small preview.")
# The thumbnail column scrolls inside the screen; "Show me 4 more" sits below its 4th face.
XML = ('<hierarchy><node scrollable="false" bounds="[0,0][1080,2340]">'
       '<node scrollable="true" bounds="[780,880][1010,1970]"/></node></hierarchy>')


def element(label):
    return Element(label, 'control', label, '', 'View', '', (0, 0, 10, 10), ('TAP',), False)


FACES = [element(f'Face {n} of 4') for n in range(1, 5)]
TOP = Screen(XML, FACES + [element("Yes, that's Mio")], "Is this the Mio you imagined? · Edit · Yes, that's Mio", 'top', 1080, 2340)
BOTTOM = Screen(XML, FACES + [element('Show me 4 more'), element("Yes, that's Mio")],
                "Is this the Mio you imagined? · Edit · Show me 4 more · Yes, that's Mio", 'bottom', 1080, 2340)


def agent(screens, steps=STEPS, replay_mode='replayed'):
    swipes = []
    device = SimpleNamespace(observe=lambda: screens.pop(0) if len(screens) > 1 else screens[0],
                             swipe_coordinates=lambda *args: swipes.append(args))
    fake = SimpleNamespace(device=device, history=[], swipes=swipes, assessed=[],
                           config=SimpleNamespace(test_case={'steps': steps}, package='app'),
                           protocol=SimpleNamespace(replay={'mode': replay_mode}),
                           elapsed_ms=lambda: 0, public_screen=lambda s: {'text': s.text, 'elements': [{'label': e.label} for e in s.elements]},
                           screenshot=lambda s, step: f'{step:03d}.png')
    fake.assess_checkpoints = lambda screen, step: fake.assessed.append(screen.fingerprint)
    return fake


class NamedControlsTest(unittest.TestCase):
    def test_labels_come_from_the_cases_own_steps(self):
        self.assertEqual(la.named_controls({'steps': STEPS}), ['Show me 4 more', 'Edit'])

    def test_quoted_and_button_suffixed_labels(self):
        steps = 'Then run the case:\n1. Press "Yes, that\'s Mio".\n2. Tap the Next button.\n3. Tap Each style.'
        self.assertEqual(la.named_controls({'steps': steps}), ["Yes, that's Mio", 'Next'])

    def test_setup_text_is_not_the_cases_steps(self):
        self.assertEqual(la.named_controls({'steps': 'Tap Account then Switch.\n\nThen run the case:\n1. Look at it.'}), [])


class MatchingTest(unittest.TestCase):
    def test_label_split_across_title_and_tab(self):
        # TC-5567-INF-06: the Customize screen shows its title and the INFO tab as separate items.
        text = 'Customize · 108 · INFO · OUTFIT · VOICE · Hilarious Dog · Name'
        self.assertTrue(la.shows(text, [], 'Customize Info'))
        self.assertFalse(la.shows('Customize · 1 · 2 · 3 · 4 · INFO', [], 'Customize Info'))
        self.assertFalse(la.shows('Info · Customize', [], 'Customize Info'))

    def test_step_wording_matches_the_apps_label(self):
        for wanted, label in [('Bring to life', 'Bring Mio to life · 1 ticket'), ('Next twice to return to Relationship', 'Next'),
                              ('Customize Info of the new avatar', 'Customize Info'), ('Upload photo', 'Upload a photo'),
                              ('Back to Look', 'Back')]:
            self.assertTrue(la.shows('', [label], wanted), wanted)

    def test_a_different_control_does_not_match(self):
        for wanted, label in [('Show me 4 more', 'Show me'), ('Save', 'Saved stories'), ('Edit', 'Credit')]:
            self.assertFalse(la.shows('', [label], wanted), wanted)


class LookTest(unittest.TestCase):
    def test_scrollable_areas_are_found(self):
        self.assertEqual(la.scroll_areas(TOP), [(780, 880, 1010, 1970)])

    def test_reveal_scrolls_the_inner_list_and_stops_on_the_control(self):
        fake = agent([BOTTOM])
        ctx = SimpleNamespace(agent=fake, screen=TOP, foreground='app', step=5)
        RevealNamedControl().run(ctx)
        self.assertIs(ctx.screen, BOTTOM)
        self.assertEqual(len(fake.swipes), 1)
        self.assertTrue(895 <= fake.swipes[0][0] <= 896)  # inside the thumbnail column, not across the screen
        self.assertEqual(fake.history[-1]['operation'], 'SWIPE')
        self.assertEqual(fake.assessed, ['bottom'])

    def test_reveal_looks_once_per_screen(self):
        fake = agent([TOP])
        ctx = SimpleNamespace(agent=fake, screen=TOP, foreground='app', step=5)
        RevealNamedControl().run(ctx);RevealNamedControl().run(ctx)
        self.assertEqual(len(fake.swipes), 1)  # the list did not move, so nothing to scroll back


class GivingUpTest(unittest.TestCase):
    def test_a_named_control_no_screen_showed_is_missing(self):
        fake = agent([TOP])
        fake.checkpoint_verdicts = {'expected_1': {'verdict': 'satisfied', 'required': True, 'scope': 'during_run'},
                                    'expected_2': {'verdict': 'not_reached', 'required': True, 'scope': 'during_run'}}
        fake.history.append({'screen': {'text': TOP.text, 'elements': [{'label': e.label} for e in TOP.elements]}})
        self.assertEqual(la.missing_controls(fake), ['Show me 4 more'])

    def test_found_by_the_final_look_is_not_missing(self):
        fake = agent([BOTTOM])
        self.assertIs(la.final_look(fake, TOP), BOTTOM)
        self.assertEqual(la.missing_controls(fake), [])

    def test_run_that_went_another_way_misses_nothing(self):
        # TC-5567-ENT-02: the run opened Manage accounts instead of Create avatar and looped, so step 5's
        # "Bring to life" was never due; only step 1's check had passed.
        steps = ('Then run the case:\n1. Tap the switch button on Profile.\n2. Tap the entry to create a new account.\n'
                 '3. Complete the account step.\n4. Look at the first screen.\n5. Finish the flow and tap Bring to life.')
        fake = agent([TOP], steps=steps)
        fake.checkpoint_verdicts = {f'expected_{n}': {'verdict': 'satisfied' if n == 1 else 'not_reached', 'required': True,
                                                      'scope': 'during_run'} for n in range(1, 6)}
        self.assertEqual(la.missing_controls(fake), [])
        for n in range(1, 5):fake.checkpoint_verdicts[f'expected_{n}']['verdict'] = 'satisfied'
        self.assertEqual(la.missing_controls(fake), ['Bring to life'])

    def test_first_step_control_never_fails_alone(self):
        # TC-5567-INF-08: 'Try again' in step 1; the replayed setup is not proof the story card was there.
        fake = agent([TOP], steps='Then run the case:\n1. Tap Try again.\n2. Close without saving.')
        fake.checkpoint_verdicts = {'expected_1': {'verdict': 'not_reached', 'required': True, 'scope': 'during_run'}}
        self.assertEqual(la.missing_controls(fake), [])

    def test_no_checks_is_no_evidence(self):
        fake = agent([TOP])
        fake.checkpoint_verdicts = {}
        self.assertEqual(la.missing_controls(fake), [])

    def test_steps_are_numbered(self):
        self.assertEqual(la.named_steps({'steps': STEPS}), [('Show me 4 more', 2), ('Edit', 3)])

    def test_run_that_never_reached_the_case_start_misses_nothing(self):
        fake = agent([TOP], replay_mode='handed_off')
        self.assertEqual(la.missing_controls(fake), [])


if __name__ == '__main__':
    unittest.main()
