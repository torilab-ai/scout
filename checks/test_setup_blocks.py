"""Setup blocks: schema, storage, save-time checks and run-start expansion.

Synthetic inputs only: no device, dashboard or real app is involved. The block below is modelled on the Twomi create
flow but nothing here was observed on a device.
"""
import copy
import os
import json
from scout_mobile.core import scope
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from pydantic import ValidationError

from scout_mobile.contracts import setup_blocks
from scout_mobile.runner.agent import Agent, RunConfig
from scout_mobile.devices.device import AndroidDevice
from scout_mobile.runner.execution_runtime import Boundary, Protocol
from scout_mobile.contracts.execution_contract import check_support, validate_execution
from scout_mobile.mcp_server import _normalize_case_item, get_setup_block, list_setup_blocks, run_setup_block, save_setup_block
from checks.tool_patch import patch_tools

PKG = 'com.example.synthetic'


def tap(id, text, **kw):
    return {'id': id, 'operation': 'TAP', 'package': PKG, 'selector': {'text': text}, **kw}


def step2_block(**changes):
    block = {
        'name': 'create_step2', 'platform': 'Android', 'package': PKG, 'description': 'Open Step 2 with a style picked.',
        'starts_from': 'Home', 'ends_on': 'Step 2 of 3 with {{style}} picked', 'ends_on_text': 'Step 2 of 3',
        'params': [{'name': 'style', 'description': 'Art style', 'default': 'Realistic', 'choices': ['Realistic', 'Anime', 'Chibi']},
                   {'name': 'avatar_name', 'description': 'Name typed in Step 1'}],
        'actions': [
            tap('open_create', 'Create avatar', appear_ms=20000, wait_text='Step 1 of 3', timeout_ms=15000),
            {'id': 'type_name', 'operation': 'TYPE_TEXT', 'package': PKG, 'selector': {'class_name': 'android.widget.EditText'}, 'text': '{{avatar_name}}'},
            tap('next', 'Next', appear_ms=5000, wait_text='Step 2 of 3', timeout_ms=10000),
            {'id': 'reveal_chibi', 'operation': 'SWIPE', 'package': PKG, 'selector': {'text': '3D Game'}, 'direction': 'left',
             'wait_text': 'Chibi', 'timeout_ms': 8000, 'when': {'param': 'style', 'equals': ['Chibi']}},
            {**tap('pick_style', '{{style}}', appear_ms=5000), 'when': {'param': 'style', 'not_equals': ['Realistic']}},
            {'id': 'on_step2', 'operation': 'REQUIRE', 'package': PKG, 'require_text': 'Step 2 of 3', 'reason': 'Step 2 for {{avatar_name}} did not open.'},
        ]}
    block.update(changes)
    return block


def case_with(actions, capabilities=('setup_blocks',), platform='Android', **execution):
    return {'id': 'c1', 'revision': 3, 'platform': platform, 'app_id': PKG, 'title': 't',
            'execution': {'schema_version': 2, 'required_capabilities': list(capabilities), 'actions': actions, **execution}}


def use(params=None, id='setup', block='create_step2'):
    return {'id': id, 'operation': 'USE_BLOCK', 'package': PKG, 'block': block, 'params': params or {}}


class BlockStoreCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {'SCOUT_BLOCKS_DIR': self.folder.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()


class BlockValidationTest(unittest.TestCase):
    def test_valid_block(self):
        block = setup_blocks.validate_block(step2_block())
        self.assertEqual(len(block['actions']), 6)

    def test_undeclared_param_fails(self):
        block = step2_block()
        block['actions'][0]['wait_text'] = '{{screen}}'
        with self.assertRaisesRegex(ValueError, "undeclared param 'screen'"):
            setup_blocks.validate_block(block)

    def test_unused_param_fails(self):
        block = step2_block(params=step2_block()['params'] + [{'name': 'mood'}])
        with self.assertRaisesRegex(ValueError, "'mood' is declared but no action uses it"):
            setup_blocks.validate_block(block)

    def test_param_outside_text_fields_fails(self):
        block = step2_block()
        block['actions'][3]['direction'] = '{{style}}'
        with self.assertRaisesRegex(ValueError, 'only in text'):
            setup_blocks.validate_block(block)

