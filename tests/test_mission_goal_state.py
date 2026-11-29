import json
import unittest
from dataclasses import replace
from mission_goal_evaluation import build_contract, evaluation_status, goal_prompt
from mission_regression import compare_trees
from test_mission_regression import BEFORE, AFTER
import test_mission_autonomous_loop as fixture


class GoalStateTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.second_reviewed()
        self.f.complete_native("1"*40,"2"*40)
        self.m=self.f.review(fixture.FINISH)
        self.store,self.policy=self.f.store,self.f.policy
        for n in (3,2,1):
            cp=self.store.claim_regression(self.policy)
            self.store.finish_regression(cp,self.policy,observation=compare_trees(BEFORE,AFTER))
        cp=self.store.claim_snapshot(self.policy)
        self.store.finish_snapshot(cp,self.policy,reason="head_unavailable")
        self.m=self.store.latest(self.policy)

    def arm(self,owner=None,message=98765):
        return self.store.arm_goal_evaluation(owner_user_id=self.m["owner_user_id"] if owner is None else owner,
            message_id=message,policy=self.policy)

    def response(self,m):
        c=build_contract(m)
        return json.dumps(dict(schema_version=1,manifest_sha256=c["manifest_sha256"],
            contract_sha256=c["contract_sha256"],criteria=[dict(criterion_id=x["criterion_id"],
                status="unknown",reason="Fixture assessment",evidence_ids=[]) for x in c["criteria"]]))

    def test_one_explicit_claim_debit_and_persistence(self):
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertFalse(self.arm(owner=-1))
        self.assertTrue(self.arm())
        self.assertFalse(self.arm(message=98766))
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(m)
        self.assertEqual(m["used_decisions"],self.m["used_decisions"]+1)
        self.assertEqual(build_contract(m),build_contract(self.m))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        req=m["goal_evaluation"]["request"]
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],req,self.policy,text=self.response(m)))
        after=self.store.latest(self.policy)
        self.assertEqual(after["goal_evaluation"]["state"],"observed")
        self.assertEqual(after["status"],"active")
        self.assertEqual(after["task_ledger"],self.m["task_ledger"])
        self.assertEqual(after["used_worker_turns"],self.m["used_worker_turns"])
        self.assertIn("assessment",evaluation_status(after).lower())
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")
        self.assertFalse(self.store.finish_goal_evaluation(m["mission_id"],req,self.policy,text=self.response(m)))

    def test_interrupted_is_not_replayed(self):
        self.assertTrue(self.arm())
        m=self.store.claim_goal_evaluation(self.policy)
        self.store.recover_goal_evaluation(enabled=True)
        after=self.store.latest(self.policy)
        self.assertEqual(after["goal_evaluation"]["state"],"interrupted")
        self.assertEqual(after["used_decisions"],m["used_decisions"])
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertFalse(self.arm(message=98766))

    def test_bad_response_persists_failure(self):
        self.assertTrue(self.arm())
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text="not JSON"))
        a=self.store.latest(self.policy)["goal_evaluation"]
        self.assertEqual((a["state"],a["reason"]),("failed","format_json"))
        self.assertIsNone(a["evaluation"])

    def test_generation_change_discards_response(self):
        self.assertTrue(self.arm())
        m=self.store.claim_goal_evaluation(self.policy)
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],p,
            text=self.response(m)))
        self.assertEqual(self.store.latest(p)["goal_evaluation"]["state"],"discarded")

    def test_review_evidence_and_prompt(self):
        c=build_contract(self.m)
        e=next(x for x in c["evidence"] if x["evidence_id"]=="T02.review")
        self.assertEqual(e["state"],"observed")
        self.assertEqual(e["facts"]["decision"]["action"],"propose_task")
        self.assertIn(c["contract_sha256"],goal_prompt(self.m))
        self.assertIn("No tools",goal_prompt(self.m))
