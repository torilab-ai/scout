"""generate-test-cases CSV conversion. Synthetic inputs only; no device or dashboard is used."""
import unittest
import unittest.mock
from unittest.mock import patch

from scout_mobile.contracts import skill_import as si
from scout_mobile.mcp_server import _normalize_case_item, get_test_case_template, mcp

HEADER = ','.join(si.COLUMNS)


def row(**overrides):
    values = {'ID': 'TC-6819-01', 'Title': 'Member opens My plans', 'Story': 'ava-6819', 'Priority': 'P0', 'Mode': 'LIVE', 'Negative': 'no',
              'Preconditions': 'Member with one active plan', 'Steps': '1. Open the Buddies tab 2. Tap the My plans chip',
              'Expected result': 'My plans lists the plan; no error message at the end', 'Trace': 'AVA-6819 AC1', 'Status': 'Not run'}
    return {**values, **overrides}


def convert(**overrides):
    return si.convert_row(row(**overrides), 'Android', 'com.example.uat', 'Twomi')


class ParseTest(unittest.TestCase):
    def test_shipped_template_header_is_accepted(self):
        rows = si.parse_csv('﻿' + HEADER + '\nTC-1-01,T,S,P0,LIVE,no,"a, b",1. x,y,z,Not run\n')
        self.assertEqual(rows[0]['Preconditions'], 'a, b')

    def test_other_csv_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'missing columns'):
            si.parse_csv('id,title\n1,x\n')

    def test_unquoted_comma_is_rejected_not_shifted(self):
        rows = si.parse_csv(HEADER + '\nTC-1-01,T,S,P0,LIVE,no,a,b,1. x,y,z,Not run\n')
        plan = si.plan_import(rows, 'Android', 'com.example.uat', 'Twomi')
        self.assertEqual(plan['ready'], [])
        self.assertIn('more cells', plan['rejected'][0]['reason'])


