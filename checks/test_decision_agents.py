"""Jev and LLM decision agents share options and validation. Synthetic screens; no model is called."""
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from scout_mobile.devices.device import AndroidDevice, Element
from scout_mobile.engine import PipelineError, build_pipeline
from scout_mobile.engine.nodes.decide import JevDecision, LLMDecision
from scout_mobile.judge.model import ModelError, choose_llm, decision_options

NEXT=Element('1','button','Next','','Button','',(10,10,200,60),('TAP',),False)
NAME=Element('2','textbox','Name','','EditText','',(10,70,200,120),('TYPE_TEXT',),False)
ENV={'TEXT_MODEL_API_KEY':'test-key','TEXT_MODEL_BASE_URL':'https://llm.invalid/v1','TEXT_MODEL':'test-chat'}


def reply(answer):
    return {'model':'test-chat','choices':[{'message':{'content':json.dumps(answer)}}],'usage':{'total_tokens':42}}


class LLMDecisionTests(unittest.TestCase):
    def call(self,answer):
        with patch.dict(os.environ,ENV),patch('scout_mobile.judge.model.post_json',return_value=reply(answer)) as post:
            return choose_llm([NEXT,NAME],'Welcome · Next','Continue',[]),post

    def test_valid_choice_has_the_jev_decision_shape(self):
        decision,post=self.call({'operation':'TAP','target':1,'confidence':0.8})
        self.assertEqual((decision['operation'],decision['target'],decision['confidence']),('TAP','1',0.8))
        self.assertEqual(decision['model'],'test-chat')
        self.assertEqual(decision['jev']['agent'],'llm')
        self.assertEqual(post.call_args.args[0],'https://llm.invalid/v1/chat/completions')

    def test_llm_sees_the_same_operations_and_targets_as_jev(self):
        _,post=self.call({'operation':'DONE','target':None,'confidence':0.9})
        prompt=json.loads(post.call_args.args[2]['messages'][1]['content'])
        operations,targets,_,_=decision_options([NEXT,NAME],'Welcome · Next','Continue',[])
        self.assertEqual(prompt['operations'],operations)
        self.assertEqual(set(prompt['tap_targets']),set(targets['TAP']))
        self.assertEqual(set(prompt['type_text_targets']),set(targets['TYPE_TEXT']))

    def test_non_target_operations_drop_any_target(self):
        decision,_=self.call({'operation':'SWIPE_UP','target':'1','confidence':0.5})
        self.assertIsNone(decision['target'])

    def test_invalid_choices_are_rejected_without_acting(self):
        for answer in ({'operation':'PURCHASE','target':None,'confidence':1},
                       {'operation':'TAP','target':'9','confidence':1},
                       {'operation':'TAP','target':'2','confidence':1},  # field, not a tap target
                       {'operation':'TAP','target':'1','confidence':3}):
            with self.subTest(answer=answer),self.assertRaises(ModelError):self.call(answer)
        with patch.dict(os.environ,ENV),patch('scout_mobile.judge.model.post_json',return_value={'choices':[{'message':{'content':'not json'}}]}):
            with self.assertRaises(ModelError):choose_llm([NEXT],'Next','Continue',[])

    def test_missing_key_fails_closed(self):
        with patch.dict(os.environ,{'TEXT_MODEL_API_KEY':''}),patch('scout_mobile.judge.model.getenv',side_effect=lambda name,default=None:'' if name=='TEXT_MODEL_API_KEY' else default):
            with self.assertRaises(ModelError):choose_llm([NEXT],'Next','Continue',[])


class DecisionAgentSelectionTests(unittest.TestCase):
    def test_default_is_jev_and_llm_is_selectable(self):
        with patch.dict(os.environ,{'SCOUT_DECISION_AGENT':''}):
            self.assertIs(type(build_pipeline().get('decide')),JevDecision)
        with patch.dict(os.environ,{'SCOUT_DECISION_AGENT':'llm'}):
            self.assertIs(type(build_pipeline().get('decide')),LLMDecision)
        with patch.dict(os.environ,{'SCOUT_DECISION_AGENT':'other'}),self.assertRaises(PipelineError):
            build_pipeline()