    def test_purchase_entry_and_nesting_refused(self):
        for operation in ('PURCHASE_ENTRY', 'USE_BLOCK'):
            block = step2_block()
            block['actions'].append({'id': 'x', 'operation': operation, 'package': PKG})
            with self.assertRaisesRegex(ValueError, 'cannot use'):
                setup_blocks.validate_block(block)

    def test_other_package_refused(self):
        block = step2_block()
        block['actions'][0]['package'] = 'com.other.app'
        with self.assertRaisesRegex(ValueError, "block's package"):
            setup_blocks.validate_block(block)

    def test_when_value_outside_choices_refused(self):
        block = step2_block()
        block['actions'][3]['when'] = {'param': 'style', 'equals': ['Pixel']}
        with self.assertRaisesRegex(ValueError, 'outside its choices'):
            setup_blocks.validate_block(block)

    def test_invalid_action_shape_refused(self):
        block = step2_block()
        del block['actions'][0]['selector']
        with self.assertRaisesRegex(ValueError, 'grounded selector'):
            setup_blocks.validate_block(block)

    def test_starts_from_and_ends_on_required(self):
        for key in ('starts_from', 'ends_on', 'ends_on_text'):
            block = step2_block()
            del block[key]
            with self.assertRaisesRegex(ValueError, key):
                setup_blocks.validate_block(block)

    def test_duplicate_action_ids_refused(self):
        block = step2_block()
        block['actions'][1]['id'] = 'open_create'
        with self.assertRaisesRegex(ValueError, 'unique id'):
            setup_blocks.validate_block(block)


class ReferenceSchemaTest(unittest.TestCase):
    def test_reference_requires_setup_blocks_capability(self):
        with self.assertRaisesRegex(ValidationError, 'setup_blocks'):
            validate_execution(case_with([use()], capabilities=())['execution'])

    def test_reference_takes_no_selector_or_wait(self):
        for extra in ({'selector': {'text': 'Go'}}, {'wait_text': 'Done'}, {'optional': True}):
            with self.assertRaisesRegex(ValidationError, 'USE_BLOCK takes only'):
                validate_execution(case_with([{**use(), **extra}])['execution'])

    def test_bad_block_name_refused(self):
        with self.assertRaisesRegex(ValidationError, 'block name'):
            validate_execution(case_with([use(block='Create-Step2')])['execution'])

    def test_block_fields_only_on_use_block(self):
        with self.assertRaisesRegex(ValidationError, 'Only USE_BLOCK'):
            validate_execution(case_with([{'id': 'b', 'operation': 'BACK', 'package': PKG, 'params': {'a': 'b'}}], capabilities=())['execution'])

    def test_saved_definitions_cannot_use_expanded_ids(self):
        with self.assertRaisesRegex(ValidationError, 'letters, digits'):
            validate_execution(case_with([{'id': 'setup.back', 'operation': 'BACK', 'package': PKG}], capabilities=())['execution'])


class StoreTest(BlockStoreCase):
    def test_revisions_and_conflicts(self):
        first = save_setup_block(step2_block(), 0)
        self.assertEqual(first['revision'], 1)
        with self.assertRaisesRegex(ValueError, 'at revision 1, not 0'):
            save_setup_block(step2_block(description='changed'), 0)
        self.assertTrue(save_setup_block(step2_block(), 1)['unchanged'])
        second = save_setup_block(step2_block(description='changed'), 1)
        self.assertEqual(second['revision'], 2)
        self.assertNotEqual(first['fingerprint'], second['fingerprint'])
        self.assertEqual(get_setup_block('create_step2', PKG, revision=1)['block']['description'], 'Open Step 2 with a style picked.')
        self.assertEqual(get_setup_block('create_step2', PKG)['block']['revision'], 2)
        listed = list_setup_blocks(package=PKG)['blocks']
        self.assertEqual([(b['name'], b['revision'], b['actions']) for b in listed], [('create_step2', 2, 6)])
        self.assertEqual(list_setup_blocks(platform='iOS')['blocks'], [])
        self.assertEqual(len(list_setup_blocks(query='step 2 OF 3')['blocks']), 1)
        self.assertEqual(list_setup_blocks(query='Customize')['blocks'], [])

