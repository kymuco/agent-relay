"""A semantic successor is a proposal, never an execution grant."""
import json
import unittest
from native_goal_assessment import parse_report, report_record, prompt_for

BINDING = dict(event_id='a'*32, commit_sha='b'*40,
               repository='owner/demo', branch='agentrelay/bot-5/'+'c'*32)

def response(state='not_satisfied', decision='continue'):
    return dict(event_id=BINDING['event_id'],commit_sha=BINDING['commit_sha'],
                goal_state=state,reason='The original acceptance criterion is unmet.',
                next_step=dict(decision=decision,description='Investigate failing boundary case.',
                               success_condition='Identify why the original test fails.'))

class SemanticSuccessorTests(unittest.TestCase):
    def test_continue_is_semantic_not_authority(self):
        report=parse_report(json.dumps(response()),BINDING,propose=True)
        self.assertEqual(report['next_step'],response()['next_step'])
        self.assertEqual(report['provenance'],'developer_reported_only')
        self.assertEqual(report_record(report,BINDING),report)
        self.assertNotIn('execution_authorized',report)

    def test_finish_wait_and_owner_are_distinct(self):
        for state,decision in (('satisfied','finish'),('uncertain','wait'),
                               ('not_satisfied','ask_owner'),('uncertain','continue')):
            obj=response(state,decision)
            if decision=='finish':
                obj['next_step'].update(description='',success_condition='')
            self.assertEqual(parse_report(json.dumps(obj),BINDING,propose=True)['next_step'],obj['next_step'])

    def test_contradictory_or_incomplete_proposals_rejected(self):
        for state,decision in (('satisfied','continue'),('uncertain','finish'),
                               ('not_satisfied','finish'),('uncertain','dispatch')):
            with self.subTest(state=state,decision=decision):
                self.assertIsNone(parse_report(json.dumps(response(state,decision)),BINDING,propose=True))
        for changes in ({'description':''},{'success_condition':''},{'description':'x'*2001},
                        {'description':'bad\x00text'},{'authority':True},{'command':'merge'}):
            obj=response()
            obj['next_step'].update(changes)
            self.assertIsNone(parse_report(json.dumps(obj),BINDING,propose=True))

    def test_legacy_compatible_but_no_silent_downgrade(self):
        legacy=response()
        del legacy['next_step']
        old=parse_report(json.dumps(legacy),BINDING)
        self.assertIsNotNone(old)
        self.assertEqual(report_record(old,BINDING),old)
        self.assertIsNone(parse_report(json.dumps(legacy),BINDING,propose=True))
        self.assertIsNone(parse_report(json.dumps(response()),BINDING))

    def test_prompt_preserves_original_goal_and_forbids_execution(self):
        claim=dict(binding=BINDING,context={'request':'Fix only the parser.'},
                   ci={'status':'failed'})
        snap=dict(result={'developer_summary':'Parser changed.'},pending_count=0)
        prompt=prompt_for(claim,snap,propose=True)
        self.assertIn('Fix only the parser.',prompt)
        self.assertIn('Do not call tools',prompt)
        self.assertIn('next_step',prompt)
        self.assertIn('not authorization',prompt)
        self.assertNotIn('next_step',prompt_for(claim,snap))

    def test_binding_and_extra_authority_rejected(self):
        for change in ({'commit_sha':'f'*40},{'event_id':'f'*32},
                       {'execution_authorized':True}):
            self.assertIsNone(parse_report(json.dumps(dict(response(),**change)),BINDING,propose=True))