class FilledFieldTests(unittest.TestCase):
    CAPTION=Element('1','textbox','<editable field>','','EditText','Blue #Twomi',(10,70,200,120),('TYPE_TEXT',),True)
    EDIT='Goal\nSteps:\nTap "Edit caption"\nType the new caption\nExpected:\nSaved'

    def offered(self,element,goal,history=()):
        return bool(decision_options([element],'Edit caption',goal,list(history))[1]['TYPE_TEXT'])

    def test_filled_field_is_offered_when_asked_to_edit(self):
        self.assertTrue(self.offered(self.CAPTION,self.EDIT))

    def test_empty_field_is_always_offered(self):
        self.assertTrue(self.offered(NAME,'Verify this screen'))

    def test_read_only_goals_do_not_offer_it(self):
        for goal in ('Verify this screen','Steps:\nTap "Edit caption"\nExpected:\nShown','Do not type or change anything. Read the screen','Read it\nExpected:\nUser can edit text'):
            self.assertFalse(self.offered(self.CAPTION,goal),goal)

    def test_not_offered_right_after_typing(self):
        self.assertFalse(self.offered(self.CAPTION,self.EDIT,[{'operation':'TYPE_TEXT'}]))
        self.assertTrue(self.offered(self.CAPTION,self.EDIT,[{'operation':'TAP'}]))

    def test_credentials_are_never_overwritten(self):
        for field in (Element('1','textbox','Email','','EditText','a@b.c',(0,0,9,9),('TYPE_TEXT',),True),Element('1','textbox','Secret','','EditText','x',(0,0,9,9),('TYPE_TEXT',),True,True)):
            self.assertFalse(self.offered(field,self.EDIT))

    def test_ios_is_unchanged(self):
        field=Element('1','textbox','Name','','XCUIElementTypeTextField','x',(0,0,9,9),('TYPE_TEXT',),False)
        self.assertTrue(self.offered(field,'Verify this screen'))


class ClearFieldTests(unittest.TestCase):
    def typed(self,value,typed='new',focused=True):
        device=AndroidDevice.__new__(AndroidDevice)
        calls=[]
        device.command=lambda *args,**kwargs:calls.append(args)
        field=Element('1','textbox','Caption','','EditText',value,(0,0,9,9),('TYPE_TEXT',),True,False,focused)
        device.observe=lambda:SimpleNamespace(elements=[SimpleNamespace(role='textbox',value=typed.strip())])
        with patch('scout_mobile.devices.device.time.sleep'):
            device.type_text(field,typed)
        return calls

    def test_empty_field_sends_no_deletes(self):
        self.assertEqual(self.typed(''),[('shell','input','text','new')])

    def test_deletes_both_ways_for_multi_line_text(self):
        calls=self.typed('one\ntwo')
        self.assertEqual(calls[0],('shell','input','keyevent','123'))
        self.assertEqual(calls[1].count('67'),11)
        self.assertEqual(calls[2].count('112'),11)

    def test_long_text_is_fully_deleted_in_batches(self):
        calls=self.typed('x'*5000)
        self.assertEqual(sum(call.count('67') for call in calls),5004)
        self.assertEqual(sum(call.count('112') for call in calls),5004)
        self.assertLessEqual(max(len(call) for call in calls),103)

    def test_trailing_spaces_settle_against_the_trimmed_value(self):
        self.assertEqual(self.typed('old',typed='new  ')[-1],('shell','input','text','new%s%s'))

    def test_shell_characters_are_quoted(self):
        calls=self.typed('',typed='$(id)')
        self.assertEqual(calls[-1],('shell','input','text',"'$(id)'"))


if __name__=='__main__':unittest.main()


class ComposeGoalTests(unittest.TestCase):
    """The run goal must carry the case's test data, which imported cases keep in their preconditions."""

    def goal(self, preconditions):
        from scout_mobile.engine.node import RunContext
        from scout_mobile.engine.nodes.setup import ComposeGoal
        case = {'goal': 'G', 'steps': '1. Type the description.', 'expected': 'E', 'preconditions': preconditions}
        agent = SimpleNamespace(config=SimpleNamespace(test_case=case), redact=lambda text: text, protocol=None, execution=None, history=[])
        ctx = RunContext(agent=agent)
        ComposeGoal().run(ctx)
        return ctx.goal

    def test_test_data_from_preconditions_is_in_the_goal_without_the_import_note(self):
        goal = self.goal('The user is on step 2. Test data: Description: Short brown hair.\n\n[generate-test-cases] ID: TC-1-01; Source: abc')
        self.assertIn('Test data: Description: Short brown hair.', goal)
        self.assertNotIn('[generate-test-cases]', goal)
        self.assertLess(goal.index('Short brown hair'), goal.index('Steps:'))

    def test_no_preconditions_keeps_the_old_shape(self):
        self.assertEqual(self.goal(''), 'G\nSteps:\n1. Type the description.\nExpected:\nE')