    def test_a_block_may_name_the_runs_account_in_a_selector_only(self):
        from scout_mobile.contracts import setup_blocks
        tap = {'id': 'switch', 'operation': 'TAP', 'package': PKG, 'selector': {'text': '{{account_username}}'}, 'wait_text': 'Followers'}
        block = {'name': 'open_list', 'platform': 'Android', 'package': PKG, 'starts_from': 'Account', 'ends_on': 'list',
                 'ends_on_text': 'Followers', 'after': '', 'params': [], 'actions': [tap]}
        save_setup_block(block, 0)
        expanded, _ = setup_blocks.expand({'schema_version': 2, 'required_capabilities': ['setup_blocks'], 'actions': [
            {'id': 's', 'operation': 'USE_BLOCK', 'package': PKG, 'block': 'open_list', 'params': {}}]}, 'Android')
        self.assertEqual(expanded['actions'][0]['selector']['text'], '{{account_username}}')  # filled in when it runs
        with self.assertRaisesRegex(Exception, 'only in a selector'):
            save_setup_block({**block, 'name': 'bad_one', 'actions': [{**tap, 'wait_text': '{{account_username}}'}]}, 0)

    def test_app_notes_come_with_the_apps_blocks(self):
        save_setup_block(step2_block(), 0)
        self.assertNotIn('app_notes', list_setup_blocks(package=PKG))
        (Path(self.folder.name) / 'Android' / PKG / 'NOTES.md').write_text('Faces take about 40 s.')
        self.assertEqual(list_setup_blocks(package=PKG)['app_notes'], 'Faces take about 40 s.')
        self.assertEqual([b['name'] for b in list_setup_blocks(package=PKG)['blocks']], ['create_step2'])
        self.assertNotIn('app_notes', list_setup_blocks())

    def test_missing_block_and_revision(self):
        with self.assertRaisesRegex(ValueError, 'No setup block'):
            setup_blocks.load('Android', PKG, 'create_step2')
        save_setup_block(step2_block(), 0)
        with self.assertRaisesRegex(ValueError, 'no revision 7'):
            setup_blocks.load('Android', PKG, 'create_step2', 7)

    def test_preview_expansion(self):
        save_setup_block(step2_block(), 0)
        preview = get_setup_block('create_step2', PKG, params={'avatar_name': 'Mio', 'style': 'Chibi'})
        self.assertEqual([a['id'] for a in preview['expanded_actions']],
                         ['setup.open_create', 'setup.type_name', 'setup.next', 'setup.reveal_chibi', 'setup.pick_style', 'setup.on_step2'])
        self.assertIn('target_gestures', preview['required_capabilities'])


class SaveTimeCheckTest(BlockStoreCase):
    def setUp(self):
        super().setUp()
        save_setup_block(step2_block(), 0)

    def item(self, case):
        return {'request_id': 'r', 'case': case}

    def test_valid_reference_passes(self):
        _normalize_case_item(self.item(case_with([use({'avatar_name': 'Mio', 'style': 'Anime'})])))

    def test_unknown_block_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "No setup block 'create_step9'"):
            _normalize_case_item(self.item(case_with([use({'avatar_name': 'Mio'}, block='create_step9')])))

    def test_unknown_missing_and_out_of_choice_params_fail(self):
        for params, message in (({'avatar_name': 'Mio', 'colour': 'red'}, "no param 'colour'"),
                                ({'style': 'Anime'}, "needs the param 'avatar_name'"),
                                ({'avatar_name': 'Mio', 'style': 'Pixel'}, 'must be one of')):
            with self.assertRaisesRegex(ValueError, message):
                _normalize_case_item(self.item(case_with([use(params)])))

    def test_block_saved_for_other_platform_is_not_found(self):
        with self.assertRaisesRegex(ValueError, 'on iOS'):
            _normalize_case_item(self.item(case_with([use({'avatar_name': 'Mio'})], platform='iOS')))

    def test_expanded_case_must_stay_valid(self):
        # A 190-character name is a valid param, but the REQUIRE reason it fills grows past 200 characters.
        with self.assertRaisesRegex(ValueError, 'not valid with its setup blocks expanded'):
            _normalize_case_item(self.item(case_with([use({'avatar_name': 'M' * 190})])))

    def test_cases_without_blocks_are_untouched(self):
        case = case_with([{'id': 'b', 'operation': 'BACK', 'package': PKG}], capabilities=())
        self.assertEqual(_normalize_case_item(self.item(copy.deepcopy(case)))['case'], case)


