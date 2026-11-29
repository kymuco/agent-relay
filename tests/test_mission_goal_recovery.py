import copy
import json
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from mission_goal_state import AUTO_GOAL_RETRY, retry_reason, recovery_status
from mission_finish import AUTO_COMPLETION
from mission_goal_evaluation import build_contract, evaluation_status
from mission_state import MissionStore
import test_mission_goal_state as fixture


class GoalRecoveryTests(unittest.TestCase):
    setUp=fixture.GoalStateTests.setUp
    arm=fixture.GoalStateTests.arm
    response=fixture.GoalStateTests.response

    def retry(self,message=98801,owner=None,mid=None):
        return self.store.arm_goal_retry(mid or self.m["mission_id"],
            owner_user_id=self.m["owner_user_id"] if owner is None else owner,
            message_id=message,policy=self.policy)

    def fail_first(self,text="bad JSON"):
        self.assertTrue(self.arm())
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(m)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text=text))
        return self.store.latest(self.policy)

    def test_explicit_format_retry_preserves_history_and_debits_each_claim(self):
        first=self.fail_first()
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertFalse(self.retry(owner=-1))
        self.assertFalse(self.retry(mid="0"*32))
        self.assertFalse(self.retry(message=98765))
        self.assertTrue(self.retry())
        ready=self.store.latest(self.policy)
        self.assertEqual(ready["used_decisions"],first["used_decisions"])
        self.assertEqual(ready["goal_evaluation_history"][0]["request"],first["goal_evaluation"]["request"])
        self.assertEqual(ready["goal_evaluation_history"][0]["reason"],"format_json")
        self.assertEqual(ready["goal_retry_source"]["mode"],"manual")
        self.assertFalse(self.retry(message=98802))
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertEqual(m["used_decisions"],first["used_decisions"]+1)
        self.assertEqual(m["goal_evaluation_used_decisions"],2)
        self.assertEqual(build_contract(m),build_contract(first))
        self.assertFalse(self.store.finish_goal_evaluation(m["mission_id"],first["goal_evaluation"]["request"],
            self.policy,text=self.response(m)))
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text=self.response(m)))
        after=self.store.latest(self.policy)
        self.assertEqual(after["goal_evaluation"]["state"],"observed")
        self.assertEqual(after["task_ledger"],self.m["task_ledger"])
        self.assertEqual(after["used_worker_turns"],self.m["used_worker_turns"])
        self.assertEqual(after["status"],"active")
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertFalse(self.retry(message=98803))
        self.assertIn("Attempt 1 · failed",recovery_status(after,self.policy))
        reopened=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(reopened.latest(self.policy)["goal_evaluation_history"],after["goal_evaluation_history"])

    def test_unknown_does_not_allow_verdict_shopping(self):
        self.assertTrue(self.arm())
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text=self.response(m)))
        after=self.store.latest(self.policy)
        self.assertIsNone(retry_reason(after,self.policy))
        self.assertFalse(self.retry())
        self.assertIn("new_evidence_or_owner_review_required",recovery_status(after,self.policy))
        self.assertIn("Fixture assessment",evaluation_status(after,"C01"))
        # A changed evidence contract on the same checkpoint permits a fresh
        # explicit evaluation, not the old assessment.
        changed=copy.deepcopy(after)
        changed["task_ledger"][-1]["result"]["result"]["developer_summary"]="New recorded report"
        # The pure retry policy sees the actual recomputed checkpoint rather
        # than treating an arbitrary updated string as evidence.
        with patch("mission_goal_state.goal_candidate",return_value={
                **after["goal_evaluation"]["request"],"contract_sha256":"f"*64}):
            self.assertEqual(retry_reason(changed,self.policy),"contract_changed")
            self.assertIsNone(retry_reason(changed,self.policy,automatic=True))

    def opt_in(self):
        # Synthetic original opt-in grant for the fixture; application code
        # never amends an existing grant.
        with closing(self.store.journal._connect()) as db,db:
            raw=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(self.m["mission_id"],)).fetchone()[0]
            grant=json.loads(raw)
            grant.update(completion_policy=dict(AUTO_COMPLETION),goal_retry_policy=dict(AUTO_GOAL_RETRY),
                         format_recovery=True)
            db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",
                (json.dumps(grant),self.m["mission_id"]))

    def test_automatic_format_retry_once_and_only_opt_in(self):
        self.opt_in()
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(m)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text="bad"))
        second=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(second)
        self.assertEqual(second["goal_retry_source"]["mode"],"automatic")
        self.assertEqual(second["goal_evaluation_used_decisions"],2)
        self.assertTrue(self.store.finish_goal_evaluation(second["mission_id"],second["goal_evaluation"]["request"],
            self.policy,text="still bad"))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertFalse(self.retry())

    def test_interrupted_opt_in_never_automatically_replays(self):
        self.opt_in()
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(m)
        self.store.recover_goal_evaluation(enabled=True)
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertTrue(self.retry())
        second=self.store.claim_goal_evaluation(self.policy)
        self.assertEqual(second["goal_evaluation_history"][0]["state"],"interrupted")
        self.assertEqual(second["goal_evaluation_used_decisions"],2)

    def test_transport_failure_opt_in_never_automatically_replays(self):
        self.opt_in()
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(m)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,reason="transport_failed"))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertTrue(self.retry())

    def test_generation_or_budget_change_blocks_retry(self):
        after=self.fail_first()
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertIsNone(retry_reason(after,p))
        after["used_decisions"]=after["max_decisions"]
        self.assertIsNone(retry_reason(after,self.policy))

    def test_ready_retry_discarded_if_checkpoint_changes(self):
        self.fail_first()
        self.assertTrue(self.retry())
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertIsNone(self.store.claim_goal_evaluation(p))
        self.assertEqual(self.store.latest(p)["status"],"invalidated")
