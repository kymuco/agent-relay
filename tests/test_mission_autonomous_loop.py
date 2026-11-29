"""NA-07.6.3.4.4.3: general bounded loop with durable native tasks."""
import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from agent_relay import AgentRelay
from github_work import DeveloperReport
from mission_accumulated import accumulated_checkpoint
from mission_autonomous import evaluate_autonomous
from mission_cognition import accumulated_review_prompt
from mission_state import MissionStore
import test_mission_continuous_cognition as fixture
import test_mission_second_task as values

THIRD={"action":"propose_task","reason":"add export","task":"Implement export"}
FOURTH={"action":"propose_task","reason":"add import","task":"Implement import"}
FINISH=fixture.FINISH


class AutonomousLoopTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.ContinuousCognitionTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.work=self.f.store,self.f.policy,self.f.work
        self.root=self.f.f.f.root
        self.facts=self.f.f.f.facts

    def second_reviewed(self,decision=THIRD):
        self.f.complete()
        self.mid=self.f.mid
        self.assertTrue(self.f.finish(self.f.claim(),decision=decision))
        return self.store.latest(self.policy)

    def reserve(self):
        return self.store.reserve_native_task(self.policy,self.facts)

    def complete_native(self,sha,tree,verified=True):
        before=self.store.latest(self.policy)
        m=self.reserve()
        self.assertIsNotNone(m)
        t=m["task_ledger"][-1]
        no=t["task_no"]
        self.assertEqual(t["depends_on_task_no"],no-1)
        self.assertEqual(t["base_sha"],before["integration"]["head_sha"])
        self.assertEqual(t["state"],"reserved")
        self.assertEqual(t["authority"],"autonomous_grant")
        self.assertEqual(t["admission"]["decision"],t["decision"])
        self.assertIsNone(self.reserve())
        self.wid=self.work.start(m["project"],repository=m["repository"],branch=t["branch"],
            proposal_id=t["proposal_sha256"],task=t["task"],delegation="direct",mission_id=self.mid)
        self.assertTrue(self.store.bind_native_task(self.mid,no,t["branch"],self.wid))
        self.assertFalse(self.store.bind_native_task(self.mid,no,t["branch"],self.wid))
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.assertFalse(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.store.record_worker_return(self.mid,task_no=no)
        if verified:
            self.assertFalse(self.store.record_lineage(self.mid,self.wid,self.policy,branch=t["branch"],
                identity={"sha":sha,"tree":tree,"parents":[values.BASE]}))
            self.assertTrue(self.store.record_lineage(self.mid,self.wid,self.policy,branch=t["branch"],
                identity={"sha":sha,"tree":tree,"parents":[t["base_sha"]]}))
        self.work.finalize(self.wid,"completed",1,"done",result=dict(developer_status="ready",
            remote_verified=True,repository=m["repository"],branch=t["branch"],commit_sha=sha))
        self.store.finish_native_task(self.mid,no,work_status="completed")
        self.assertEqual(self.store.collect_results(self.work.feedback_snapshot),1)
        self.assertEqual(self.store.collect_results(self.work.feedback_snapshot),0)
        return self.store.latest(self.policy)

    def review(self,decision):
        before=self.store.latest(self.policy)
        cp=accumulated_checkpoint(before)
        self.assertIsNotNone(cp)
        m=self.store.claim_native_review(self.policy)
        self.assertIsNotNone(m)
        t=m["task_ledger"][-1]
        self.assertEqual(t["review"]["checkpoint"],cp)
        self.assertEqual(accumulated_checkpoint(m),cp)
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertTrue(self.store.finish_native_review(self.mid,t["task_no"],t["event_id"],
            self.policy,decision=decision))
        self.assertFalse(self.store.finish_native_review(self.mid,t["task_no"],t["event_id"],
            self.policy,decision=decision))
        return self.store.latest(self.policy)

    def test_four_task_chain_and_stop(self):
        initial=self.second_reviewed()
        third=self.complete_native("1"*40,"2"*40)
        self.assertEqual(third["integration"]["head_sha"],"1"*40)
        self.assertEqual(third["task_ledger"][:2],initial["task_ledger"])
        self.assertIsNone(self.reserve())
        m=self.review(FOURTH)
        self.assertEqual((m["used_decisions"],m["used_tasks"],m["used_worker_turns"]),(4,3,3))
        fourth=self.complete_native("3"*40,"4"*40)
        self.assertEqual(fourth["task_ledger"][:3],m["task_ledger"])
        final=self.review(FINISH)
        self.assertEqual((final["used_decisions"],final["used_tasks"],final["used_worker_turns"]),(5,4,4))
        self.assertEqual(final["integration"]["head_sha"],"3"*40)
        self.assertEqual(len(final["integration"]["lineage"]),4)
        self.assertEqual(final["status"],"active")
        self.assertEqual(self.store.autonomous_preview(self.policy,self.facts)["reason"],"propose_finish")
        self.assertIsNone(self.reserve())
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertEqual(final["work_result"],initial["work_result"])
        self.assertEqual(final["second_task"],initial["second_task"])
        context=json.loads(accumulated_review_prompt(final,"Ragna").split("Context JSON:\n",1)[1])
        self.assertEqual([t["task_no"] for t in context["history"]],[1,2,3,4])

    def test_existing_finish_no_third_after_restart(self):
        before=self.second_reviewed(FINISH)
        restarted=MissionStore(self.f.f.f.journal,clock=lambda:self.f.f.f.now)
        restarted.recover_native_tasks()
        self.assertIsNone(restarted.reserve_native_task(self.policy,self.facts))
        self.assertIsNone(restarted.claim_native_review(self.policy))
        self.assertEqual(restarted.latest(self.policy),before)

    def test_unverified_native_result_blocks(self):
        self.second_reviewed()
        after=self.complete_native("1"*40,"2"*40,verified=False)
        self.assertEqual(after["integration"]["head_sha"],values.NEXT)
        self.assertEqual(after["task_ledger"][-1]["result"]["lineage_status"],"unverified")
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertIsNone(self.reserve())

    def test_native_reservation_restart_is_not_replayed(self):
        self.second_reviewed()
        m=self.reserve()
        self.assertIsNotNone(m)
        restarted=MissionStore(self.f.f.f.journal,clock=lambda:self.f.f.f.now)
        restarted.recover_native_tasks()
        after=restarted.latest(self.policy)
        self.assertEqual(after["task_ledger"][-1]["state"],"interrupted")
        self.assertEqual((after["used_tasks"],after["used_worker_turns"]),(3,3))
        self.assertIsNone(restarted.reserve_native_task(self.policy,self.facts))

    def test_native_review_restart_no_replay(self):
        self.second_reviewed()
        self.complete_native("1"*40,"2"*40)
        self.assertIsNotNone(self.store.claim_native_review(self.policy))
        restarted=MissionStore(self.f.f.f.journal,clock=lambda:self.f.f.f.now)
        restarted.recover_native_tasks()
        after=restarted.latest(self.policy)
        self.assertEqual(after["task_ledger"][-1]["review"]["state"],"interrupted")
        self.assertEqual(after["used_decisions"],4)
        self.assertIsNone(restarted.claim_native_review(self.policy))
        self.assertIsNone(restarted.reserve_native_task(self.policy,self.facts))

    def test_native_review_generation_fence(self):
        self.second_reviewed()
        self.complete_native("1"*40,"2"*40)
        m=self.store.claim_native_review(self.policy)
        t=m["task_ledger"][-1]
        p=replace(self.policy,generation=1)
        self.assertTrue(self.store.finish_native_review(self.mid,3,t["event_id"],p,decision=FINISH))
        after=self.store.latest(p)
        self.assertEqual(after["status"],"invalidated")
        self.assertEqual(after["task_ledger"][-1]["review"]["state"],"discarded")
        self.assertIsNone(self.reserve())

    def test_budget_and_historical_digest(self):
        self.second_reviewed()
        self.complete_native("1"*40,"2"*40)
        m=self.review(FOURTH)
        bad=copy.deepcopy(m)
        bad["task_ledger"][2]["admission"]["history_sha256"]="f"*64
        self.assertEqual(evaluate_autonomous(bad,self.policy,self.facts,now=self.f.f.f.now)["outcome"],"wait")
        for kind in ("decisions","tasks","worker_turns"):
            # The original limits are part of the immutable admission;
            # altered limits must also fail closed.
            bad=copy.deepcopy(m)
            bad["max_"+kind]=bad["used_"+kind]
            self.assertNotEqual(evaluate_autonomous(bad,self.policy,self.facts,now=self.f.f.f.now)["outcome"],
                "eligible_preview")

    def test_host_native_dispatch_and_review(self):
        self.second_reviewed()
        h=self.f.f.host()
        h._background.run.return_value=DeveloperReport("ready",values.REPO,self.f.f.f.branch,
            "1"*40,"report",{"route":"none","reason":"fixture"},[])
        with patch("agent_relay.verify_remote_branch",return_value=True) as verify, \
             patch("agent_relay.read_commit_identity",return_value={
                 "sha":"1"*40,"tree":"2"*40,"parents":[values.NEXT]}):
            AgentRelay._tick_second_task(h)
            AgentRelay._tick_second_task(h)
        h._background.run.assert_called_once()
        self.assertEqual(h._background.run.call_args.kwargs["continuation_base"],values.NEXT)
        self.assertEqual(verify.call_count,3)
        self.assertEqual(self.store.collect_results(lambda _:None),1)
        h._run_accumulated_review.side_effect=lambda *a:AgentRelay._run_accumulated_review(h,*a)
        h.mission_cognition.turn.return_value=FINISH
        AgentRelay._tick_accumulated_review(h)
        AgentRelay._tick_accumulated_review(h)
        AgentRelay._tick_second_task(h)
        h.mission_cognition.turn.assert_called_once()
        h._background.run.assert_called_once()
        m=self.store.latest(self.policy)
        self.assertEqual(m["task_ledger"][-1]["review"]["decision"],FINISH)
        self.assertEqual((m["used_decisions"],m["used_tasks"],m["used_worker_turns"]),(4,3,3))

    def test_host_native_remote_mismatch_no_retry(self):
        self.second_reviewed()
        h=self.f.f.host()
        with patch("agent_relay.verify_remote_branch",return_value=False) as verify:
            AgentRelay._tick_second_task(h)
            AgentRelay._tick_second_task(h)
        h._background.run.assert_not_called()
        self.assertEqual(verify.call_count,1)
        m=self.store.latest(self.policy)
        self.assertEqual(m["task_ledger"][-1]["work_status"],"failed")
        self.assertEqual(m["task_ledger"][-1]["worker_attempts"][0]["state"],"reserved")
        self.assertIsNone(self.reserve())