class RunStartExpansionTest(BlockStoreCase):
    def setUp(self):
        super().setUp()
        save_setup_block(step2_block(), 0)

    def test_expands_in_place_with_prefixed_ids_and_records_revision(self):
        case = case_with([use({'avatar_name': 'Mio'}), tap('own', 'Describe her')],
                         temporal_assertions=[{'id': 'hint', 'after_action': 'setup', 'mode': 'within', 'text': 'Pick a style',
                                               'context_text': 'Step 2 of 3', 'window_ms': 3000}],
                         capabilities=('setup_blocks', 'temporal_ui'))
        saved = copy.deepcopy(case['execution'])
        execution = check_support(case, 'Android', 'appium')
        # Realistic (the default) needs neither the swipe nor the style tap.
        self.assertEqual([a['id'] for a in execution['actions']], ['setup.open_create', 'setup.type_name', 'setup.next', 'setup.on_step2', 'own'])
        self.assertEqual(execution['actions'][1]['text'], 'Mio')
        self.assertEqual(execution['actions'][3]['reason'], 'Step 2 for Mio did not open.')
        self.assertEqual(execution['temporal_assertions'][0]['after_action'], 'setup.on_step2')
        self.assertIn('text_entry', execution['required_capabilities'])
        self.assertNotIn('target_gestures', execution['required_capabilities'])
        record = case['block_expansion']['blocks'][0]
        self.assertEqual((record['block'], record['revision'], record['params']), ('create_step2', 1, {'style': 'Realistic', 'avatar_name': 'Mio'}))
        self.assertEqual(case['block_expansion']['source_execution'], validate_execution(saved))
        self.assertEqual(case['execution'], execution)

    def test_when_keeps_style_specific_actions(self):
        execution = check_support(case_with([use({'avatar_name': 'Mio', 'style': 'Chibi'})]), 'Android', 'appium')
        ids = [a['id'] for a in execution['actions']]
        self.assertIn('setup.reveal_chibi', ids)
        self.assertEqual(execution['actions'][ids.index('setup.pick_style')]['selector']['text'], 'Chibi')
        self.assertIn('target_gestures', execution['required_capabilities'])

    def test_pinned_at_first_check_then_edits_apply_to_next_run(self):
        case = case_with([use({'avatar_name': 'Mio'})])
        check_support(case, 'Android', 'appium')  # batch start
        edited = step2_block()
        edited['actions'][0]['wait_text'] = 'Step 1 of three'
        save_setup_block(edited, 1)
        again = check_support(case, 'Android', 'appium')  # the run itself, later in the batch
        self.assertEqual(again['actions'][0]['wait_text'], 'Step 1 of 3')
        self.assertEqual(case['block_expansion']['blocks'][0]['revision'], 1)
        fresh = case_with([use({'avatar_name': 'Mio'})])  # the next run of the saved case
        self.assertEqual(check_support(fresh, 'Android', 'appium')['actions'][0]['wait_text'], 'Step 1 of three')
        self.assertEqual(fresh['block_expansion']['blocks'][0]['revision'], 2)

    def test_two_references_to_the_same_block(self):
        execution = check_support(case_with([use({'avatar_name': 'Mio'}, id='first'), use({'avatar_name': 'Rin'}, id='second')]), 'Android', 'appium')
        self.assertEqual([a['id'] for a in execution['actions'] if a['operation'] == 'TYPE_TEXT'], ['first.type_name', 'second.type_name'])

    def test_missing_block_blocks_the_run(self):
        with self.assertRaisesRegex(ValueError, 'No setup block'):
            check_support(case_with([use(block='gone')]), 'Android', 'appium')

    def test_block_feature_unsupported_on_platform_fails_closed(self):
        ios = step2_block(platform='iOS', params=[], ends_on='Away', actions=[{'id': 'away', 'operation': 'BACKGROUND', 'package': PKG}])
        save_setup_block(ios, 0)
        with self.assertRaisesRegex(ValueError, 'app_background'):
            check_support(case_with([use()], platform='iOS'), 'iOS', 'appium')

    def test_too_many_actions_once_expanded(self):
        own = [{'id': f'b{i}', 'operation': 'BACK', 'package': PKG} for i in range(97)]
        with self.assertRaisesRegex(ValueError, 'limit is 100'):
            check_support(case_with([use({'avatar_name': 'Mio'})] + own), 'Android', 'appium')


