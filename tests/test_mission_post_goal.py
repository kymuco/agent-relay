"""An expired mission can spend only its final explicitly authorized goal turn."""
import json
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from mission_goal_evaluation import build_contract,goal_prompt
from mission_goal_state import recovery_status
from mission_post_goal import evaluation_claim_live,CAPABILITIES
from mission_state import MissionStore
import test_mission_goal_state as fixture


class PostGoalTests(unittest.TestCase):
    setUp=fixture.GoalStateTests.setUp
    arm=fixture.GoalStateTests.arm
    response=fixture.GoalStateTests.response

    def prepare(self,*,expired=True,new_evidence=True):
        self.assertTrue(self.arm())
        a=self.store.claim_goal_evaluation(self.policy)
        self.assertTrue(self.store.finish_goal_evaluation(a["mission_id"],a["goal_evaluation"]["request"],
            self.policy,text=self.response(a)))
        prior=self.store.latest(self.policy)
        self.now=prior["expires_at"]+1 if expired else int(self.store.clock())
        self.store.clock=lambda:self.now
        if new_evidence:
            sha=prior["integration"]["head_sha"]
            source=dict(request=dict(commit_sha=sha),observation_sha256="a"*64,
                observation=dict(files=[dict(path="engine.py",content="def f(): return 1")]))
            test=dict(request=dict(commit_sha=sha,original_execution_sha256="b"*64),
                observation_sha256="c"*64,observation=dict(execution=dict(status="passed",tests_run=1)))
            scope=dict(request=dict(checkpoint=dict(commit_sha=sha,reference_paths=["engine.py"],
                reference_kind="required_artifact_paths_not_original_allowlist",budget_limits={},
                task_budget_used={}),authority=dict(used_decisions_at_claim=prior["used_decisions"])),
                observation_sha256="d"*64,observation=dict(changed_paths=["engine.py"]))
            for module,value,alias in (("mission_source_evidence",source,"source_bundle"),
                ("mission_test_evidence",test,"test_bundle"),("mission_scope_evidence",scope,"scope_bundle")):
                # Mock only the validated bundle retrieval boundaries. Exercise
                # real contract construction, goal checkpoint, storage and parser.
                for name in (module+".current_bundle","mission_post_goal."+alias):
                    p=patch(name,return_value=value)
                    p.start()
                    self.addCleanup(p.stop)
        return self.store.latest(self.policy)

    def claim(self,*,message=99401,owner=None,policy=None,denial=None):
        return self.store.claim_post_goal(self.m["mission_id"],
            owner_user_id=self.m["owner_user_id"] if owner is None else owner,
            message_id=message,policy=self.policy if policy is None else policy,denial=denial)

    def raw(self):
        with closing(self.store.journal._connect()) as db:
            return db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                (self.m["mission_id"],)).fetchone()

    def test_post_goal_archives_prior_debits_once_and_never_reactivates(self):
        before=self.prepare()
        original=self.raw()
        self.assertEqual(before["status"],"expired")
        self.assertIsNone(self.claim(owner=-1))
        self.assertIsNone(self.claim(policy=replace(self.policy,generation=self.policy.generation+1)))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        m=self.claim()
        self.assertIsNotNone(m)
        a=m["goal_evaluation"]
        req=a["request"]
        self.assertEqual(a["state"],"claimed")
        self.assertEqual(req["post_goal_authority"]["capabilities"],CAPABILITIES)
        self.assertEqual(m["used_decisions"],before["used_decisions"]+1)
        self.assertEqual(m["goal_evaluation_used_decisions"],2)
        self.assertEqual(m["goal_evaluation_history"][0]["evaluation"],before["goal_evaluation"]["evaluation"])
        self.assertEqual(req["contract_sha256"],build_contract(before)["contract_sha256"])
        self.assertNotEqual(req["contract_sha256"],before["goal_evaluation"]["request"]["contract_sha256"])
        self.assertIn("F01",goal_prompt(m))
        self.assertIn("V01",goal_prompt(m))
        self.assertIn("Q01",goal_prompt(m))
        self.assertTrue(evaluation_claim_live(m,req,self.policy,self.now))
        self.assertIsNone(self.claim(message=99402))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],req,self.policy,text=self.response(m)))
        after=self.store.latest(self.policy)
        self.assertEqual(after["goal_evaluation"]["state"],"observed")
        self.assertEqual(after["goal_evaluation"]["evaluation"]["counts"]["unknown"],len(m["criteria"]))
        self.assertEqual(self.raw(),original)
        for k in ("task_ledger","used_tasks","used_worker_turns","integration"):
            self.assertEqual(before[k],after[k])
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"grant_not_live")
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="manual",
            mission_id=m["mission_id"],owner_user_id=m["owner_user_id"],message_id=99403))
        self.assertIn("post_goal_attempt_terminal_owner_review",recovery_status(after,self.policy))
        self.assertFalse(self.store.finish_goal_evaluation(m["mission_id"],req,self.policy,text=self.response(m)))
        reopened=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(reopened.latest(self.policy)["goal_evaluation"],after["goal_evaluation"])

    def test_missing_evidence_denied_without_debit(self):
        before=self.prepare(new_evidence=False)
        denial=[]
        self.assertIsNone(self.claim(denial=denial))
        self.assertEqual(denial,["source_test_scope_evidence_required"])
        self.assertEqual(self.store.latest(self.policy),before)

    def test_active_mission_does_not_use_post_expiry_lane(self):
        before=self.prepare(expired=False)
        self.assertIsNone(self.claim())
        self.assertEqual(self.store.latest(self.policy)["goal_evaluation"],before["goal_evaluation"])

    def test_post_goal_deadline_discards_late_assessment(self):
        self.prepare()
        m=self.claim()
        self.assertIsNotNone(m)
        req=m["goal_evaluation"]["request"]
        self.now=req["post_goal_authority"]["deadline"]
        self.assertFalse(evaluation_claim_live(self.store.latest(self.policy),req,self.policy,self.now))
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],req,self.policy,text=self.response(m)))
        self.assertEqual(self.store.latest(self.policy)["goal_evaluation"]["state"],"discarded")
        self.assertIsNone(self.claim(message=99402))

    def test_generation_fences_result(self):
        self.prepare()
        m=self.claim()
        req=m["goal_evaluation"]["request"]
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],req,p,text=self.response(m)))
        self.assertEqual(self.store.latest(p)["goal_evaluation"]["state"],"discarded")

    def test_restart_interrupts_without_replay(self):
        self.prepare()
        m=self.claim()
        self.assertIsNotNone(m)
        self.store.recover_goal_evaluation(enabled=True)
        self.assertEqual(self.store.latest(self.policy)["goal_evaluation"]["state"],"interrupted")
        self.assertIsNone(self.claim(message=99402))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
