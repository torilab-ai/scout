"""An alias app ID (apps.json "aliases") uses the saved app's blocks, notes, spend labels and account switching,
and still acts in its own ID. Synthetic: temp folders and a temp apps.json, no device."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scout_mobile.runner import account_switch
from scout_mobile.contracts import actors, app_alias, setup_blocks
from scout_mobile.mcp_server import list_setup_blocks

from test_setup_blocks import PKG, step2_block, use

ALIAS = PKG + '.reborn'


class AppAliasTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        self.apps = root / 'apps.json'
        self.apps.write_text(json.dumps({'version': 1, 'aliases': {ALIAS: PKG},
                                         'apps': {PKG: {'spends': ['^unlock\\b']}}}))
        self.env = mock.patch.dict(os.environ, {'SCOUT_BLOCKS_DIR': str(root / 'blocks'), 'SCOUT_APPS_FILE': str(self.apps)})
        self.env.start()
        setup_blocks.save(step2_block())

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def test_canonical(self):
        self.assertEqual(app_alias.canonical(ALIAS), PKG)
        self.assertEqual(app_alias.canonical(PKG), PKG)
        self.assertEqual(app_alias.canonical('com.other.app'), 'com.other.app')

    def test_alias_loads_saved_block_acting_in_alias(self):
        block = setup_blocks.load('Android', ALIAS, 'create_step2')
        self.assertEqual(block['package'], ALIAS)
        self.assertTrue(all(a['package'] == ALIAS for a in block['actions']))
        self.assertEqual(block['fingerprint'], setup_blocks.load('Android', PKG, 'create_step2')['fingerprint'])

    def test_alias_case_expands_in_alias(self):
        execution = {'schema_version': 2, 'required_capabilities': ['setup_blocks'],
                     'actions': [{**use({'avatar_name': 'Mia'}), 'package': ALIAS}]}
        expanded, records = setup_blocks.expand(execution, 'Android')
        self.assertTrue(all(a['package'] == ALIAS for a in expanded['actions']))
        self.assertEqual(records[0]['block'], 'create_step2')

    def test_alias_lists_blocks_and_saves_under_saved_id(self):
        self.assertEqual([b['name'] for b in setup_blocks.list_blocks('Android', ALIAS)], ['create_step2'])
        saved = setup_blocks.save(setup_blocks_rebased(), expected_revision=1)
        self.assertEqual(saved['package'], PKG)
        self.assertFalse((Path(self.folder.name) / 'blocks' / 'Android' / ALIAS).exists())

    def test_alias_reads_app_notes(self):
        notes = Path(self.folder.name) / 'blocks' / 'Android' / PKG / 'NOTES.md'
        notes.write_text('Wait for Step 1.')
        self.assertEqual(list_setup_blocks(package=ALIAS, platform='Android')['app_notes'], 'Wait for Step 1.')

    def test_alias_spend_labels_and_account_switch(self):
        self.assertEqual(actors.spend_labels(ALIAS, self.apps), ['^unlock\\b'])
        with mock.patch.object(account_switch, 'SUPPORTED', {PKG}):
            self.assertTrue(account_switch.supported('Android', ALIAS))
            self.assertFalse(account_switch.supported('Android', 'com.other.app'))


def setup_blocks_rebased():
    block = step2_block(description='Saved from a session on the alias ID.')
    return app_alias.rebase(block, PKG, ALIAS)


if __name__ == '__main__':
    unittest.main()