def simple(name, after='', text='Ready', **extra):
    return {'name': name, 'package': PKG, 'after': after, 'starts_from': 'Anywhere', 'ends_on': f'{name} done',
            'ends_on_text': text, 'actions': [tap('go', name.title())], **extra}


class ChainAndMapTest(BlockStoreCase):
    def test_after_must_exist_and_cannot_loop(self):
        with self.assertRaisesRegex(ValueError, "No setup block 'first'"):
            save_setup_block(simple('second', after='first'), 0)
        save_setup_block(simple('first'), 0)
        save_setup_block(simple('second', after='first'), 0)
        save_setup_block(simple('third', after='second'), 0)
        self.assertEqual(get_setup_block('third', PKG)['chain'], ['first', 'second', 'third'])
        with self.assertRaisesRegex(ValueError, 'loop'):
            save_setup_block(simple('first', after='third'), 1)

    def test_map_is_written_on_save_as_a_tree(self):
        save_setup_block(simple('first'), 0)
        save_setup_block(simple('second', after='first', params=[{'name': 'who', 'default': 'Mio'}], ends_on_text='Hi {{who}}'), 0)
        save_setup_block(simple('other'), 0)
        text = setup_blocks.map_path('Android', PKG).read_text(encoding='utf-8')
        self.assertEqual(text, setup_blocks.render_map('Android', PKG))
        self.assertIn('- **first** (rev 1, 1 actions)', text)
        self.assertIn('  - **second** (rev 1, 1 actions): who=Mio', text)
        self.assertIn('(checks "Hi {{who}}")', text)
        self.assertLess(text.index('**first**'), text.index('**other**'))

    def test_run_dry_run_builds_the_chain_and_checks_ends_on_text(self):
        save_setup_block(step2_block(ends_on_text='Step 2 for {{avatar_name}}'), 0)
        save_setup_block(simple('pick_more', after='create_step2'), 0)
        result = run_setup_block('create_step2', PKG, 'unused-serial', shared_params={'avatar_name': 'Mio', 'unrelated': 'x'},
                                 params={'create_step2': {'style': 'Anime'}}, dry_run=True)
        self.assertEqual(result['case']['assertion_text'], 'Step 2 for Mio')
        self.assertEqual(result['case']['execution']['finish'], 'verify')
        self.assertEqual(result['blocks'][0]['params'], {'style': 'Anime', 'avatar_name': 'Mio'})
        chained = run_setup_block('pick_more', PKG, 'unused-serial', shared_params={'avatar_name': 'Mio'}, dry_run=True)
        self.assertEqual([a['id'] for a in chained['case']['execution']['actions']], ['create_step2', 'pick_more'])
        self.assertEqual(chained['expanded_actions'][-1]['id'], 'pick_more.go')
        with self.assertRaisesRegex(ValueError, 'not in the chain'):
            run_setup_block('create_step2', PKG, 'unused-serial', params={'pick_more': {}}, dry_run=True)
        with self.assertRaisesRegex(ValueError, "needs the param 'avatar_name'"):
            run_setup_block('create_step2', PKG, 'unused-serial', dry_run=True)

    def test_real_run_reaches_the_runner_with_heal_replay(self):
        # run_setup_block once crashed before the device because _run_case lost its replay argument.
        save_setup_block(step2_block(), 0)
        from scout_mobile import mcp_server
        with patch_tools('_select_device', return_value='phone'), patch_tools('Agent') as agent, \
                patch_tools('_drive_mcp_agent', return_value={}), patch_tools('_mcp_agent_response', return_value={'ok': True}), \
                patch_tools('load_local_env'):
            self.assertEqual(run_setup_block('create_step2', PKG, 'phone', shared_params={'avatar_name': 'Mio'}), {'ok': True})
        self.assertEqual(agent.call_args.args[0].replay, 'heal')

    def test_undeclared_param_in_ends_on_text_refused(self):
        with self.assertRaisesRegex(ValueError, "ends_on_text uses the undeclared param 'who'"):
            save_setup_block(simple('first', ends_on_text='Hi {{who}}'), 0)


