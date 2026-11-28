"""NA-07.6.3.3: exactly one additional task, durable predecessor and result."""
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock, patch

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from github_work import developer_prompt, DeveloperReport
from local_codex import WorkState
from mission_admission import AdmissionFacts
from mission_state import MissionStore, MissionPolicy, parse_request

REPO="owner/repo"
BASE="b"*40
HEAD="a"*40
NEXT="e"*40
FIRST={"action":"propose_task","reason":"initial","task":"Implement CLI"}
REPAIR={"action":"propose_task","reason":"failed","task":"Repair CLI"}
FACTS=AdmissionFacts(True,False,{"status":"needs_review"})


class SecondTaskTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.journal=EventJournal(self.root/"events.sqlite3","bot-5")
        self.now=10000
        self.store=MissionStore(self.journal,clock=lambda:self.now)
        self.policy=MissionPolicy(frozenset({10,11}),{"demo":REPO},-123,0,True)
        self.work=WorkState(str(self.root/"work.json"),event_journal=self.journal)
        m=self.store.create(parse_request("demo 60 10 5 15 | CLI | tests pass"),
            owner_user_id=10,message_id=1,policy=self.policy,arm_cognition=True,
            admission_preview=True,execution_grant=True,arm_review=True,integration=True)
        self.mid=m["mission_id"]
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision=FIRST)
        d=self.store.reserve_dispatch(self.policy,FACTS)["dispatch"]
        self.branch=d["branch"]
        self.wid=self.work.start("demo",repository=REPO,branch=self.branch,mission_id=self.mid)
        self.store.bind_dispatch(self.mid,self.branch,self.wid)
        self.store.pin_initial_base(self.mid,self.wid,self.policy,
            base_ref="refs/heads/main",base_sha=BASE,base_tree="c"*40)
        self.store.begin_worker_turn(self.mid,self.wid,self.policy)
        self.store.record_worker_return(self.mid)
        self.store.record_lineage(self.mid,self.wid,self.policy,branch=self.branch,
            identity={"sha":HEAD,"tree":"d"*40,"parents":[BASE]})
        self.work.finalize(self.wid,"needs_review",1,"failed",result=self.report(HEAD))
        self.store.finish_dispatch(self.mid,work_status="needs_review")
        self.store.collect_results(self.work.feedback_snapshot)
        m=self.store.claim_review(self.policy)
        self.store.finish_review(self.mid,m["review"]["event_id"],self.policy,decision=REPAIR)
        self.store.arm_continuation_preview(self.mid,owner_user_id=10,message_id=2,policy=self.policy)
        self.store.claim_continuation_preview(self.policy)
        self.store.finish_continuation_preview(self.mid,self.policy,decision=REPAIR,
            facts=FACTS,remote_matches=True)
        self.first=self.store.latest(self.policy)["work_result"]

    def report(self,sha):
        return dict(developer_status="ready",remote_verified=True,repository=REPO,
                    branch=self.branch,commit_sha=sha)

    def arm(self,owner=10,message=3):
        return self.store.arm_second_task(self.mid,owner_user_id=owner,
            message_id=message,policy=self.policy)

    def reserve(self):
        self.assertTrue(self.arm())
        m=self.store.reserve_second_task(self.policy,FACTS)
        self.assertIsNotNone(m)
        t=m["second_task"]
        self.wid2=self.work.start("demo",repository=REPO,branch=t["branch"],
            proposal_id=t["proposal_sha256"],task=t["task"],delegation="direct",mission_id=self.mid)
        self.assertTrue(self.store.bind_second_task(self.mid,self.branch,self.wid2))
        return m

    def return_worker(self):
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid2,self.policy))
        self.assertFalse(self.store.begin_worker_turn(self.mid,self.wid2,self.policy))
        self.store.record_worker_return(self.mid,second=True)

    def test_explicit_owner_and_source_once(self):
        self.assertIsNone(self.store.reserve_second_task(self.policy,FACTS))
        self.assertFalse(self.arm(owner=11))
        self.assertFalse(self.arm(message=1))
        self.assertFalse(self.arm(message=2))
        self.assertTrue(self.arm())
        self.assertFalse(self.arm(message=4))
        self.assertEqual(self.store.latest(self.policy)["used_tasks"],1)

    def test_reserve_debits_both_budgets_and_no_third(self):
        m=self.reserve()
        self.assertEqual((m["used_tasks"],m["used_worker_turns"],m["used_decisions"]),(2,2,2))
        self.assertEqual(m["second_task"]["base_sha"],HEAD)
        self.assertEqual(m["second_task"]["branch"],self.branch)
        self.assertIsNone(self.store.reserve_second_task(self.policy,FACTS))
        self.assertIsNone(self.store.reserve_dispatch(self.policy,FACTS))
        self.assertFalse(self.arm(message=4))

    def test_direct_child_and_independent_terminal_evidence(self):
        self.reserve()
        self.return_worker()
        self.assertFalse(self.store.record_lineage(self.mid,self.wid2,self.policy,branch=self.branch,
            identity={"sha":NEXT,"tree":"f"*40,"parents":[BASE]}))
        self.assertFalse(self.store.record_lineage(self.mid,self.wid2,self.policy,branch=self.branch,
            identity={"sha":NEXT,"tree":"d"*40,"parents":[HEAD]}))
        self.assertTrue(self.store.record_lineage(self.mid,self.wid2,self.policy,branch=self.branch,
            identity={"sha":NEXT,"tree":"f"*40,"parents":[HEAD]}))
        self.work.finalize(self.wid2,"completed",1,"done",result=self.report(NEXT))
        self.store.finish_second_task(self.mid,work_status="completed")
        self.assertEqual(self.store.collect_results(lambda _:None),1)
        m=self.store.latest(self.policy)
        self.assertEqual(m["work_result"],self.first)
        self.assertEqual(m["second_task"]["result"]["commit_sha"],NEXT)
        self.assertEqual(m["second_task"]["result"]["lineage_status"],"verified")
        self.assertEqual(m["integration"]["head_sha"],NEXT)
        self.assertEqual(len(m["integration"]["lineage"]),2)
        self.assertEqual(m["worker_turns"][-1]["state"],"report_returned")
        self.assertEqual(self.store.collect_results(lambda _:None),0)
        self.assertIsNone(self.store.claim_review(self.policy))
        self.assertIsNone(self.store.reserve_second_task(self.policy,FACTS))

    def test_missing_lineage_never_advances(self):
        self.reserve()
        self.return_worker()
        self.work.finalize(self.wid2,"completed",1,"done",result=self.report(NEXT))
        self.store.finish_second_task(self.mid,work_status="completed")
        self.store.collect_results(lambda _:None)
        m=self.store.latest(self.policy)
        self.assertEqual(m["second_task"]["result"]["lineage_status"],"unverified")
        self.assertEqual(m["integration"]["head_sha"],HEAD)
        self.assertEqual(m["integration"]["state"],"unverified")

    def test_restart_reserved_no_replay(self):
        self.reserve()
        s=MissionStore(self.journal,clock=lambda:self.now)
        s.recover_second_tasks(enabled=True)
        self.assertEqual(s.latest(self.policy)["second_task"]["state"],"interrupted")
        self.assertFalse(s.begin_worker_turn(self.mid,self.wid2,self.policy))
        self.assertIsNone(s.reserve_second_task(self.policy,FACTS))

    def test_revoked_or_expired_cannot_reserve(self):
        self.assertTrue(self.arm())
        self.now=self.store.latest(self.policy)["expires_at"]
        self.assertIsNone(self.store.reserve_second_task(self.policy,FACTS))
        self.assertEqual(self.store.latest(self.policy)["used_tasks"],1)

    def test_prompt_exact_existing_parent(self):
        p=developer_prompt("Repair",repo=REPO,work_id=2,branch=self.branch,
            previous_sha=HEAD,continuation_base=HEAD)
        self.assertIn("continue EXACTLY this existing",p)
        self.assertIn("Do NOT create a branch",p)
        self.assertIn(HEAD,p)
        self.assertIn("sole parent",p)
        self.assertNotIn("create EXACTLY this isolated",p)
        with self.assertRaises(ValueError):
            developer_prompt("Repair",repo=REPO,work_id=2,branch=self.branch,
                continuation_base=HEAD,fresh_branch=True)

    def host(self):
        h=Mock()
        h.missions,h.work=self.store,self.work
        h.control=ControlState(str(self.root/"control.json"))
        h._run_permitted.return_value=True
        h._mission_policy.return_value=self.policy
        h.work_repos={"demo":REPO}
        h.work_projects={"demo":self.root}
        h._verification_capabilities.return_value={}
        h.progress=None
        h.config.chat_id=-123
        h.config.work_ci_verify=False
        h.local_tests={}
        h.workspace_root=None
        h.diagnostic_projects=h.feedback_projects=h.artifact_projects=set()
        return h

    def test_remote_mismatch_blocks_before_developer(self):
        self.reserve()
        h=self.host()
        with patch("agent_relay.verify_remote_branch",return_value=False):
            AgentRelay._run_github_work(h,(self.wid2,"demo",REPAIR["task"]),0,
                branch=self.branch,delegation="direct",human_request="CLI",mission_id=self.mid,
                continuation_base=HEAD,predecessor=self.first)
        h._background.run.assert_not_called()
        self.assertEqual(self.work.feedback_snapshot(self.wid2)["status"],"failed")
        self.assertEqual(self.store.latest(self.policy)["worker_turns"][-1]["state"],"reserved")

    def test_host_valid_continuation_one_call(self):
        self.reserve()
        h=self.host()
        h._background.run.return_value=DeveloperReport("ready",REPO,self.branch,NEXT,"report",
            {"route":"none","reason":"fixture"},[])
        with patch("agent_relay.verify_remote_branch",return_value=True) as verify, \
             patch("agent_relay.read_commit_identity",return_value={
                 "sha":NEXT,"tree":"f"*40,"parents":[HEAD]}):
            AgentRelay._run_github_work(h,(self.wid2,"demo",REPAIR["task"]),0,
                branch=self.branch,delegation="direct",human_request="CLI",mission_id=self.mid,
                continuation_base=HEAD,predecessor=self.first)
        h._background.run.assert_called_once()
        self.assertEqual(h._background.run.call_args.kwargs["continuation_base"],HEAD)
        self.assertEqual(h._background.run.call_args.kwargs["previous_sha"],HEAD)
        self.assertEqual(verify.call_count,3)
        self.assertEqual(self.work.feedback_snapshot(self.wid2)["status"],"completed")

    def test_host_wrong_parent_rejected(self):
        self.reserve()
        h=self.host()
        h._background.run.return_value=DeveloperReport("ready",REPO,self.branch,NEXT,"report",
            {"route":"none","reason":"fixture"},[])
        with patch("agent_relay.verify_remote_branch",return_value=True), \
             patch("agent_relay.read_commit_identity",return_value={
                 "sha":NEXT,"tree":"f"*40,"parents":[BASE]}):
            AgentRelay._run_github_work(h,(self.wid2,"demo",REPAIR["task"]),0,
                branch=self.branch,delegation="direct",human_request="CLI",mission_id=self.mid,
                continuation_base=HEAD,predecessor=self.first)
        self.assertEqual(self.work.feedback_snapshot(self.wid2)["status"],"failed")
        self.assertEqual(len(self.store.latest(self.policy)["integration"]["lineage"]),1)