class ConvertTest(unittest.TestCase):
    def test_maps_to_fields_scout_requires(self):
        case = convert()['definition']
        self.assertEqual(case['title'], 'TC-6819-01 Member opens My plans')
        self.assertEqual((case['ticket_key'], case['suite'], case['app_id'], case['comparison_key']), ('AVA-6819', 'AVA-6819 LIVE', 'com.example.uat', 'TC-6819-01'))
        self.assertEqual(case['steps'], '1. Open the Buddies tab\n2. Tap the My plans chip')
        for fact in ('Priority: P0', 'Mode: LIVE', 'Trace: AVA-6819 AC1', 'Member with one active plan'):
            self.assertIn(fact, case['preconditions'])

    def test_steps_split_only_on_consecutive_numbers(self):
        self.assertEqual(si.split_steps('1. Open version 3. Tap'), '1. Open version 3. Tap')
        self.assertEqual(si.split_steps('Open it'), 'Open it')

    def test_long_title_keeps_id(self):
        title = convert(Title='x' * 400)['definition']['title']
        self.assertEqual(len(title), 160)
        self.assertEqual(si.tc_id_of(title), 'TC-6819-01')

    def test_every_clause_is_required_and_earlier_ones_may_pass_during_run(self):
        checkpoints = convert()['definition']['checkpoints']
        self.assertEqual([(item['expected'], item['scope']) for item in checkpoints], [('My plans lists the plan', 'during_run'), ('no error message at the end', 'final')])
        self.assertTrue(all(item['required'] and item['method'] == 'classification' for item in checkpoints))

    def test_absence_and_end_states_stay_final(self):
        scopes = [item['scope'] for item in si.build_checkpoints('Toast appears; no spinner remains; ends on My plans; list is shown')]
        self.assertEqual(scopes, ['during_run', 'final', 'final', 'final'])

    def test_single_clause_is_final(self):
        self.assertEqual(si.build_checkpoints('My plans lists the plan')[0]['scope'], 'final')

    def test_starting_conditions_are_left_to_the_case_author(self):
        self.assertNotIn('starting_conditions', convert(Preconditions='Signed in member')['definition'])

    def test_pronoun_clause_stays_with_the_one_before(self):
        self.assertEqual(si.merge_clauses(['Dialog "A" shows "B"', 'it offers "C"']), ['Dialog "A" shows "B"; it offers "C"'])

    def test_a_transition_keeps_its_own_checkpoint(self):
        self.assertEqual(si.merge_clauses(['The screen closes back to the video', 'the video shows the old caption']), ['The screen closes back to the video', 'the video shows the old caption'])

    def test_goal_gives_the_classifier_the_expected_result(self):
        self.assertEqual(convert()['definition']['goal'], 'Member opens My plans. Expected result: My plans lists the plan; no error message at the end')

    def test_conversion_changes_update_unchanged_rows(self):
        before = si.source_hash(row(), 'com.example.uat')
        with patch.object(si, 'CONVERTER_VERSION', 'next'):
            self.assertNotEqual(si.source_hash(row(), 'com.example.uat'), before)

    def test_unexplored_note_only_on_unexplored_non_passing_runs(self):
        footer = convert()['definition']['preconditions']
        self.assertTrue(si.run_note('Failed', footer))
        self.assertTrue(si.run_note('Inconclusive', footer))
        self.assertEqual(si.run_note('Passed', footer), '')
        self.assertEqual(si.run_note('Blocked', footer), '')
        self.assertEqual(si.run_note('Failed', 'Ordinary case'), '')

    def test_mark_explored_clears_note_and_applies_corrections(self):
        saved = {**convert()['definition'], 'id': 'case-1', 'revision': 2, 'updated': 'x', 'workspace_id': 'w'}
        marked = si.mark_explored(saved, 'run-1', 'Tap Plans', {'login_state': 'signed_in'})
        self.assertEqual(si.run_note('Failed', marked['preconditions']), '')
        self.assertIn('explored in run run-1', marked['preconditions'])
        self.assertEqual(si.saved_source(marked['preconditions']), si.saved_source(saved['preconditions']))
        self.assertEqual((marked['steps'], marked['starting_conditions']), ('Tap Plans', {'login_state': 'signed_in'}))
        self.assertNotIn('revision', marked)
        self.assertIn('explored in run run-2', si.mark_explored(marked, 'run-2')['preconditions'])
        with self.assertRaises(ValueError):
            si.mark_explored({'preconditions': 'Ordinary case'}, 'run-2')

    def test_mark_explored_replaces_checkpoints_only_when_given(self):
        saved = {**convert()['definition'], 'revision': 2, 'starting_conditions': {'account_role': 'member'}}
        checks = [{'id': 'a', 'expected': 'Caption updated', 'scope': 'final', 'required': True, 'method': 'text_present'}]
        self.assertEqual(si.mark_explored(saved, 'run-1', checkpoints=checks)['checkpoints'], checks)
        self.assertEqual(si.mark_explored(saved, 'run-1')['checkpoints'], saved['checkpoints'])

    def test_exact_text_must_match_the_exploration_run(self):
        trace = [{'operation': 'TAP', 'screen': {'text': 'Discard changes?'}}, {'operation': 'VERIFY_CHECKPOINTS'}, {'operation': 'DONE', 'screen': {'text': 'Blue #Twomi'}}]
        check = lambda text, scope, method='text_present': si.check_against_run([{'id': 'a', 'expected': text, 'scope': scope, 'required': True, 'method': method}], trace)
        check('discard changes', 'during_run')
        check('blue #twomi', 'final')
        check('#Foryou', 'final', 'text_absent')
        check('Anything', 'final', 'classification')
        for args in (('Invented', 'during_run'), ('Discard changes?', 'final'), ('Blue', 'final', 'text_absent')):
            with self.assertRaises(ValueError):
                check(*args)

    def test_a_run_without_screens_supports_no_checks(self):
        with self.assertRaises(ValueError):
            si.check_against_run([], [{'operation': 'VERIFY_CHECKPOINTS'}])

    def test_quoted_copy_becomes_literal_check(self):
        literal = [item for item in si.build_checkpoints('Plan screen shows "Cancel plan"') if item['method'] == 'text_present']
        self.assertEqual([item['expected'] for item in literal], ['Cancel plan'])
        self.assertEqual((literal[0]['scope'], literal[0]['required']), ('during_run', False))

    def test_quoted_copy_is_not_required_when_negated_or_alternative(self):
        for expected in ('No "Cancel plan" button', 'Shows "Cancel plan" or "End plan"', 'Shows "Cancel plan" if active'):
            self.assertEqual([item['method'] for item in si.build_checkpoints(expected)], ['classification'])

    def test_short_generic_copy_is_not_a_substring_check(self):
        self.assertEqual([item['method'] for item in si.build_checkpoints('Dialog shows "OK"')], ['classification'])

    def test_semicolon_inside_quotes_does_not_split(self):
        self.assertEqual(si.split_clauses('Shows "a; b"; no error'), ['Shows "a; b"', 'no error'])

    def test_too_many_checkpoints_collapse_to_one(self):
        checkpoints = si.build_checkpoints(';'.join(f'clause {index}' for index in range(13)))
        self.assertEqual(len(checkpoints), 1)

    def test_oversized_clause_is_rejected(self):
        with self.assertRaises(si.Rejected):
            si.build_checkpoints('x' * 1001)

    def test_limitations_are_warned(self):
        self.assertTrue(convert(**{'Expected result': 'The error never appears'})['warnings'])
        self.assertEqual(convert()['warnings'], [])