class RunRecordTest(BlockStoreCase):
    def test_trace_uses_prefixed_ids_and_result_records_block_revision(self):
        save_setup_block({'name': 'continue_on', 'package': PKG, 'starts_from': 'Synthetic', 'ends_on': 'Synthetic', 'ends_on_text': 'Synthetic', 'actions': [
            {'id': 'cta', 'operation': 'TAP', 'package': PKG, 'selector': {'resource_id': 'app:id/cta'}}]}, 0)
        xml = ('<hierarchy><node text="Synthetic" class="Text" bounds="[0,0][500,60]"/>'
               '<node text="Continue" resource-id="app:id/cta" class="Button" clickable="true" bounds="[20,100][420,180]"/></hierarchy>')
        device = AndroidDevice('synthetic')
        device.size = lambda: (500, 900)
        screen = device._parse(ET.fromstring(xml), xml)
        with tempfile.TemporaryDirectory() as folder:
            case = case_with([use(block='continue_on')])
            agent = Agent(RunConfig(PKG, 'synthetic', case, Path(folder), backend='appium'))
            agent.device = mock.Mock()
            agent.screenshot = agent.screenshot_deferred = mock.Mock(return_value=None)
            agent.device.observe.return_value = screen
            agent.device.foreground.return_value = PKG
            agent.boundary = Boundary(agent)
            agent.protocol = Protocol(agent)
            final = agent.protocol.run()
            self.assertEqual([h['action_id'] for h in agent.history], ['setup.cta'])
            result = agent.write_result('Passed', 'Synthetic.', final)['execution']
        self.assertEqual(result['definition']['actions'][0]['operation'], 'USE_BLOCK')
        self.assertEqual([a['id'] for a in result['expanded_definition']['actions']], ['setup.cta'])
        self.assertEqual((result['blocks'][0]['block'], result['blocks'][0]['revision']), ('continue_on', 1))


class SharedBlocksTest(unittest.TestCase):
    """Blocks committed to setup-blocks/ by any team member must load and match their file names and fingerprints."""
    @staticmethod
    def workspace_roots():
        """Each workspace's block folder (setup-blocks/workspaces/<name>), or setup-blocks itself before workspaces."""
        root = Path(__file__).resolve().parents[1] / 'setup-blocks'
        spaces = root / 'workspaces'
        return root, (sorted(p for p in spaces.iterdir() if p.is_dir()) if spaces.is_dir() else [root])

    def test_committed_maps_match_their_blocks(self):
        root, spaces = self.workspace_roots()
        names = {v['folder']: k for k, v in json.loads((root / 'workspaces.json').read_text()).items()} if (root / 'workspaces.json').is_file() else {}
        with mock.patch.dict(os.environ, {'SCOUT_BLOCKS_DIR': str(root)}):
            for space in spaces:
                with scope.using(names.get(space.name, '') if space != root else ''):
                    for folder in sorted(p for p in space.glob('*/*') if p.is_dir() and p.parent.name in {'Android', 'iOS'}):
                        with self.subTest(app=str(folder.relative_to(root))):
                            self.assertEqual((folder / 'MAP.md').read_text(encoding='utf-8'), setup_blocks.render_map(folder.parent.name, folder.name),
                                             'MAP.md is generated by save_setup_block; save a block again to refresh it.')

    def test_committed_blocks_are_valid(self):
        root, spaces = self.workspace_roots()
        for path in sorted(p for space in spaces for p in space.glob('*/*/*/*.json') if p.parts[-4] in {'Android', 'iOS'}):
            with self.subTest(block=str(path.relative_to(root))):
                import json
                record = json.loads(path.read_text(encoding='utf-8'))
                block = setup_blocks.validate_block({k: record[k] for k in setup_blocks.Block.model_fields if k in record})
                platform, package, name = path.parts[-4:-1]
                self.assertEqual((block['platform'], block['package'], block['name']), (platform, package, name))
                self.assertEqual(record['revision'], int(path.stem))
                self.assertEqual(record['fingerprint'], setup_blocks.block_fingerprint(block))


