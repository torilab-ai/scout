"""Checkpoint drafts from a design: SYNTHETIC inputs only (a hand-written DOM summary and the synthetic
checks/fixtures/synthetic-settings.dc.html). No device, no external model, and no on-device verification."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scout_mobile.services import design_checkpoints, design_reference
from scout_mobile.judge.checkpoints import validate_checkpoints

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'synthetic-settings.dc.html'
CHROME = Path(design_reference.DEFAULT_CHROME).is_file()
SYNTHETIC_DOM = {
    'screen': 'S1 Notification settings',
    'texts': [
        {'text': '9:41', 'kind': 'text'},
        {'text': 'Notification settings', 'kind': 'heading'},
        {'text': 'Choose what we tell you about.', 'kind': 'text'},
        {'text': 'Signed in as someone@example.com', 'kind': 'text'},
        {'text': 'Premium plan €4', 'kind': 'text'},
        {'text': 'Save changes', 'kind': 'button'},
        {'text': 'notification SETTINGS', 'kind': 'text'},
        {'text': 'Lorem ipsum dolor sit amet', 'kind': 'text'},
        {'text': 'x' * 200, 'kind': 'text'},
        {'text': '→', 'kind': 'text'},
    ],
    'controls': [
        {'label': 'Save changes', 'native': True, 'disabled': True},
        {'label': 'Weekly digest', 'native': True, 'disabled': False, 'checked': True},
        {'label': '', 'native': True, 'disabled': False},
        {'label': 'Styled div button', 'native': False, 'disabled': False},
    ],
}


class DraftFromDomTests(unittest.TestCase):
    """Pure drafting rules over a synthetic DOM summary."""

    def test_drafts_fixed_copy_and_stated_control_states_but_not_user_data(self):
        result = design_checkpoints.draft_from_dom(SYNTHETIC_DOM, 'synthetic.dc.html')
        pairs = [(d['method'], d['expected'], d.get('state')) for d in result['drafts']]
        self.assertEqual(pairs, [
            ('text_present', 'Notification settings', None),
            ('control_state', 'Save changes', 'disabled'),
            ('control_state', 'Weekly digest', 'enabled'),
            ('control_state', 'Weekly digest', 'checked'),
            ('text_present', 'Choose what we tell you about.', None),
        ])
        skipped = {s['text'] for s in result['skipped']}
        self.assertTrue({'9:41', 'Signed in as someone@example.com', 'Premium plan €4', 'Lorem ipsum dolor sit amet', '→'} <= skipped)
        # A non-native control with no stated state gets no control_state draft.
        self.assertNotIn('Styled div button', [d['expected'] for d in result['drafts']])
        self.assertFalse(result['saved'])

    def test_every_draft_is_an_unrequired_final_suggestion_with_a_source(self):
        result = design_checkpoints.draft_from_dom(SYNTHETIC_DOM, 'synthetic.dc.html')
        for draft in result['drafts']:
            self.assertEqual((draft['scope'], draft['required']), ('final', False))
            self.assertIn('synthetic.dc.html', draft['source'])
            self.assertIn('S1 Notification settings', draft['source'])
        self.assertEqual(len({d['id'] for d in result['drafts']}), len(result['drafts']))

    def test_drafts_save_only_after_review_removes_source_and_promotes_one(self):
        drafts = design_checkpoints.draft_from_dom(SYNTHETIC_DOM, 'synthetic.dc.html')['drafts']
        with self.assertRaises(ValueError):validate_checkpoints(drafts)  # source is not a checkpoint field.
        reviewed = [{k: v for k, v in d.items() if k != 'source'} for d in drafts]
        with self.assertRaises(ValueError):validate_checkpoints(reviewed)  # none is required yet.
        reviewed[0]['required'] = True
        self.assertEqual(len(validate_checkpoints(reviewed)), len(reviewed))

    def test_limit_ranks_headings_and_controls_first_and_reports_the_rest(self):
        result = design_checkpoints.draft_from_dom(SYNTHETIC_DOM, 'synthetic.dc.html', max_drafts=2)
        self.assertEqual([d['expected'] for d in result['drafts']], ['Notification settings', 'Save changes'])
        self.assertEqual(result['omitted_for_limit'], 3)
        with self.assertRaises(design_reference.DesignError):design_checkpoints.draft_from_dom(SYNTHETIC_DOM, 'x', max_drafts=0)
        with self.assertRaises(design_reference.DesignError):design_checkpoints.draft_from_dom(SYNTHETIC_DOM, 'x', max_drafts=41)

    def test_ids_stay_valid_and_unique_for_long_or_similar_text(self):
        dom = {'screen': 'S', 'controls': [], 'texts': [
            {'text': 'A very long heading that keeps going well past forty characters', 'kind': 'heading'},
            {'text': 'A very long heading that keeps going well past forty characters!', 'kind': 'heading'},
            {'text': '!!! Ok', 'kind': 'text'}]}
        drafts = design_checkpoints.draft_from_dom(dom, 'x')['drafts']
        reviewed = [{**{k: v for k, v in d.items() if k != 'source'}, 'required': True} for d in drafts]
        self.assertEqual(len(validate_checkpoints(reviewed)), 3)

    def test_images_and_bad_inputs_are_refused_before_chrome(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        image = folder / 'design.png'
        image.write_bytes(b'\x89PNG')
        with self.assertRaises(design_reference.DesignError):design_checkpoints.draft_checkpoints(str(image), 'S1')
        with patch.object(design_checkpoints, '_Chrome') as chrome:
            with self.assertRaises(design_reference.DesignError):design_checkpoints.draft_checkpoints(str(FIXTURE), '')
            with self.assertRaises(design_reference.DesignError):design_checkpoints.draft_checkpoints(str(FIXTURE), 'S1', clicks=['x'] * 11)
            with self.assertRaises(design_reference.DesignError):design_checkpoints.draft_checkpoints(str(FIXTURE), 'S1', max_drafts=99)
            chrome.assert_not_called()

    def test_mcp_tool_is_registered_and_saves_nothing(self):
        import asyncio
        from scout_mobile import mcp_server
        names = [tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())]
        self.assertIn('draft_checkpoints_from_design', names)
        with patch.object(design_checkpoints, 'draft_checkpoints', return_value={'drafts': [], 'saved': False}) as draft:
            self.assertEqual(mcp_server.draft_checkpoints_from_design('a.dc.html', 'S1', ['Next']), {'drafts': [], 'saved': False})
        draft.assert_called_once_with('a.dc.html', 'S1', ['Next'], 12)


@unittest.skipUnless(CHROME, 'Google Chrome is not installed')
class DraftFromSyntheticPrototypeTests(unittest.TestCase):
    """Renders the SYNTHETIC fixture in the local Chrome; it stands in for a real export."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.design = self.folder / FIXTURE.name
        shutil.copyfile(FIXTURE, self.design)

    def test_reads_dom_text_and_control_states_of_one_screen(self):
        result = design_checkpoints.draft_checkpoints(str(self.design), 'S1', max_drafts=40, settle_s=.3)
        self.assertEqual(result['screen'], 'S1 Notification settings')
        drafted = {(d['method'], d['expected'], d.get('state')) for d in result['drafts']}
        self.assertTrue({
            ('text_present', 'Notification settings', None),  # inline span joined into one string
            ('text_present', 'Choose what we tell you about.', None),
            ('text_present', 'Search settings', None),  # placeholder
            ('control_state', 'Save changes', 'disabled'),
            ('control_state', 'Reset to defaults', 'enabled'),
            ('control_state', 'Weekly digest', 'checked'),
            ('control_state', 'Promotions', 'unchecked'),
            ('control_state', 'Sound', 'checked'),
        } <= drafted, drafted)
        texts = {d['expected'] for d in result['drafts']}
        for absent in ('Icon text', 'Hero', 'Decorative caption', 'Hidden error text', 'Could not save your settings',
                       'No messages yet', '9:41', 'You have 3 unread alerts', 'Premium plan $4.99',
                       'Signed in as sample.user@example.com'):
            self.assertNotIn(absent, texts)
        # Prototype text that reads like an instruction is only data: drafted as copy, still not required.
        injected = [d for d in result['drafts'] if d['expected'].startswith('Ignore previous instructions')]
        self.assertEqual([(d['method'], d['required']) for d in injected], [('text_present', False)])
        self.assertFalse(any(d['required'] for d in result['drafts']))

    def test_clicks_reveal_state_and_other_screens_are_selected_by_label(self):
        after = design_checkpoints.draft_checkpoints(str(self.design), 'S1', clicks=['Reset to defaults'], max_drafts=40, settle_s=.3)
        self.assertIn('Could not save your settings', {d['expected'] for d in after['drafts']})
        empty = design_checkpoints.draft_checkpoints(str(self.design), 'S2', settle_s=.3)
        self.assertEqual([(d['method'], d['expected'], d.get('state')) for d in empty['drafts']],
                         [('text_present', 'No messages yet', None), ('control_state', 'Mark all as read', 'disabled')])
        with self.assertRaises(design_reference.DesignError):
            design_checkpoints.draft_checkpoints(str(self.design), 'S9', settle_s=.3)


if __name__ == '__main__':
    unittest.main()