class RoutingTest(unittest.TestCase):
    def plan(self, *rows):
        return si.plan_import(list(rows), 'Android', 'com.example.uat', 'Twomi')

    def test_only_live_is_ready(self):
        for mode in si.HELD_MODES:
            plan = self.plan(row(Mode=mode))
            self.assertEqual((len(plan['ready']), plan['held'][0]['mode']), (0, mode))
        self.assertEqual(len(self.plan(row())['ready']), 1)

    def test_held_rows_the_phone_can_run_say_how(self):
        offline = self.plan(row(Mode='MOCK', Steps='1. Turn the network off. 2. Send a message.', **{'Expected result': 'The send fails and a failed mark shows'}))['held'][0]
        self.assertTrue(offline['try_on_phone'])
        self.assertIn('svc wifi disable', offline['phone_routes'][0])
        tracking = self.plan(row(Mode='DEV', **{'Expected result': 'The analytics event fires with to_state=on'}))['held'][0]
        self.assertIn('logcat', tracking['phone_routes'][0])
        self.assertIn('review_check', self.plan(row(Mode='MANUAL'))['held'][0]['phone_routes'][-1])
        backend = self.plan(row(Mode='BE', **{'Expected result': 'The server job resets the flag'}))['held'][0]
        self.assertNotIn('try_on_phone', backend)

    def test_tbd_and_pending_contract_are_held(self):
        for overrides in ({'Expected result': 'Expected: TBD — needs PO/dev confirmation'}, {'Trace': 'AC1 pending contract'}):
            self.assertEqual(len(self.plan(row(**overrides))['held']), 1)

    def test_bad_rows_are_rejected(self):
        for overrides in ({'ID': 'CASE-1'}, {'ID': 'TC-0000-01'}, {'Mode': 'AUTO'}, {'Priority': 'High'}, {'Steps': ''}, {'Expected result': ' '}):
            self.assertEqual(len(self.plan(row(**overrides))['rejected']), 1, overrides)

    def test_duplicate_ids_are_rejected_both_times(self):
        self.assertEqual(len(self.plan(row(), row())['rejected']), 2)


class StandardTest(unittest.TestCase):
    def test_discovery_publishes_the_standard(self):
        template = get_test_case_template()['generated_cases']
        self.assertEqual(template['tool'], 'import_generated_test_cases')
        self.assertEqual(template['columns'], list(si.COLUMNS))
        self.assertIn('import_generated_test_cases', mcp.instructions)
        self.assertIn('import_generated_test_cases', {tool.name for tool in mcp._tool_manager.list_tools()})

    def test_hand_mapped_skill_case_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'import_generated_test_cases'):
            _normalize_case_item({'request_id': 'r', 'case': {'title': 'TC-6819-01 Member opens My plans', 'preconditions': 'Member'}})

    def test_imported_case_and_its_later_edits_pass(self):
        case = convert()['definition']
        _normalize_case_item({'request_id': 'r', 'case': case})
        _normalize_case_item({'request_id': 'r', 'case': {**case, 'steps': 'edited after exploration'}})

    def test_other_titles_are_unaffected(self):
        for title in ('Login reaches account settings', 'TC review of plans', 'TC-login smoke'):
            _normalize_case_item({'request_id': 'r', 'case': {'title': title, 'preconditions': ''}})


