"""NA-07.6.3.4.4.1: autonomous second dispatch, no replay or extra authority."""
import threading
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock, patch

from agent_control import ControlState
from agent_relay import AgentRelay
from github_work import DeveloperReport
from mission_admission import AdmissionFacts
from mission_state import MissionStore
import test_mission_autonomous as fixture
import test_mission_second_task as values


class AutonomousDispatchTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousGrantTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.work=self.f.store,self.f.policy,self.f.work

    def reserve(self):
        return self.store.reserve_autonomous_second(self.policy,self.f.facts)

    def test_restart_existing_opt_in_and_atomic_reservation(self):
        before=self.f.complete()
        candidate=self.f.preview()
        restarted=MissionStore(self.f.journal,clock=lambda:self.f.now)
        m=restarted.reserve_autonomous_second(self.policy,self.f.facts)
        self.assertIsNotNone(m)
        self.assertEqual(m["autonomous_dispatch"],candidate)
        self.assertEqual(m["second_task"]["message_id"],before["message_id"])
        self.assertEqual(m["second_task"]["proposal_sha256"],candidate["proposal_sha256"])
        self.assertEqual(m["second_task"]["state"],"reserved")
        self.assertEqual(m["second_task"]["base_sha"],values.HEAD)
        self.assertEqual(m["task_ledger"][1]["decision"],values.REPAIR)
        self.assertEqual(m["task_ledger"][1]["authority"],"autonomous_grant")
        self.assertEqual(m["task_ledger"][1]["admission"],candidate)
        self.assertNotIn("continuation_preview",m)
        self.assertEqual((m["used_decisions"],m["used_tasks"],m["used_worker_turns"]),(2,2,2))
        self.assertEqual(m["work_result"],before["work_result"])
        self.assertIsNone(self.reserve())
        self.assertIsNone(restarted.reserve_autonomous_second(self.policy,self.f.facts))

    def test_legacy_grant_cannot_auto_dispatch(self):
        self.f.complete(autonomous=False)
        self.assertIsNone(self.reserve())
        self.assertEqual(self.store.latest(self.policy)["used_tasks"],1)

    def test_stopping_decision_does_not_dispatch(self):
        self.f.complete(decision={"action":"propose_finish","reason":"done","task":""})
        self.assertIsNone(self.reserve())
        self.assertEqual(self.store.latest(self.policy)["used_tasks"],1)

    def test_budget_requires_review_capacity(self):
        self.f.complete(limits="60 2 5 15")
        self.assertIsNone(self.reserve())

    def test_busy_no_charge(self):
        self.f.complete()
        self.assertIsNone(self.store.reserve_autonomous_second(self.policy,
            AdmissionFacts(True,True,{"status":"running"})))
        self.assertEqual(self.store.latest(self.policy)["used_tasks"],1)
        self.assertIsNotNone(self.reserve())

    def test_expiry_and_generation_fence(self):
        m=self.f.complete()
        self.assertIsNone(self.store.reserve_autonomous_second(
            replace(self.policy,generation=1),self.f.facts))
        self.assertEqual(self.store.latest(self.policy)["status"],"invalidated")
        self.assertIsNone(self.reserve())

    def test_restart_after_reservation_no_replay(self):
        self.f.complete()
        m=self.reserve()
        self.assertIsNotNone(m)
        restarted=MissionStore(self.f.journal,clock=lambda:self.f.now)
        restarted.recover_second_tasks(enabled=True)
        current=restarted.latest(self.policy)
        self.assertEqual(current["second_task"]["state"],"interrupted")
        self.assertEqual(current["autonomous_dispatch"],m["autonomous_dispatch"])
        self.assertEqual(current["used_tasks"],2)
        self.assertIsNone(restarted.reserve_autonomous_second(self.policy,self.f.facts))

    def host(self):
        h=Mock()
        h.missions,h.work=self.store,self.work
        h.control=ControlState(str(self.f.root/"control.json"))
        h._run_permitted.return_value=True
        h._mission_policy.return_value=self.policy
        h._shutdown.is_set.return_value=False
        h._native_worker_lock=threading.Lock()
        h._mission_thread=None
        h.config.mission_execution_enabled=True
        h.config.action_mode="execute"
        h.config.work_executor="github"
        h.config.chat_id=-123
        h.config.work_ci_verify=False
        h.work_repos={"demo":values.REPO}
        h.work_projects={"demo":self.f.root}
        h._verification_capabilities.return_value={}
        h.progress=None
        h.local_tests={}
        h.workspace_root=None
        h.diagnostic_projects=h.feedback_projects=h.artifact_projects=set()
        h._start_managed_thread.side_effect=lambda t:(t.start(),t.join(5))
        h._run_github_work.side_effect=lambda *a,**k:AgentRelay._run_github_work(h,*a,**k)
        return h

    def test_host_automatic_dispatch_verified_result_once(self):
        before=self.f.complete()
        h=self.host()
        h._background.run.return_value=DeveloperReport("ready",values.REPO,self.f.branch,
            values.NEXT,"report",{"route":"none","reason":"fixture"},[])
        with patch("agent_relay.verify_remote_branch",return_value=True) as verify, \
             patch("agent_relay.read_commit_identity",return_value={
                 "sha":values.NEXT,"tree":"f"*40,"parents":[values.HEAD]}):
            AgentRelay._tick_second_task(h)
            AgentRelay._tick_second_task(h)
        h._background.run.assert_called_once()
        h.mission_cognition.turn.assert_not_called()
        self.assertEqual(h._background.run.call_args.kwargs["continuation_base"],values.HEAD)
        self.assertEqual(verify.call_count,3)
        self.assertEqual(self.store.collect_results(lambda _:None),1)
        m=self.store.latest(self.policy)
        self.assertEqual(m["second_task"]["state"],"returned")
        self.assertEqual(m["second_task"]["result"]["commit_sha"],values.NEXT)
        self.assertEqual(m["second_task"]["result"]["lineage_status"],"verified")
        self.assertEqual(m["integration"]["head_sha"],values.NEXT)
        self.assertEqual(m["work_result"],before["work_result"])
        self.assertEqual((m["used_decisions"],m["used_tasks"],m["used_worker_turns"]),(2,2,2))
        self.assertIsNone(self.reserve())
        self.assertFalse(h._native_worker_lock.locked())

    def test_remote_mismatch_no_worker_and_no_retry(self):
        self.f.complete()
        h=self.host()
        with patch("agent_relay.verify_remote_branch",return_value=False) as verify:
            AgentRelay._tick_second_task(h)
            AgentRelay._tick_second_task(h)
        h._background.run.assert_not_called()
        self.assertEqual(verify.call_count,1)
        m=self.store.latest(self.policy)
        self.assertEqual(m["second_task"]["work_status"],"failed")
        self.assertEqual(m["worker_turns"][-1]["state"],"reserved")
        self.assertEqual(m["used_tasks"],2)
        self.assertIsNone(self.reserve())

    def test_paused_host_no_reservation(self):
        self.f.complete()
        h=self.host()
        h.control.stop()
        AgentRelay._tick_second_task(h)
        h._background.run.assert_not_called()
        self.assertNotIn("second_task",self.store.latest(self.policy))
