import unittest

from scout_mobile.devices.device import Screen
from scout_mobile.runner.execution_runtime import ExecutionBlocked, locate

BUTTON = ('<node class="android.widget.Button" clickable="true" text="" content-desc="" resource-id="{rid}" bounds="{b}">'
          '<node class="android.widget.TextView" clickable="false" text="Try again" content-desc="" resource-id="" bounds="{b}"/></node>')


def screen(*nodes):
    xml = '<hierarchy><node class="android.widget.FrameLayout" clickable="false" text="" content-desc="" resource-id="" bounds="[0,0][1080,2340]">' + ''.join(nodes) + '</node></hierarchy>'
    return Screen(xml, [], '', 'f', 1080, 2340)


class SelectorGroundingTest(unittest.TestCase):
    def test_text_inside_button_resolves_to_the_button(self):
        target = locate(screen(BUTTON.format(rid='retry', b='[400,700][680,760]')), {'text': 'Try again'}, tap=True)
        self.assertEqual(target.resource_id, 'retry')
        self.assertEqual(target.bounds, (400, 700, 680, 760))
        self.assertIn('TAP', target.operations)

    def test_two_buttons_with_the_same_text_stay_ambiguous(self):
        s = screen(BUTTON.format(rid='a', b='[0,700][300,760]'), BUTTON.format(rid='b', b='[400,700][700,760]'))
        with self.assertRaises(ExecutionBlocked):
            locate(s, {'text': 'Try again'}, tap=True)

    def test_nth_picks_one_of_identical_rows_top_to_bottom(self):
        rows = [BUTTON.format(rid='', b=f'[0,{top}][1080,{top + 100}]') for top in (900, 300, 600)]
        self.assertEqual(locate(screen(*rows), {'text': 'Try again', 'nth': 1}, tap=True).bounds, (0, 300, 1080, 400))
        self.assertEqual(locate(screen(*rows), {'text': 'Try again', 'nth': 3}, tap=True).bounds, (0, 900, 1080, 1000))
        with self.assertRaises(ExecutionBlocked):
            locate(screen(*rows), {'text': 'Try again', 'nth': 4}, tap=True)
        with self.assertRaises(ExecutionBlocked):
            locate(screen(*rows), {'text': 'Try again'}, tap=True)

    def test_text_without_clickable_container_is_not_tappable(self):
        s = screen('<node class="android.widget.TextView" clickable="false" text="Try again" content-desc="" resource-id="" bounds="[0,0][100,50]"/>')
        with self.assertRaises(ExecutionBlocked):
            locate(s, {'text': 'Try again'}, tap=True)

    def test_non_tap_selector_still_matches_the_text_node(self):
        target = locate(screen(BUTTON.format(rid='retry', b='[400,700][680,760]')), {'text': 'Try again'})
        self.assertEqual(target.class_name, 'android.widget.TextView')

    def test_gesture_on_text_inside_a_tile_uses_the_tile(self):
        # Driver mode reports a grid tile labeled by its badge text; a typed SWIPE recorded on it must replay
        # across the tile, not across the small badge (which barely scrolls the grid).
        tile = ('<node class="android.view.View" clickable="true" text="" content-desc="" resource-id="" bounds="[0,1434][539,2183]">'
                '<node class="android.widget.TextView" clickable="false" text="Draft: 2" content-desc="" resource-id="" bounds="[51,1468][147,1509]"/></node>')
        target = locate(screen(tile), {'text_starts_with': 'Draft:'}, gesture=True)
        self.assertEqual(target.bounds, (0, 1434, 539, 2183))

    def test_gesture_on_text_without_a_container_uses_the_text(self):
        s = screen('<node class="android.widget.TextView" clickable="false" text="Swipe me" content-desc="" resource-id="" bounds="[0,400][1080,900]"/>')
        self.assertEqual(locate(s, {'text': 'Swipe me'}, gesture=True).bounds, (0, 400, 1080, 900))


if __name__ == '__main__':
    unittest.main()