class ItemsTest(unittest.TestCase):
    workspace = '0a5fd19c-032d-42bd-952a-dad99d7107dd'

    def test_new_case_has_stable_request_id(self):
        first, _ = si.build_items(self.workspace, [convert()], {}, None)
        second, _ = si.build_items(self.workspace, [convert()], {}, None)
        self.assertEqual(first[0]['request_id'], second[0]['request_id'])
        self.assertNotIn('id', first[0])
        self.assertEqual(first[0]['case']['workspace_id'], self.workspace)

    def test_changed_row_gets_new_request_id(self):
        first, _ = si.build_items(self.workspace, [convert()], {}, None)
        second, _ = si.build_items(self.workspace, [convert(Title='Changed')], {}, None)
        self.assertNotEqual(first[0]['request_id'], second[0]['request_id'])

    def test_unchanged_row_writes_nothing_and_keeps_edits(self):
        entry = convert()
        saved = {'revision': 4, 'steps': 'edited after exploration', 'preconditions': entry['definition']['preconditions']}
        items, unchanged = si.build_items(self.workspace, [entry], {'TC-6819-01': {'id': 'case-1'}}, lambda _: saved)
        self.assertEqual(items, [])
        self.assertEqual(unchanged[0]['id'], 'case-1')

    def test_changed_row_updates_and_keeps_what_csv_cannot_express(self):
        saved = {'revision': 4, 'preconditions': convert()['definition']['preconditions'], 'starting_conditions': {'login_state': 'signed_in'}, 'sandbox': None, 'execution': {'schema_version': 2}}
        items, _ = si.build_items(self.workspace, [convert(Title='Changed')], {'TC-6819-01': {'id': 'case-1'}}, lambda _: saved)
        self.assertEqual((items[0]['id'], items[0]['expected_revision']), ('case-1', 4))
        self.assertEqual(items[0]['case']['starting_conditions'], {'login_state': 'signed_in'})
        self.assertEqual(items[0]['case']['execution'], {'schema_version': 2})
        self.assertNotIn('sandbox', items[0]['case'])

    def test_changed_row_keeps_explored_steps_and_checkpoints(self):
        first = convert()['definition']
        explored = first['preconditions'].replace(si.SPEC_STEPS, 'Steps: explored in run 20261216-1')
        saved = {'revision': 6, 'title': first['title'], 'preconditions': explored, 'steps': '1. Tap Change next to Personality.', 'expected': first['expected'],
                 'checkpoints': [{'id': 'chips', 'expected': '3 of 3', 'scope': 'final', 'required': True, 'method': 'text_present'}], 'execution': {'schema_version': 2, 'actions': [{'id': 'case_1'}]}}
        items, _ = si.build_items(self.workspace, [convert(Title='Changed')], {'TC-6819-01': {'id': 'case-1'}}, lambda _: saved)
        case = items[0]['case']
        self.assertEqual(case['steps'], saved['steps'])
        self.assertEqual(case['checkpoints'], saved['checkpoints'])
        self.assertEqual(case['execution'], saved['execution'])
        self.assertIn('Steps: explored in run 20261216-1', case['preconditions'])
        self.assertNotIn(si.SPEC_STEPS, case['preconditions'])
        self.assertEqual(items[0]['explored_kept'], ['title'])

    def test_batches_respect_item_and_size_limits(self):
        self.assertEqual([len(group) for group in si.batches([{'a': 1}] * 101)], [100, 1])
        self.assertEqual(len(si.batches([{'a': 'x' * 600}] * 2, max_chars=1000)), 2)
        self.assertEqual(si.batches([]), [])