class ParameterizeTest(unittest.TestCase):
    def test_observed_values_become_params(self):
        actions = [tap('step_4', 'Anime', wait_text='Anime style for Mio'),
                   {'id': 'step_5', 'operation': 'TYPE_TEXT', 'package': PKG, 'selector': {'class_name': 'android.widget.EditText'}, 'text': 'Mio'}]
        out, notes = setup_blocks.parameterize(actions, {'style': 'Anime', 'avatar_name': 'Mio'})
        self.assertEqual(out[0]['selector']['text'], '{{style}}')
        self.assertEqual(out[0]['wait_text'], '{{style}} style for {{avatar_name}}')
        self.assertEqual(out[1]['text'], '{{avatar_name}}')
        self.assertEqual(actions[0]['selector']['text'], 'Anime')
        self.assertEqual(len(notes), 4)
        setup_blocks.validate_block({'name': 'pick', 'package': PKG, 'starts_from': 'Step 2', 'ends_on': 'Style picked', 'ends_on_text': 'Step 2', 'actions': out,
                                     'params': [{'name': 'style', 'default': 'Anime'}, {'name': 'avatar_name', 'default': 'Mio'}]})


if __name__ == '__main__':
    unittest.main()


class ImportSetupColumnTest(BlockStoreCase):
    """A generate-test-cases row's Setup cell becomes USE_BLOCK steps for its block's whole after chain."""

    def setUp(self):
        super().setUp()
        from scout_mobile.contracts import skill_import
        self.si = skill_import
        first = {'name': 'create_step1', 'platform': 'Android', 'package': PKG, 'description': 'Open Step 1.', 'starts_from': 'Home',
                 'ends_on': 'Step 1 of 3', 'ends_on_text': 'Step 1 of 3', 'actions': [tap('open_create', 'Create avatar', wait_text='Step 1 of 3', timeout_ms=15000)]}
        setup_blocks.save(first)
        setup_blocks.save(step2_block(after='create_step1', starts_from='Step 1 of 3', actions=step2_block()['actions'][1:]))

    def row(self, setup, **changes):
        values = {'ID': 'TC-1-01', 'Title': 'Style row', 'Story': 'CA-1', 'Priority': 'P1', 'Mode': 'LIVE', 'Negative': 'no', 'Preconditions': '',
                  'Steps': '1. Tap Refine.', 'Expected result': 'Refined text shows.', 'Trace': '', 'Status': '', 'Setup': setup}
        return {**values, **changes}

    def test_setup_cell_runs_the_chain_with_its_params(self):
        converted = self.si.convert_row(self.row('create_step2 | style=Chibi | avatar_name=Kai'), 'Android', PKG, 'P')['definition']
        actions = converted['execution']['actions']
        self.assertEqual([(a['block'], a.get('params')) for a in actions], [('create_step1', None), ('create_step2', {'style': 'Chibi', 'avatar_name': 'Kai'})])
        self.assertEqual(converted['execution']['finish'], 'model')
        self.assertTrue(converted['steps'].startswith(self.si.SETUP_NOTE + 'Step 2 of 3 with Chibi picked'))
        self.assertIn(self.si.RUN_CASE + '\n1. Tap Refine.', converted['steps'])

    def test_unknown_block_or_param_is_rejected_with_the_saved_ones(self):
        with self.assertRaisesRegex(self.si.Rejected, 'Saved blocks: create_step1, create_step2'):
            self.si.convert_row(self.row('create_faces'), 'Android', PKG, 'P')
        with self.assertRaisesRegex(self.si.Rejected, "takes 'colour'|'colour'"):
            self.si.convert_row(self.row('create_step2 | avatar_name=Kai | colour=red'), 'Android', PKG, 'P')
        with self.assertRaisesRegex(self.si.Rejected, 'must be one of'):
            self.si.convert_row(self.row('create_step2 | avatar_name=Kai | style=Pixel'), 'Android', PKG, 'P')
        with self.assertRaisesRegex(self.si.Rejected, "needs the param 'avatar_name'"):
            self.si.convert_row(self.row('create_step2'), 'Android', PKG, 'P')

    def test_empty_setup_keeps_the_old_hash(self):
        row = self.row('')
        older = {key: value for key, value in row.items() if key != 'Setup'}
        self.assertEqual(self.si.source_hash(row, PKG), self.si.source_hash(older, PKG))
        self.assertNotIn('execution', self.si.convert_row(row, 'Android', PKG, 'P')['definition'])


