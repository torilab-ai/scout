"""Synthetic checks for saved-path replay: stop reasons, the end check, hand-off to the decision agent, the healed-path
draft, strict replay and {unique} values. These do not claim on-device acceptance."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scout_mobile.runner.agent import Agent, RunConfig
from scout_mobile.devices.device import DeviceError
from scout_mobile.engine.nodes.setup import DeterministicExecution, handoff_notice
from scout_mobile.runner.execution_runtime import EndMismatch, ExecutionBlocked, ObservationIncomplete, PathNotReached, SelectorAmbiguous, SelectorMissing, stop_reason

from test_root_cause_verdicts import PKG, FakeDevice, parse

MENU = '<node class="Button" text="Settings" clickable="true" bounds="[0,0][200,100]"/>'
SHEET = '<node class="Text" text="Sheet title" bounds="[0,200][400,260]"/><node class="Button" text="Done" clickable="true" bounds="[0,300][200,400]"/>'
TAP_SETTINGS = {'id': 'open', 'operation': 'TAP', 'selector': {'text': 'Settings'}, 'wait_text': 'Sheet title'}
TAP_DONE = {'id': 'close', 'operation': 'TAP', 'selector': {'text': 'Done'}}
KEY = {'SCOUT_ANDROID_DRIVER': 'adb', 'TYPESAFE_API_KEY': 'synthetic', 'SCOUT_DECISION_AGENT': 'jev'}
NO_KEY = {'SCOUT_ANDROID_DRIVER': 'adb', 'TYPESAFE_API_KEY': '', 'SCOUT_DECISION_AGENT': 'jev'}


def make_agent(folder, actions, *screens, replay='heal', goal='Open the settings sheet and close it', checkpoints=None, capabilities=()):
    case = {'id': 'case', 'revision': 1, 'goal': goal, 'steps': '', 'expected': '',
            'execution': {'required_capabilities': list(capabilities), 'actions': [{'package': PKG, **a} for a in actions]}}
    if checkpoints:case['checkpoints'] = checkpoints
    agent = Agent(RunConfig(PKG, 'synthetic', case, Path(folder), replay=replay))
    agent.device = FakeDevice(*screens)
    agent.screenshot = lambda screen, index: None
    agent.assess_checkpoints = lambda screen, index: None
    return agent


class StopReasonTests(unittest.TestCase):
    def test_reasons_match_what_stopped_the_replay(self):
        self.assertEqual(stop_reason(SelectorMissing('x')), 'target_not_found')
        self.assertEqual(stop_reason(SelectorAmbiguous('x')), 'target_ambiguous')
        self.assertEqual(stop_reason(PathNotReached('x')), 'end_mismatch')
        self.assertEqual(stop_reason(EndMismatch('x')), 'end_mismatch')
        self.assertEqual(stop_reason(ExecutionBlocked('Action package does not match fresh foreground.')), 'wrong_context')
        self.assertEqual(stop_reason(ExecutionBlocked('Consequential control remains blocked (purchase): Buy')), 'guarded')
        self.assertEqual(stop_reason(DeviceError('lost response'), dispatching=True), 'action_uncertain')
        self.assertEqual(stop_reason(DeviceError('no device')), 'device_error')
        self.assertEqual(stop_reason(ObservationIncomplete('Stopped during deterministic observation.'), dispatching=True), 'stopped')

    def test_two_matching_controls_are_ambiguous_not_missing(self):
        twice = parse(MENU + MENU.replace('[0,0][200,100]', '[0,500][200,600]'))
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [TAP_SETTINGS], twice)
            with self.assertRaises(SelectorAmbiguous):agent.protocol.run()
            self.assertEqual(agent.protocol.replay['stop_reason'], 'target_ambiguous')
            self.assertEqual(agent.protocol.replay['mode'], 'stopped')


class HandOffTests(unittest.TestCase):
    def test_missing_control_hands_off_after_the_actions_that_replayed(self):
        menu, sheet = parse(MENU), parse(SHEET)
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            renamed = {**TAP_DONE, 'selector': {'text': 'Close'}}
            agent = make_agent(folder, [TAP_SETTINGS, renamed], menu, sheet)
            screen = agent.protocol.run()
            replay = agent.protocol.replay
            self.assertEqual((replay['mode'], replay['stop_reason'], replay['replayed'], replay['total']), ('handed_off', 'target_not_found', 1, 2))
            self.assertIn('Sheet title', screen.text)
            self.assertEqual(agent.device.calls, [('tap', 'Settings')])
            events = [e['event'] for e in json.loads((Path(folder) / 'execution-evidence.json').read_text())['events']]
            self.assertIn('replay_handed_off', events)

    def test_notice_lists_what_ran_and_forbids_redoing_it(self):
        menu, sheet = parse(MENU), parse(SHEET)
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, [TAP_SETTINGS, {**TAP_DONE, 'selector': {'text': 'Close'}}], menu, sheet)
            agent.protocol.run()
            notice = handoff_notice(agent)
            self.assertIn("1. TAP 'Settings'", notice)
            self.assertIn('Replay stopped (target_not_found) at action 2 of 2: TAP.', notice)
            self.assertIn('Do NOT redo', notice)

    def test_uncertain_action_warns_the_agent_to_check_first(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, [TAP_SETTINGS], parse(MENU))
            agent.device.tap = Mock(side_effect=DeviceError('lost response'))
            agent.protocol.run()
            self.assertEqual(agent.protocol.replay['stop_reason'], 'action_uncertain')
            self.assertIn('may have reached the app', handoff_notice(agent))

    def test_strict_replay_never_hands_off(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, [{**TAP_DONE, 'selector': {'text': 'Close'}}], parse(MENU), replay='strict')
            with self.assertRaises(SelectorMissing):agent.protocol.run()
            self.assertEqual(agent.protocol.replay['mode'], 'stopped')

    def test_no_decision_model_means_no_hand_off(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [{**TAP_DONE, 'selector': {'text': 'Close'}}], parse(MENU))
            with self.assertRaises(SelectorMissing):agent.protocol.run()

    def test_no_goal_means_no_hand_off(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, [{**TAP_DONE, 'selector': {'text': 'Close'}}], parse(MENU), goal='')
            with self.assertRaises(SelectorMissing):agent.protocol.run()

    def test_guards_and_missing_prerequisites_never_hand_off(self):
        buy = parse('<node class="Button" text="Buy now" clickable="true" bounds="[0,0][200,100]"/>')
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, [{'id': 'buy', 'operation': 'TAP', 'selector': {'text': 'Buy now'}}], buy)
            agent.config.allow_purchase = False
            with self.assertRaises(ExecutionBlocked):agent.protocol.run()
            self.assertEqual(agent.protocol.replay['stop_reason'], 'guarded')
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            require = {'id': 'need', 'operation': 'REQUIRE', 'require_text': 'Signed in', 'reason': 'Sign in first', 'timeout_ms': 100}
            agent = make_agent(folder, [require], parse(MENU))
            with self.assertRaises(ExecutionBlocked):agent.protocol.run()
            self.assertEqual(agent.protocol.replay['stop_reason'], 'prerequisite_missing')


class SkippedStepTests(unittest.TestCase):
    """A check nobody tested after a hand-off is Inconclusive; one whose step ran and did not show it stays Failed."""
    ROW = '<node class="Button" text="{0}" clickable="true" bounds="[0,0][200,100]"/><node class="Text" text="Style {0}" bounds="[0,200][400,260]"/>'

    def outcome(self, after, stop='end_mismatch', checks=None, tail=(), final='Realistic'):
        check = {'id': 'chibi', 'expected': 'Style Chibi', 'scope': 'during_run', 'required': True, 'method': 'text_present'}
        tap = lambda name: {'id': name.lower(), 'operation': 'TAP', 'selector': {'text': name}}
        actions = [tap('Anime'), tap('Chibi'), {**tap('Tip'), 'optional': True}, tap('Realistic'), *tail]
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, actions, parse(MENU), checkpoints=checks or [check], capabilities=['target_gestures'] if tail else [])
            del agent.assess_checkpoints
            agent.capture_checkpoint_investigation = lambda: None
            agent.history = [{'operation': 'TAP', 'action_id': 'anime', 'label': 'Anime'}]
            agent.protocol.replay.update(mode='handed_off', stop_reason=stop, stopped_at=1, action_id='anime', operation='TAP', handoff_index=1)
            if stop is None:agent.protocol.replay.update(mode='replayed')
            agent.history += [{'operation': 'TAP', 'label': entry} if isinstance(entry, str) else entry for entry in after]
            agent.assess_checkpoints(parse(self.ROW.format(final)), 9, True)
            return agent.checkpoint_outcome(), agent.checkpoint_verdicts, agent.reason_code(agent.checkpoint_outcome(), '')

    def test_a_skipped_step_is_inconclusive_and_named(self):
        outcome, verdicts, code = self.outcome(['Realistic'])
        self.assertEqual((outcome, verdicts['chibi']['verdict'], code), ('Inconclusive', 'not_reached', 'path_not_reached'))
        self.assertIn("did not perform TAP 'Chibi'", verdicts['chibi']['reason'])

    def test_a_step_that_ran_without_its_result_is_still_a_failure(self):
        self.assertEqual(self.outcome(['Chibi', 'Realistic'])[0], 'Failed')

    def test_a_full_replay_still_fails(self):
        self.assertEqual(self.outcome([], stop=None)[0], 'Failed')

    def test_a_failed_tap_or_wrong_order_does_not_count_as_performed(self):
        self.assertEqual(self.outcome([{'operation': 'TAP', 'label': 'Chibi', 'error': 'lost'}, 'Realistic'])[0], 'Inconclusive')
        self.assertEqual(self.outcome(['Realistic', 'Chibi'])[0], 'Inconclusive')

    def test_a_stopped_action_that_never_ran_must_be_performed(self):
        self.assertEqual(self.outcome(['Chibi', 'Realistic'], stop='target_not_found')[0], 'Inconclusive')
        self.assertEqual(self.outcome(['Anime', 'Chibi', 'Realistic'], stop='target_not_found')[0], 'Failed')

    def test_only_a_trailing_scroll_matters(self):
        swipe = {'id': 'scroll', 'operation': 'SWIPE', 'selector': {'text': 'Realistic'}, 'direction': 'up'}
        self.assertEqual(self.outcome(['Chibi', 'Realistic'], tail=[swipe])[0], 'Inconclusive')
        self.assertEqual(self.outcome(['Chibi', 'Realistic', {'operation': 'SWIPE_UP'}], tail=[swipe])[0], 'Failed')
        last = {'id': 'last', 'operation': 'TAP', 'selector': {'text': 'Next'}}
        self.assertEqual(self.outcome(['Chibi', 'Realistic', 'Next'], tail=[swipe, last])[0], 'Failed')

    def test_a_final_check_the_last_screen_contradicts_still_fails(self):
        final = {'id': 'end', 'expected': 'Style Realistic', 'scope': 'final', 'required': True, 'method': 'text_present'}
        self.assertEqual(self.outcome(['Realistic'], checks=[final], final='Anime')[0], 'Failed')


class EndCheckTests(unittest.TestCase):
    def test_expected_text_already_showing_and_nothing_changed_is_an_end_mismatch(self):
        both = parse(MENU + SHEET)
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [TAP_SETTINGS], both)
            with self.assertRaises(EndMismatch):agent.protocol.run()
            self.assertEqual(agent.protocol.replay['stop_reason'], 'end_mismatch')
            self.assertTrue(agent.history[-1]['wait_failed']['already_visible'])

    def test_expected_text_already_showing_is_fine_when_the_screen_changed(self):
        before, after = parse(MENU + SHEET), parse(SHEET)
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [TAP_SETTINGS], before, after)
            agent.protocol.run()
            self.assertEqual(agent.protocol.replay['mode'], 'replayed')

    def test_a_wait_that_never_comes_is_an_end_mismatch(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [{**TAP_SETTINGS, 'timeout_ms': 100}], parse(MENU))
            with self.assertRaises(PathNotReached):agent.protocol.run()
            self.assertEqual(agent.protocol.replay['stop_reason'], 'end_mismatch')


class StrictNodeTests(unittest.TestCase):
    def ctx(self, agent):
        finish = Mock(side_effect=lambda status, reason, *rest: (status, reason))
        return SimpleNamespace(agent=agent, screen=None, finish=finish)

    def test_strict_blocks_a_case_without_a_saved_path(self):
        agent = SimpleNamespace(config=SimpleNamespace(replay='strict'), execution=None, stop_code=None)
        status, reason = DeterministicExecution().run(self.ctx(agent))
        self.assertEqual((status, agent.stop_code), ('Blocked', 'no_saved_path'))
        self.assertIn('no saved typed path', reason)

    def test_strict_blocks_a_path_that_ends_with_the_model(self):
        agent = SimpleNamespace(config=SimpleNamespace(replay='strict'), execution={'finish': 'model'}, stop_code=None)
        status, _ = DeterministicExecution().run(self.ctx(agent))
        self.assertEqual((status, agent.stop_code), ('Blocked', 'model_finish'))

    def test_replay_mode_is_validated(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            with self.assertRaisesRegex(ValueError, 'heal or strict'):
                Agent(RunConfig(PKG, 'synthetic', {'execution': None}, Path(folder), replay='loose'))


class HealedPathTests(unittest.TestCase):
    def test_healed_path_keeps_replayed_actions_and_adds_the_agents_steps(self):
        menu, sheet = parse(MENU), parse(SHEET)
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, [TAP_SETTINGS, {**TAP_DONE, 'selector': {'text': 'Close'}}], menu, sheet)
            agent.protocol.run()
            # What the decision agent did after the hand-off, as the step loop records it.
            agent.history.append({'step': 5, 'operation': 'TAP', 'label': 'Done', 'resource_id': '', 'page_changed': True,
                                  'screen': {'text': 'Settings'}})
            healed = agent.healed_path()
            self.assertIsNone(healed.get('error'))
            actions = healed['execution']['actions']
            self.assertEqual([a['id'] for a in actions], ['open', 'healed_1'])
            self.assertEqual(actions[1]['selector']['text'], 'Done')
            self.assertEqual(healed['replaced_from'], 'close')

    def test_passed_healed_run_writes_the_draft_and_notes_the_hand_off(self):
        menu, sheet = parse(MENU), parse(SHEET)
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', KEY):
            agent = make_agent(folder, [TAP_SETTINGS, {**TAP_DONE, 'selector': {'text': 'Close'}}], menu, sheet)
            agent.protocol.run()
            agent.history.append({'step': 5, 'operation': 'TAP', 'label': 'Done', 'resource_id': '', 'page_changed': True, 'screen': {'text': 'Settings'}})
            agent.capture_device_info = lambda: {}
            agent.capture_app_logs = lambda: ''
            result = agent.write_result('Passed', 'Done.', menu)
            self.assertEqual(result['replay']['mode'], 'handed_off')
            self.assertIn('then the decision agent took over (target_not_found at close)', result['notes'])
            self.assertTrue((Path(folder) / 'healed-path.json').is_file())
            self.assertEqual(result['execution']['definition']['actions'][1]['selector']['text'], 'Close')

    def test_stopped_run_names_the_stop_in_its_notes(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [{**TAP_DONE, 'selector': {'text': 'Close'}}], parse(MENU))
            with self.assertRaises(SelectorMissing):agent.protocol.run()
            agent.capture_device_info = lambda: {}
            agent.capture_app_logs = lambda: ''
            result = agent.write_result('Blocked', 'Selector is missing.', parse(MENU))
            self.assertIn('Saved path stopped (target_not_found) at action 1 of 1 (close).', result['notes'])
            self.assertNotIn('healed_path', result['replay'])


class UniqueValueTests(unittest.TestCase):
    def test_unique_is_one_value_per_run_in_typed_text_waits_and_checkpoints(self):
        field = parse('<node class="android.widget.EditText" text="" clickable="true" bounds="[0,0][400,100]"/>')
        typed = parse('<node class="android.widget.EditText" text="Note {u}" clickable="true" bounds="[0,0][400,100]"/>')
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            checkpoints = [{'id': 'saved', 'expected': 'Note {unique}', 'scope': 'final', 'required': True, 'method': 'text_present'}]
            agent = make_agent(folder, [{'id': 'type', 'operation': 'TYPE_TEXT', 'selector': {'class_name': 'android.widget.EditText'}, 'text': 'Note {unique}'}],
                               field, capabilities=('text_entry',), checkpoints=checkpoints)
            value = agent.unique_value
            agent.device.screens = [field, typed.__class__(**{**typed.__dict__, 'xml': typed.xml.replace('{u}', value), 'text': typed.text.replace('{u}', value)})]
            agent.device.calls = []
            agent.protocol.run()
            self.assertIn(('type', '', f'Note {value}'), agent.device.calls)
            self.assertEqual(agent.checkpoints[0]['expected'], f'Note {value}')
            self.assertEqual(agent.execution_template['actions'][0]['text'], 'Note {unique}')
            self.assertEqual(agent.replay_summary()['unique_value'], value)


class FieldLimitTests(unittest.TestCase):
    def test_a_field_that_keeps_only_its_limit_counts_as_typed(self):
        field = parse('<node class="android.widget.EditText" text="" clickable="true" bounds="[0,0][400,100]"/>')
        cut = parse('<node class="android.widget.EditText" text="abcde" clickable="true" bounds="[0,0][400,100]"/>')
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [{'id': 'type', 'operation': 'TYPE_TEXT', 'selector': {'class_name': 'android.widget.EditText'}, 'text': 'abcdefgh'}],
                               field, capabilities=('text_entry',))
            agent.device.screens = [field, cut]
            agent.device.calls = []
            agent.device.last_text_entry = {'clear': 'appium', 'kept_characters': 5, 'typed_characters': 8}
            agent.protocol.run()
            self.assertIn(('type', '', 'abcdefgh'), agent.device.calls)

    def test_a_shorter_value_without_a_recorded_limit_is_still_refused(self):
        field = parse('<node class="android.widget.EditText" text="" clickable="true" bounds="[0,0][400,100]"/>')
        cut = parse('<node class="android.widget.EditText" text="abcde" clickable="true" bounds="[0,0][400,100]"/>')
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', NO_KEY):
            agent = make_agent(folder, [{'id': 'type', 'operation': 'TYPE_TEXT', 'selector': {'class_name': 'android.widget.EditText'}, 'text': 'abcdefgh'}],
                               field, capabilities=('text_entry',))
            agent.device.screens = [field, cut]
            agent.device.last_text_entry = {'clear': 'appium'}
            with self.assertRaisesRegex(Exception, 'does not hold exactly'):
                agent.protocol.run()


if __name__ == '__main__':
    unittest.main()