class DraftBlockTests(unittest.TestCase):
    def test_a_tap_on_one_of_identical_rows_is_drafted_with_its_position(self):
        trace = [{'step': 1, 'operation': 'TAP', 'label': 'Mio', 'twins': 3, 'nth': 1, 'resource_id': '', 'foreground': 'com.example'}]
        draft = si.draft_path(trace, 'com.example', [])
        self.assertEqual(draft['execution']['actions'][0]['selector'], {'text': 'Mio', 'nth': 1})
        self.assertTrue(any('match 1 of 3' in note for note in draft['review']))

    def test_a_block_replayed_again_by_the_next_blocks_chain_is_drafted_once(self):
        record = lambda name: {'action_id': name, 'package': 'com.example', 'block': name, 'params': {}}
        trace = [{'step': 1, 'operation': 'BLOCK', 'label': 'open_inbox', 'status': 'Passed', 'blocks': [record('open_inbox')]},
                 {'step': 2, 'operation': 'BLOCK', 'label': 'open_chat', 'status': 'Passed', 'blocks': [record('open_inbox'), record('open_chat')]}]
        actions = si.draft_path(trace, 'com.example', [])['execution']['actions']
        self.assertEqual([a['block'] for a in actions], ['open_inbox', 'open_chat'])

if __name__ == '__main__':
    unittest.main()


class QuotedNumberTest(unittest.TestCase):
    def test_number_inside_quoted_copy_is_not_an_item(self):
        items = si.numbered_items('1. 3 chips are selected. 2. "That\'s 3. Tap one to swap it out." shows. 3. The custom chip is added.')
        self.assertEqual(items, ['3 chips are selected.', '"That\'s 3. Tap one to swap it out." shows.', 'The custom chip is added.'])


class NumberedExpectedTest(unittest.TestCase):
    """CA-5567's cases.csv wrote Expected result as a numbered list; it once became one unjudgeable checkpoint."""

    def test_numbered_expected_result_gets_one_checkpoint_per_item(self):
        checkpoints = si.build_checkpoints('1. Step 2 opens.\n2. 4 previews show in Chibi look.\n3. My Companion is selected. Partner is not shown.')
        self.assertEqual([(c['expected'], c['scope']) for c in checkpoints], [
            ('Step 2 opens.', 'during_run'), ('4 previews show in Chibi look.', 'during_run'),
            ('My Companion is selected. Partner is not shown.', 'final')])
        inline = si.build_checkpoints('1. Create her face is disabled. 2. It is still disabled. 3. Create her face is enabled.')
        self.assertEqual(len(inline), 3)

    def test_a_number_inside_a_sentence_does_not_start_a_step(self):
        self.assertEqual(si.split_steps('1. Go back to step 2. 2. Pick Chibi. 3. Go forward to step 3.'),
                         '1. Go back to step 2.\n2. Pick Chibi.\n3. Go forward to step 3.')

    def test_case_warnings_name_what_ends_runs_inconclusive(self):
        bundled = {'checkpoints': [{'id': 'expected_1', 'method': 'classification', 'expected': '1. A opens.\n2. B shows.'}],
                   'steps': '1. Type the description in the box.\n2. Tap Refine.', 'preconditions': f'The user is on Look.\n\n{si.SPEC_STEPS}',
                   'execution': {'actions': [{'id': 'step1', 'operation': 'USE_BLOCK'}]}}
        self.assertEqual(si.case_warnings(bundled), ['bundled_checkpoint', 'unexplored', 'no_text_to_type'])
        explored = {'steps': '1. Type 299 characters. 2. Tap Upload a photo.', 'execution': {'actions': [{'id': 'case_1', 'operation': 'TYPE_TEXT'}]}}
        self.assertEqual(si.case_warnings(explored), [])
        ready = {'checkpoints': [{'id': 'a', 'method': 'text_present', 'expected': 'Step 2 of 3'}],
                 'steps': '1. Type "silver hair".', 'preconditions': 'Steps: explored in run 1',
                 'execution': {'actions': [{'id': 'case_1', 'operation': 'TAP'}]}}
        self.assertEqual(si.case_warnings(ready), [])
        self.assertIn('counted_text', si.case_warnings({'steps': '1. Type 299 characters.', 'preconditions': 'Test data: a to z'}))
        self.assertIn('other_app', si.case_warnings({'steps': '1. Tap Upload a photo and pick one.'}))
        grouped = si.group_case_warnings([{**bundled, 'title': 'A'}, {**bundled, 'title': 'B'}])
        self.assertEqual(grouped[0]['warning'], 'bundled_checkpoint')
        self.assertEqual(grouped[0]['titles'], ['A', 'B'])

    def test_import_reports_case_warnings_but_not_unexplored(self):
        plan = si.plan_import([row(**{'Expected result': '1. A opens.\n2. B shows.', 'Steps': '1. Type 299 characters 2. Tap Next'})], 'Android', 'com.example', 'Proj')
        warnings = plan['ready'][0]['warnings']
        self.assertIn(si.CASE_WARNINGS['counted_text'], warnings)
        self.assertNotIn(si.CASE_WARNINGS['unexplored'], warnings)
        self.assertEqual(len(plan['ready'][0]['definition']['checkpoints']), 2)