class BlockControlsTest(BlockStoreCase):
    def test_controls_show_in_the_map_and_leave_old_fingerprints_alone(self):
        plain = setup_blocks.save(step2_block())
        self.assertEqual(plain['fingerprint'], setup_blocks.block_fingerprint({k: v for k, v in plain.items() if k != 'controls'}))
        listed = setup_blocks.save(step2_block(controls=['Refine', 'Create her face']), expected_revision=1)
        self.assertEqual(listed['revision'], 2)
        self.assertIn('controls there: Refine, Create her face', setup_blocks.map_path('Android', PKG).read_text(encoding='utf-8'))

    def test_bad_controls_are_refused(self):
        with self.assertRaisesRegex(setup_blocks.BlockError, 'controls must be unique'):
            setup_blocks.validate_block(step2_block(controls=['Next', 'Next']))


class PickSetupTest(BlockStoreCase):
    """A case without a Setup cell starts from the block its preconditions name (synthetic blocks)."""

    def setUp(self):
        super().setUp()
        first = {'name': 'create_step1', 'platform': 'Android', 'package': PKG, 'starts_from': 'Home', 'ends_on': 'Step 1 of 3',
                 'ends_on_text': 'Step 1 of 3', 'screen_names': ['step 1'], 'actions': [tap('open_create', 'Create avatar', wait_text='Step 1 of 3', timeout_ms=15000)]}
        setup_blocks.save(first)
        setup_blocks.save(step2_block(after='create_step1', starts_from='Step 1 of 3', screen_names=['step 2 Look', 'story sheet'], actions=step2_block()['actions'][1:]))
        setup_blocks.save({'name': 'open_customize', 'platform': 'Android', 'package': PKG, 'starts_from': 'Home', 'ends_on': 'Customize', 'ends_on_text': 'Customize',
                           'screen_names': ['Customize Info'], 'actions': [tap('edit', 'Edit', wait_text='Customize', timeout_ms=8000)]})

    def test_deepest_named_block_with_choice_and_stated_params(self):
        setup, notes = setup_blocks.pick_setup('Android', PKG, 'The user is on step 2 Look with Chibi selected. Test data: Avatar name: Kai.')
        self.assertEqual(setup, 'create_step2 | style=Chibi | avatar_name=Kai')
        self.assertEqual(notes, [])

    def test_a_block_missing_a_param_falls_back_to_its_parent(self):
        setup, notes = setup_blocks.pick_setup('Android', PKG, 'The user is on step 2 Look after step 1.')
        self.assertEqual(setup, 'create_step1')
        self.assertIn('create_step2 needs avatar_name', notes[0])

    def test_names_on_separate_paths_pick_nothing(self):
        setup, notes = setup_blocks.pick_setup('Android', PKG, 'The story sheet is open.\nCustomize Info (REQ-09)')
        self.assertEqual(setup, '')
        self.assertIn('different paths', notes[0])
        self.assertEqual(setup_blocks.pick_setup('Android', PKG, 'The user has 5 tickets.'), ('', []))
