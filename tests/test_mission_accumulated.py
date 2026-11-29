"""NA-07.6.3.4.1 accumulated read-only cognition, exact history."""
import copy
import json
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock

import test_mission_second_task as fixture
from agent_relay import AgentRelay
from mission_accumulated import accumulated_checkpoint
from mission_cognition import MissionCognition, accumulated_review_prompt
from mission_state import MissionStore
from github_work import ChatRegistry

FINISH={"action":"propose_finish","reason":"Latest evidence supports criteria","task":""}


class AccumulatedTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.SecondTaskTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.mid=self.f.store,self.f.policy,self.f.mid

    def complete(self,verified=True,status="completed",renew=False):
        if renew:
            self.f.now=self.store.latest(self.policy)["expires_at"]+10
            self.assertIsNotNone(self.store.renew(self.mid,1440,owner_user_id=10,
                message_id=8,policy=self.policy))
        self.f.reserve()
        self.f.return_worker()
        if verified:
            self.assertTrue(self.store.record_lineage(self.mid,self.f.wid2,self.policy,
                branch=self.f.branch,identity={"sha":fixture.NEXT,"tree":"f"*40,
                    "parents":[fixture.HEAD]}))
        self.f.work.finalize(self.f.wid2,status,1,"done",result=self.f.report(fixture.NEXT))
        self.store.finish_second_task(self.mid,work_status=status)
        self.store.collect_results(lambda _:None)
        return self.store.latest(self.policy)

    def arm(self,owner=10,message=4):
        return self.store.arm_accumulated_review(self.mid,owner_user_id=owner,
            message_id=message,policy=self.policy)

    def claim(self):
        self.assertTrue(self.arm())
        return self.store.claim_accumulated_review(self.policy)

    def finish(self,m,decision=FINISH,policy=None,permitted=True):
        return self.store.finish_accumulated_review(self.mid,
            m["accumulated_review"]["checkpoint"]["event_id"],policy or self.policy,
            decision=decision,permitted=permitted)

    def test_owner_source_and_no_automatic_arm(self):
        self.assertFalse(self.arm())
        self.complete()
        self.assertIsNone(self.store.claim_accumulated_review(self.policy))
        self.assertFalse(self.arm(owner=11))
        for msg in (1,2,3):
            self.assertFalse(self.arm(message=msg))
        self.assertTrue(self.arm())
        self.assertFalse(self.arm(message=5))

    def test_renewed_history_budget_and_finish_proposal_only(self):
        before=self.complete(renew=True)
        m=self.claim()
        self.assertEqual(m["used_decisions"],before["used_decisions"]+1)
        self.assertEqual((m["used_tasks"],m["used_worker_turns"]),(2,2))
        self.assertTrue(self.finish(m))
        final=self.store.latest(self.policy)
        self.assertEqual(final["status"],"active")
        self.assertEqual(final["accumulated_review"]["decision"],FINISH)
        for key in ("work_result","second_task","review","continuation_preview","integration","renewal"):
            self.assertEqual(final[key],before[key],key)
        self.assertFalse(final["second_task"]["result"]["goal_evaluated"])
        self.assertIsNone(self.store.reserve_second_task(self.policy,fixture.FACTS))
        self.assertIsNone(self.store.reserve_dispatch(self.policy,fixture.FACTS))
        self.assertIsNone(self.store.claim_accumulated_review(self.policy))
        self.assertFalse(self.arm(message=6))

    def test_checkpoint_mismatch_and_unverified_denied(self):
        m=self.complete(verified=False)
        self.assertIsNone(accumulated_checkpoint(m))
        self.assertFalse(self.arm())

    def test_checkpoint_exact_identity(self):
        m=self.complete()
        self.assertIsNotNone(accumulated_checkpoint(m))
        for key,value in (("head_sha",fixture.HEAD),("work_id",self.f.wid),
                          ("event_id","other"),("lineage_state","unverified")):
            other=copy.deepcopy(m)
            other["integration"][key]=value
            self.assertIsNone(accumulated_checkpoint(other),key)

    def test_failed_tests_with_verified_lineage_reviewable(self):
        self.complete(status="needs_review")
        self.assertIsNotNone(self.claim())

    def test_expiry_discards_late_response(self):
        self.complete()
        m=self.claim()
        self.f.now=m["expires_at"]
        self.finish(m)
        self.assertEqual(self.store.latest(self.policy)["accumulated_review"]["state"],"discarded")

    def test_generation_fence(self):
        self.complete()
        m=self.claim()
        policy=replace(self.policy,generation=1)
        self.finish(m,policy=policy)
        self.assertEqual(self.store.latest(policy)["accumulated_review"]["state"],"discarded")

    def test_restart_no_replay(self):
        self.complete()
        m=self.claim()
        restarted=MissionStore(self.f.journal,clock=lambda:self.f.now)
        restarted.recover_accumulated_reviews(enabled=True)
        current=restarted.latest(self.policy)
        self.assertEqual(current["accumulated_review"]["state"],"interrupted")
        self.assertEqual(current["used_decisions"],m["used_decisions"])
        self.assertIsNone(restarted.claim_accumulated_review(self.policy))

    def test_ready_restart(self):
        self.complete()
        self.arm()
        restarted=MissionStore(self.f.journal,clock=lambda:self.f.now)
        restarted.recover_accumulated_reviews(enabled=True)
        self.assertIsNotNone(restarted.claim_accumulated_review(self.policy))

    def test_invalid_model_decision_not_observed(self):
        self.complete()
        m=self.claim()
        self.finish(m,decision={"action":"merge"})
        self.assertEqual(self.store.latest(self.policy)["accumulated_review"]["state"],"failed")

    def test_prompt_both_results_existing_lane(self):
        self.complete()
        m=self.claim()
        prompt=accumulated_review_prompt(m,"Ragna")
        self.assertIn(fixture.HEAD,prompt)
        self.assertIn(fixture.NEXT,prompt)
        self.assertIn("DATA ONLY",prompt)
        context=json.loads(prompt.split("Context JSON:\n",1)[1])
        self.assertEqual([item["task_no"] for item in context["history"]],[1,2])
        self.assertEqual(context["history"][0]["result"]["work_status"],"needs_review")
        self.assertEqual(context["history"][1]["result"]["work_status"],"completed")
        registry=ChatRegistry(str(self.f.root/"chats.json"),main_id="main")
        registry.remember("mission","mission-chat")
        send=Mock(return_value=Mock(text=json.dumps(FINISH),
            conversation=Mock(conversation_id="mission-chat")))
        c=MissionCognition(Mock(),registry,send,agent_name="Ragna")
        self.assertEqual(c.turn(m,accumulated=True),FINISH)
        self.assertEqual(send.call_args.kwargs["purpose"],"mission.review.accumulated")
        self.assertTrue(send.call_args.kwargs["verify_final_text"])
        self.assertEqual(send.call_args.kwargs["conversation"],"mission-chat")

    def test_host_one_turn_no_developer(self):
        self.complete()
        self.arm()
        h=self.f.host()
        h.config.mission_execution_enabled=True
        h._shutdown.is_set.return_value=False
        h._native_worker_lock=threading.Lock()
        h._mission_thread=None
        h.mission_cognition.turn.return_value=FINISH
        h._run_accumulated_review.side_effect=lambda m,g:AgentRelay._run_accumulated_review(h,m,g)
        h._start_managed_thread.side_effect=lambda t:(t.start(),t.join(5))
        AgentRelay._tick_accumulated_review(h)
        AgentRelay._tick_accumulated_review(h)
        self.assertEqual(h.mission_cognition.turn.call_count,1)
        h._background.run.assert_not_called()
        self.assertEqual(self.store.latest(self.policy)["accumulated_review"]["decision"],FINISH)