QC_TABLE = '''# Test Cases: Create avatar styles

Jira: CA-5567 (sub-tasks: CA-5749)

| # | Test Case | Pre-condition | Steps | Expected | Test Data | Priority |
|---|---|---|---|---|---|---|
| **Module: Style Picker (REQ-02)** | | | | | | |
| STY-03 | One style selected at a time | The user is on step 2 Look. Realistic is selected. | 1. Tap Anime.<br>2. Tap Chibi. | 1. Anime is selected.<br>2. Only Chibi is selected. | None | High |
| **Module: Tracking (REQ-12)** | | | | | | |
| TRK-01 | Style picked event | The user is on step 2 Look. | 1. Tap Anime. | 1. The event fires once. | None | Medium |
| **Module: Entry Points (REQ-14)** | | | | | | |
| ENT-06 | Start from the What's new card | A What's new card is set in CMS. | 1. Tap the card button. | 1. Step 1 of 3 opens. | Name: Mio | Critical |
'''


class QcMarkdownTest(unittest.TestCase):
    """The QC team's rbt_manual_testing table read as import rows (synthetic table modelled on theirs)."""

    def test_table_becomes_rows_in_the_csv_shape(self):
        self.assertTrue(si.is_qc_markdown(QC_TABLE))
        rows = si.parse_qc_markdown(QC_TABLE, 'tc_ca5567_create_avatar_styles_20261204.md')
        self.assertEqual([row['ID'] for row in rows], ['TC-5567-STY-03', 'TC-5567-TRK-01', 'TC-5567-ENT-06'])
        first = rows[0]
        self.assertEqual((first['Story'], first['Priority'], first['Mode'], first['Trace']), ('CA-5567', 'P1', 'LIVE', 'Style Picker (REQ-02)'))
        self.assertEqual(first['Steps'], '1. Tap Anime.\n2. Tap Chibi.')
        self.assertEqual(first['Preconditions'], 'The user is on step 2 Look. Realistic is selected.')
        self.assertEqual(rows[2]['Preconditions'], "A What's new card is set in CMS. Test data: Name: Mio")

    def test_paired_expected_gives_a_checkpoint_per_step_and_tracking_is_held(self):
        plan = si.plan_import(si.parse_qc_markdown(QC_TABLE, ''), 'Android', 'com.example.app', 'P')
        self.assertEqual([entry['tc_id'] for entry in plan['held']], ['TC-5567-TRK-01'])
        # A CMS setting in the preconditions is setup for an app case, not a CMS case.
        ready = {entry['tc_id']: entry['definition'] for entry in plan['ready']}
        self.assertEqual([(c['expected'], c['scope']) for c in ready['TC-5567-STY-03']['checkpoints']], [('Anime is selected.', 'during_run'), ('Only Chibi is selected.', 'final')])
        self.assertIn('TC-5567-ENT-06', ready)
        self.assertEqual(si.tc_id_of(ready['TC-5567-STY-03']['title']), 'TC-5567-STY-03')

    def test_ticket_comes_from_the_file_name_without_a_jira_line(self):
        rows = si.parse_qc_markdown(QC_TABLE.replace('Jira: CA-5567 (sub-tasks: CA-5749)', ''), 'tc_ca5567_x_20261204.md')
        self.assertEqual(rows[0]['ID'], 'TC-5567-STY-03')
        with self.assertRaisesRegex(ValueError, 'Cannot tell the ticket'):
            si.parse_qc_markdown(QC_TABLE.replace('Jira: CA-5567 (sub-tasks: CA-5749)', ''), 'cases.md')


