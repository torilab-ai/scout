"""Each workspace keeps its own setup blocks, actors and pinned accounts (synthetic folders; no device)."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scout_mobile.contracts import actors, setup_blocks
from scout_mobile.core import scope
from scout_mobile.mcp_server import list_setup_blocks, save_setup_block

PKG = 'com.example.app'
A, B = 'aaaaaaaa-1111-4111-8111-111111111111', 'bbbbbbbb-2222-4222-8222-222222222222'


def block(name, label='Open'):
    return {'name': name, 'platform': 'Android', 'package': PKG, 'starts_from': 'home', 'ends_on': 'there', 'ends_on_text': 'There',
            'after': '', 'params': [], 'actions': [{'id': 'open', 'operation': 'TAP', 'package': PKG, 'selector': {'text': label}}]}


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name) / 'setup-blocks'
        env = mock.patch.dict(os.environ, {'SCOUT_BLOCKS_DIR': str(self.base)})
        env.start();self.addCleanup(env.stop)
        os.environ.pop('SCOUT_WORKSPACE', None)

    def test_without_workspaces_the_single_project_layout_is_used(self):
        save_setup_block(block('open_home'))
        self.assertTrue((self.base / 'Android' / PKG / 'open_home' / '1.json').is_file())

    def test_two_workspaces_never_see_each_others_blocks(self):
        scope.register(self.base, A, 'team-a', 'Team A')
        scope.register(self.base, B, 'team-b')
        save_setup_block(block('open_home'), workspace_id=A)
        save_setup_block(block('open_settings', 'Settings'), workspace_id=B)
        self.assertTrue((self.base / 'workspaces' / 'team-a' / 'Android' / PKG / 'open_home' / '1.json').is_file())
        self.assertTrue((self.base / 'workspaces' / 'team-b' / 'Android' / PKG / 'open_settings' / '1.json').is_file())
        self.assertEqual([b['name'] for b in list_setup_blocks(package=PKG, workspace_id=A)['blocks']], ['open_home'])
        self.assertEqual([b['name'] for b in list_setup_blocks(package=PKG, workspace_id=B)['blocks']], ['open_settings'])
        # Two workspaces hold blocks and none is named: refuse instead of guessing.
        with self.assertRaisesRegex(scope.ScopeError, 'name the workspace'):
            setup_blocks.store()
        with mock.patch.dict(os.environ, {'SCOUT_WORKSPACE': B}):
            self.assertEqual([b['name'] for b in list_setup_blocks(package=PKG)['blocks']], ['open_settings'])

    def test_a_single_workspace_is_used_without_naming_it(self):
        scope.register(self.base, A, 'team-a')
        save_setup_block(block('open_home'), workspace_id=A)
        self.assertTrue((self.base / 'workspaces' / 'team-a' / 'Android' / PKG / 'open_home' / '1.json').is_file())
        self.assertEqual([b['name'] for b in list_setup_blocks(package=PKG)['blocks']], ['open_home'])

    def test_a_saved_case_expands_its_own_workspaces_blocks(self):
        scope.register(self.base, A, 'team-a')
        scope.register(self.base, B, 'team-b')
        save_setup_block(block('open_home'), workspace_id=A)
        save_setup_block(block('open_home', 'Home of B'), workspace_id=B)
        case = {'workspace_id': B, 'platform': 'Android', 'execution': {'schema_version': 2, 'required_capabilities': ['setup_blocks'], 'actions': [
            {'id': 'setup', 'operation': 'USE_BLOCK', 'package': PKG, 'block': 'open_home', 'params': {}}]}}
        setup_blocks.resolve_case(case, 'Android')
        self.assertEqual(case['execution']['actions'][0]['selector']['text'], 'Home of B')

    def test_actors_and_pinned_accounts_belong_to_one_workspace(self):
        data = Path(self.folder.name) / 'data-profiles'
        (data / 'workspaces' / 'team-a').mkdir(parents=True)
        (data / 'workspaces' / B).mkdir(parents=True)
        (data / 'workspaces' / 'team-a' / 'actors.json').write_text(json.dumps({'actors': []}))
        scope.register(data, A, 'team-a')
        with mock.patch.object(actors, 'ACTORS_FILE', data / 'actors.json'), mock.patch.object(actors, 'ACCOUNTS_FILE', data / 'accounts.local.json'):
            with scope.using(A):
                self.assertEqual(actors._scoped(actors.ACTORS_FILE), data / 'workspaces' / 'team-a' / 'actors.json')
            with scope.using(B):
                self.assertEqual(actors._scoped(actors.ACCOUNTS_FILE), data / 'workspaces' / B / 'accounts.local.json')
            with self.assertRaises(scope.ScopeError):
                actors._scoped(actors.ACTORS_FILE)

    def test_workspace_ids_and_folder_names_are_checked(self):
        with self.assertRaises(scope.ScopeError):
            with scope.using('../etc'):pass
        scope.register(self.base, A, 'team-a')
        with self.assertRaisesRegex(scope.ScopeError, 'another workspace'):
            scope.register(self.base, B, 'team-a')


if __name__ == '__main__':
    unittest.main()
