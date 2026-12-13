import unittest
from unittest.mock import Mock
from native_successor import run_repair
from github_work import DeveloperReport

SHA='a'*40
NEW='b'*40
BINDING=dict(repository='owner/demo',branch='agentrelay/bot-5/'+'c'*32,commit_sha=SHA)
def ci(sha,status):
    return dict(commit_sha=sha,status=status,run_count=1,run_ids=[42],
                observed_at='2026-12-13T08:00:00+00:00')

class RepairExecutionTests(unittest.TestCase):
    def run_case(self, *, fresh='failed', head=True, parents=None, plan='cloud',
                 returned='ready', permitted=lambda:True, tree='e'*40):
        check=Mock(return_value=head)
        identity=Mock(side_effect=lambda sha:dict(sha=sha,tree='d'*40 if sha==SHA else tree,
                       parents=[] if sha==SHA else [SHA] if parents is None else parents))
        observe=Mock(side_effect=lambda sha:ci(sha,fresh if sha==SHA else 'pending'))
        result=DeveloperReport(returned,BINDING['repository'],
            BINDING['branch'] if returned!='blocked' else '',
            NEW if returned=='ready' else SHA if returned=='unchanged' else '',
            'fixture result', verification=dict(route=plan,reason='CI') if returned=='ready' else None)
        send=Mock(return_value=result)
        outcome=run_repair(BINDING,check_head=check,identity=identity,
                           observe=observe,send=send,permitted=permitted)
        return outcome,send,check,observe

    def test_one_commit_and_new_ci_observation(self):
        value,send,check,observe=self.run_case()
        self.assertEqual(value,dict(status='verified_commit',commit_sha=NEW,ci=ci(NEW,'pending')))
        send.assert_called_once_with(ci(SHA,'failed'))
        self.assertEqual([c.args for c in check.call_args_list],[(SHA,),(NEW,)])
        self.assertEqual([c.args for c in observe.call_args_list],[(SHA,),(NEW,)])

    def test_stale_failure_or_head_prevents_dispatch(self):
        for options in (dict(fresh='passed'),dict(fresh='pending'),dict(head=False),
                        dict(permitted=lambda:False)):
            value,send,_,_=self.run_case(**options)
            self.assertEqual(value['status'],'not_dispatched')
            send.assert_not_called()

    def test_wrong_parent_unchanged_tree_or_weakened_plan_never_verified(self):
        for options in (dict(parents=['f'*40]),dict(tree='d'*40),dict(plan='none')):
            value,send,_,observe=self.run_case(**options)
            self.assertEqual(value,dict(status='unverified',commit_sha=NEW,ci=None))
            send.assert_called_once()
            self.assertEqual(observe.call_count,1)

    def test_unchanged_and_blocked_reconcile_original_head(self):
        for status in ('unchanged','blocked'):
            value,send,check,observe=self.run_case(returned=status)
            self.assertEqual(value,dict(status='no_change',commit_sha=SHA,ci=None))
            self.assertEqual(check.call_count,2)
            self.assertEqual(observe.call_count,1)