class QcCsvAndSheetTest(unittest.TestCase):
    """The QC table as CSV or a Google Sheet (synthetic data; the network is mocked)."""

    CSV = ('Create avatar styles,,,,,,\n'
           'Jira: CA-5567,,,,,,\n'
           '#,Test Case,Pre-condition,Steps,Expected,Test Data,Priority\n'
           'Module: Style Picker (REQ-02),,,,,,\n'
           'STY-03,One style selected at a time,The user is on step 2 Look. Realistic is selected.,"1. Tap Anime.\n2. Tap Chibi.","1. Anime is selected.\n2. Only Chibi is selected.",None,High\n'
           '**Module: Tracking (REQ-12)**,,,,,,\n'
           'TRK-01,Style picked event,The user is on step 2 Look.,1. Tap Anime.,1. The event fires once.,None,Medium\n')

    def test_csv_matches_the_markdown_reading(self):
        from_csv = si.read_rows(self.CSV)
        from_md = si.read_rows(QC_TABLE, 'tc_ca5567_x.md')
        self.assertEqual([row['ID'] for row in from_csv], ['TC-5567-STY-03', 'TC-5567-TRK-01'])
        self.assertEqual(from_csv[0], from_md[0])
        self.assertIn('_held', from_csv[1])

    def test_ticket_from_argument_or_name(self):
        body = self.CSV.replace('Jira: CA-5567,,,,,,\n', '')
        self.assertEqual(si.read_rows(body, 'TC CA5567 - Cases.csv')[0]['ID'], 'TC-5567-STY-03')
        self.assertEqual(si.read_rows(body, 'cases.csv', 'ca-5568')[0]['Story'], 'CA-5568')
        with self.assertRaisesRegex(ValueError, 'pass ticket'):
            si.read_rows(body, 'cases.csv')

    def test_generate_test_cases_csv_still_reads(self):
        text = ','.join(si.COLUMNS) + '\n' + ','.join(['TC-1-01', 'A', 'PROJ-1', 'P1', 'LIVE', '', '', '1. Tap A.', 'A shows.', '', '']) + '\n'
        self.assertEqual(si.read_rows(text)[0]['ID'], 'TC-1-01')

    def response(self, body, kind='text/csv', name='TC CA5567 - Sheet1.csv'):
        answer = unittest.mock.MagicMock()
        answer.read.return_value = body.encode()
        answer.headers = {'Content-Type': kind, 'Content-Disposition': f'attachment; filename="{name}"'}
        answer.__enter__.return_value = answer
        return answer

    def test_sheet_link_reads_the_linked_tab(self):
        url = 'https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/edit#gid=42'
        with unittest.mock.patch('urllib.request.urlopen', return_value=self.response(self.CSV)) as opened:
            text, title = si.fetch_sheet(url)
        self.assertTrue(opened.call_args[0][0].full_url.endswith('/export?format=csv&gid=42'))
        self.assertEqual((title, si.read_rows(text, title)[0]['ID']), ('TC CA5567 - Sheet1.csv', 'TC-5567-STY-03'))

    def test_private_or_foreign_links_are_refused_with_what_to_do(self):
        url = 'https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/edit'
        with unittest.mock.patch('urllib.request.urlopen', return_value=self.response('<html>Sign in</html>', 'text/html')):
            with self.assertRaisesRegex(ValueError, 'Anyone with the link'):
                si.fetch_sheet(url)
        with self.assertRaisesRegex(ValueError, 'docs.google.com'):
            si.fetch_sheet('https://example.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345')
