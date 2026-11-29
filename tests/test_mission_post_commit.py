"""Durable post-commit checkpoint: exact lineage, original report, no replay."""
import copy
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from agent_relay import AgentRelay
from github_work import DeveloperReport
from mission_continuation import digest
from mission_post_commit import post_commit_status
from mission_state import MissionStore
import test_mission_autonomous_dispatch as fixture
import test_mission_second_task as values

SHA=values.NEXT
TREE="f"*40
ARTIFACT=dict(source="github_repository",path="transactions.py",required=True,delivery="link")
PLAN=dict(route="none",reason="fixture")


class PostCommitTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousDispatchTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.work=self.f.store,self.f.policy,self.f.work

    def bind(self):
        self.f.f.complete()
        m=self.f.reserve()
        self.mid=m["mission_id"]
        t=m["second_task"]
        self.branch=t["branch"]
        self.wid=self.work.start(m["project"],repository=m["repository"],branch=self.branch,
            proposal_id=t["proposal_sha256"],task=t["task"],delegation="direct",mission_id=self.mid)
        self.assertTrue(self.store.bind_second_task(self.mid,self.branch,self.wid))
        self.task=t
        self.report=dict(status="ready",repository=values.REPO,branch=self.branch,
            commit_sha=SHA,summary="Developer claim only",verification=PLAN,artifacts=[ARTIFACT])
        self.identity=dict(sha=SHA,tree=TREE,parents=[values.HEAD])
        return m

    def lineage(self,report=None,policy=None):
        return self.store.record_lineage(self.mid,self.wid,policy or self.policy,branch=self.branch,
            identity=self.identity,developer_report=self.report if report is None else report)

    def returned(self):
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.store.record_worker_return(self.mid,second=True)

    def test_atomic_report_and_lineage_then_restart(self):
        before=self.bind()
        self.returned()
        self.assertTrue(self.lineage())
        current=self.store.latest(self.policy)
        item=current["post_commits"][0]
        cp=item["checkpoint"]
        self.assertEqual(cp["developer_report"],self.report)
        self.assertEqual(cp["work_id"],self.wid)
        self.assertEqual(cp["task_no"],2)
        self.assertEqual(cp["commit_sha"],SHA)
        self.assertEqual(cp["tree_sha"],TREE)
        self.assertEqual(cp["proposal_sha256"],self.task["proposal_sha256"])
        self.assertEqual(cp["predecessor_event_id"],before["work_result"]["event_id"])
        self.assertEqual(cp["predecessor_result_sha256"],digest(before["work_result"]))
        self.assertEqual(item["checkpoint_sha256"],digest(cp))
        self.assertEqual(current["integration"]["lineage"][-1]["commit_sha"],SHA)
        self.assertEqual(current["integration"]["head_sha"],values.HEAD)
        self.assertIsNone(current["second_task"]["result"])
        self.assertFalse(self.lineage())
        self.assertIsNone(item["failure"])
        restarted=MissionStore(self.f.f.journal,clock=lambda:self.f.f.now)
        restarted.recover_second_tasks(enabled=True)
        after=restarted.latest(self.policy)
        self.assertEqual(after["post_commits"],current["post_commits"])
        self.assertEqual(after["second_task"]["state"],"interrupted")
        self.assertIsNone(restarted.reserve_autonomous_second(self.policy,self.f.f.facts))
        self.assertIn("incomplete",post_commit_status(after))

    def test_reject_bad_report_without_partial_proof(self):
        self.bind()
        self.returned()
        for key,value in (("commit_sha","0"*40),("branch","main"),("repository","other/repo"),
                          ("artifacts",[dict(ARTIFACT,path="../secret")]),
                          ("verification",{"route":"made_up","reason":"no"})):
            with self.subTest(key=key):
                self.assertFalse(self.lineage(dict(self.report,**{key:value})))
                current=self.store.latest(self.policy)
                self.assertNotIn("post_commits",current)
                self.assertEqual(len(current["integration"]["lineage"]),1)
        self.assertTrue(self.lineage())

    def test_no_report_before_worker_return_or_after_generation_change(self):
        self.bind()
        self.assertFalse(self.lineage())
        self.returned()
        self.assertFalse(self.lineage(policy=replace(self.policy,generation=1)))
        self.assertNotIn("post_commits",self.store.latest(replace(self.policy,generation=1)))

    def test_legacy_lineage_is_not_reconstructed(self):
        self.bind()
        self.returned()
        self.assertTrue(self.store.record_lineage(self.mid,self.wid,self.policy,
            branch=self.branch,identity=self.identity))
        m=self.store.latest(self.policy)
        self.assertNotIn("post_commits",m)
        self.assertIn("legacy_lineage_only",post_commit_status(m))
        self.assertIn(SHA,post_commit_status(m))
        self.assertFalse(self.store.record_post_commit_failure(self.mid,self.wid,
            stage="artifact declarations",error_type="ValueError"))

    def test_failure_separate_bounded_first_observation(self):
        self.bind()
        self.returned()
        self.assertTrue(self.lineage())
        original=self.store.latest(self.policy)["post_commits"][0]
        self.assertFalse(self.store.record_post_commit_failure(self.mid,self.wid,
            stage="raw untrusted text",error_type="ValueError"))
        self.assertTrue(self.store.record_post_commit_failure(self.mid,self.wid,
            stage="mission artifact accumulation",error_type="ValueError"))
        self.assertFalse(self.store.record_post_commit_failure(self.mid,self.wid,
            stage="local test execution",error_type="OSError"))
        item=self.store.latest(self.policy)["post_commits"][0]
        self.assertEqual(item["checkpoint"],original["checkpoint"])
        self.assertEqual(item["checkpoint_sha256"],original["checkpoint_sha256"])
        self.assertEqual(item["failure"]["stage"],"mission_artifact_accumulation")
        self.assertEqual(item["failure"]["reason"],"invalid_value")

    def run_host(self,fail=False):
        self.bind()
        h=self.f.host()
        h._background.run.return_value=DeveloperReport("ready",values.REPO,self.branch,
            SHA,self.report["summary"],PLAN,[ARTIFACT] if fail else [])
        with patch("agent_relay.verify_remote_branch",return_value=True), \
             patch("agent_relay.read_commit_identity",return_value=self.identity), \
             patch("agent_relay.merge_mission_required",
                   side_effect=ValueError("private raw diagnostic") if fail else None,
                   return_value=[]):
            AgentRelay._run_github_work(h,(self.wid,"demo",self.task["task"]),0,
                branch=self.branch,delegation="direct",mission_id=self.mid,
                continuation_base=values.HEAD,predecessor=self.store.latest(self.policy)["work_result"],
                human_request="CLI")
        h._background.run.assert_called_once()
        h.mission_cognition.turn.assert_not_called()
        snap=self.work.feedback_snapshot(self.wid)
        self.assertEqual(snap["status"],"failed" if fail else "completed")
        self.store.finish_second_task(self.mid,work_status=snap["status"])
        self.assertEqual(self.store.collect_results(lambda _:None),1)
        return self.store.latest(self.policy)

    def test_host_failure_after_lineage_retains_report_no_new_execution(self):
        m=self.run_host(fail=True)
        item=m["post_commits"][0]
        self.assertEqual(item["checkpoint"]["developer_report"],self.report)
        self.assertEqual(item["failure"]["stage"],"mission_artifact_accumulation")
        self.assertEqual(m["second_task"]["result"]["work_status"],"failed")
        self.assertEqual(m["second_task"]["result"]["commit_sha"],"")
        self.assertEqual(m["integration"]["head_sha"],values.HEAD)
        self.assertEqual(m["integration"]["state"],"unverified")
        self.assertEqual((m["used_decisions"],m["used_tasks"],m["used_worker_turns"]),(2,2,2))
        self.assertNotIn("private raw diagnostic",str(item))
        self.assertIsNone(self.store.claim_accumulated_review(self.policy))
        self.assertIsNone(self.store.reserve_native_task(self.policy,self.f.f.facts))

    def test_host_success_binds_without_changing_historical_ledger_schema(self):
        m=self.run_host()
        self.assertEqual(m["post_commits"][0]["checkpoint"]["commit_sha"],SHA)
        self.assertIsNone(m["post_commits"][0]["failure"])
        self.assertIn("Result: bound",post_commit_status(m))
        self.assertNotIn("post_commits",m["task_ledger"][-1])
        self.assertEqual(m["integration"]["head_sha"],SHA)
        self.assertIsNotNone(self.store.claim_accumulated_review(self.policy))
