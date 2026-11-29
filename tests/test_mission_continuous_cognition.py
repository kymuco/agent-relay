"""NA-07.6.3.4.4.2: automatic accumulated cognition, no extra execution."""
import copy
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock

from agent_relay import AgentRelay
from mission_accumulated import accumulated_checkpoint
from mission_state import MissionStore
import test_mission_autonomous_dispatch as fixture
import test_mission_second_task as values

FINISH={"action":"propose_finish","reason":"Both results support the criteria","task":""}


class ContinuousCognitionTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousDispatchTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.work=self.f.store,self.f.policy,self.f.work

    def complete(self,verified=True,status="completed"):
        self.f.f.complete()
        m=self.f.reserve()
        self.assertIsNotNone(m)
        self.mid=m["mission_id"]
        t=m["second_task"]
        self.wid=self.work.start(m["project"],repository=m["repository"],branch=t["branch"],
            proposal_id=t["proposal_sha256"],task=t["task"],delegation="direct",mission_id=self.mid)
        self.assertTrue(self.store.bind_second_task(self.mid,t["branch"],self.wid))
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.store.record_worker_return(self.mid,second=True)
        if verified:
            self.assertTrue(self.store.record_lineage(self.mid,self.wid,self.policy,branch=t["branch"],
                identity={"sha":values.NEXT,"tree":"f"*40,"parents":[values.HEAD]}))
        self.work.finalize(self.wid,status,1,"done",result=dict(developer_status="ready",
            remote_verified=True,repository=m["repository"],branch=t["branch"],commit_sha=values.NEXT))
        self.store.finish_second_task(self.mid,work_status=status)
        self.store.collect_results(self.work.feedback_snapshot)
        return self.store.latest(self.policy)

    def claim(self):
        return self.store.claim_accumulated_review(self.policy)

    def finish(self,m,decision=FINISH,policy=None):
        return self.store.finish_accumulated_review(self.mid,
            m["accumulated_review"]["checkpoint"]["event_id"],policy or self.policy,decision=decision)

    def test_existing_automatic_dispatch_resumes_after_restart(self):
        before=self.complete()
        cp=accumulated_checkpoint(before)
        self.assertIsNotNone(cp)
        self.assertEqual(cp["authority"],"autonomous_grant")
        self.assertFalse(self.store.arm_accumulated_review(self.mid,owner_user_id=10,
            message_id=9,policy=self.policy))
        self.store=MissionStore(self.f.f.journal,clock=lambda:self.f.f.now)
        self.store.recover_accumulated_reviews(enabled=True)
        m=self.claim()
        self.assertIsNotNone(m)
        self.assertEqual(m["accumulated_review"]["checkpoint"],cp)
        self.assertEqual(accumulated_checkpoint(m),cp)
        self.assertEqual((m["used_decisions"],m["used_tasks"],m["used_worker_turns"]),(3,2,2))
        self.assertTrue(self.finish(m))
        after=self.store.latest(self.policy)
        self.assertEqual(after["accumulated_review"]["decision"],FINISH)
        self.assertEqual(after["task_ledger"][1]["review"]["decision"],FINISH)
        self.assertEqual(after["status"],"active")
        for key in ("work_result","second_task","review","integration","autonomous_dispatch"):
            self.assertEqual(before[key],after[key],key)
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.f.facts)["reason"],"propose_finish")
        self.assertIsNone(self.claim())
        self.assertIsNone(self.store.reserve_autonomous_second(self.policy,self.f.f.facts))
        self.assertFalse(after["second_task"]["result"]["goal_evaluated"])

    def test_claimed_restart_not_replayed(self):
        self.complete()
        m=self.claim()
        self.assertIsNotNone(m)
        self.store=MissionStore(self.f.f.journal,clock=lambda:self.f.f.now)
        self.store.recover_accumulated_reviews(enabled=True)
        after=self.store.latest(self.policy)
        self.assertEqual(after["accumulated_review"]["state"],"interrupted")
        self.assertEqual(after["used_decisions"],3)
        self.assertIsNone(self.claim())
        self.assertFalse(self.finish(m))

    def test_unverified_second_not_reviewable(self):
        self.complete(verified=False)
        self.assertIsNone(self.claim())
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],2)

    def test_needs_review_verified_result_is_reviewable(self):
        self.complete(status="needs_review")
        self.assertIsNotNone(self.claim())

    def test_expiry_discards_late_response(self):
        before=self.complete()
        m=self.claim()
        self.f.f.now=before["expires_at"]
        self.assertTrue(self.finish(m))
        self.assertEqual(self.store.latest(self.policy)["accumulated_review"]["state"],"discarded")
        self.assertIsNone(self.claim())

    def test_generation_change_discards_late_response(self):
        self.complete()
        m=self.claim()
        p=replace(self.policy,generation=1)
        self.assertTrue(self.finish(m,policy=p))
        self.assertEqual(self.store.latest(p)["accumulated_review"]["state"],"discarded")

    def test_invalid_decision_no_retry(self):
        self.complete()
        m=self.claim()
        self.assertTrue(self.finish(m,decision={"action":"merge"}))
        self.assertEqual(self.store.latest(self.policy)["accumulated_review"]["state"],"failed")
        self.assertIsNone(self.claim())

    def test_tampered_admission_or_history_denied(self):
        m=self.complete()
        for key,value in (("proposal_sha256","f"*64),("previous_event_id","f"*32),
                          ("history_sha256","f"*64),("base_sha","f"*40)):
            other=copy.deepcopy(m)
            other["autonomous_dispatch"][key]=value
            other["task_ledger"][1]["admission"][key]=value
            self.assertIsNone(accumulated_checkpoint(other),key)
        other=copy.deepcopy(m)
        other["task_ledger"][0]["review"]["decision"]["reason"]="different"
        self.assertIsNone(accumulated_checkpoint(other))

    def test_no_budget_no_claim(self):
        m=self.complete()
        other=copy.deepcopy(m)
        other["used_decisions"]=other["max_decisions"]
        self.assertIsNone(accumulated_checkpoint(other))

    def test_host_auto_cognition_once_no_developer(self):
        self.complete()
        h=self.f.host()
        h.mission_cognition.turn.return_value=FINISH
        h._run_accumulated_review.side_effect=lambda m,g:AgentRelay._run_accumulated_review(h,m,g)
        AgentRelay._tick_accumulated_review(h)
        AgentRelay._tick_accumulated_review(h)
        h.mission_cognition.turn.assert_called_once()
        self.assertTrue(h.mission_cognition.turn.call_args.kwargs["accumulated"])
        h._background.run.assert_not_called()
        self.assertEqual(self.store.latest(self.policy)["accumulated_review"]["decision"],FINISH)

    def test_legacy_without_explicit_review_stays_idle(self):
        self.f.f.complete(autonomous=False)
        self.assertIsNone(self.claim())
