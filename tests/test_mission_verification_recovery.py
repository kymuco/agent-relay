"""Native verification recovery: old failure remains, no new Developer."""
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from agent_relay import AgentRelay
from mission_accumulated import accumulated_checkpoint
from mission_state import MissionStore
from mission_verification_recovery import candidate
from verification_routing import admit_plan
import test_mission_autonomous_loop as fixture
import test_mission_artifact_scaling as artifacts

PARENT="1"*40
SHA="3"*40
TREE="4"*40
PLAN=dict(route="local",preset="unittest",reason="full suite")
CAPS={"local_presets":["unittest"]}
STAMP="2026-01-01T00:00:00+00:00"


class VerificationRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy,self.work=self.f.store,self.f.policy,self.f.work

    def bound(self):
        m=self.f.reserve()
        self.assertIsNotNone(m)
        t=m["task_ledger"][-1]
        wid=self.work.start(m["project"],repository=m["repository"],branch=t["branch"],
            proposal_id=t["proposal_sha256"],task=t["task"],delegation="direct",mission_id=m["mission_id"])
        self.assertTrue(self.store.bind_native_task(m["mission_id"],t["task_no"],t["branch"],wid))
        self.assertTrue(self.store.begin_worker_turn(m["mission_id"],wid,self.policy))
        self.store.record_worker_return(m["mission_id"],task_no=t["task_no"])
        return t,wid

    def observation(self,sha,wid,branch,paths,*,status="ready",passed=True,plan=PLAN):
        workspace=dict(status="prepared",commit_sha=sha,workspace_id=f"bot-5-work-{wid}-"+"a"*32,
                       reason="",observed_at=STAMP)
        execution=dict(status="passed" if passed else "failed",commit_sha=sha,
            workspace_id=workspace["workspace_id"],preset="unittest",exit_code=0 if passed else 1,
            tests_run=82,elapsed_ms=10,observed_at=STAMP)
        return dict(developer_status=status,repository=artifacts.REPO,branch=branch,commit_sha=sha,
            remote_verified=True,delegation="direct",verification=admit_plan(plan,sha,CAPS),
            workspace=workspace,execution=execution,artifacts=artifacts.resolve(paths,sha))

    def setup_failure(self,durable=False):
        self.f.second_reviewed()
        self.mid=self.f.mid
        t,wid=self.bound()
        self.assertTrue(self.store.record_lineage(self.mid,wid,self.policy,branch=t["branch"],
            identity=dict(sha=PARENT,tree="2"*40,parents=[t["base_sha"]])))
        self.work.finalize(wid,"completed",1,"done",result=self.observation(
            PARENT,wid,t["branch"],artifacts.requests(5)))
        self.store.finish_native_task(self.mid,3,work_status="completed")
        self.store.collect_results(self.work.feedback_snapshot)
        self.f.review(fixture.FOURTH)
        t,wid=self.bound()
        self.wid,self.branch=wid,t["branch"]
        kwargs={}
        if durable:
            kwargs["developer_report"]=dict(status="ready",repository=artifacts.REPO,branch=self.branch,
                commit_sha=SHA,summary="worker claim",verification=PLAN,artifacts=artifacts.requests(1,5))
        self.assertTrue(self.store.record_lineage(self.mid,wid,self.policy,branch=self.branch,
            identity=dict(sha=SHA,tree=TREE,parents=[PARENT]),**kwargs))
        self.work.finalize(wid,"failed",0,"post commit failure")
        self.store.finish_native_task(self.mid,4,work_status="failed")
        self.store.collect_results(self.work.feedback_snapshot)
        m=self.store.latest(self.policy)
        self.assertEqual(m["integration"]["state"],"unverified")
        self.original=m["task_ledger"][-1]["result"]
        return m

    def arm(self,**kw):
        args=dict(owner_user_id=10,message_id=20,policy=self.policy)
        args.update(kw)
        return self.store.arm_verification_recovery(self.mid,4,SHA,["files/file5.py"],**args)

    def claim(self):
        m=self.store.claim_verification_recovery(self.policy)
        self.assertIsNotNone(m)
        return m["verification_recoveries"][-1]

    def evidence(self,attempt,passed=True):
        cp=attempt["request"]
        return self.observation(SHA,self.wid,self.branch,cp["artifacts"],passed=passed,
            status="report_unavailable" if cp["source"]=="legacy_owner" else "ready",plan=cp["plan"])

    def finish(self,attempt,**kw):
        return self.store.finish_verification_recovery(self.mid,attempt["recovery_id"],self.policy,**kw)

    def test_legacy_explicit_recovery_preserves_original_and_reviews(self):
        before=self.setup_failure()
        self.assertIsNone(self.store.claim_verification_recovery(self.policy))
        self.assertFalse(self.arm(owner_user_id=11))
        self.assertFalse(self.store.arm_verification_recovery(self.mid,4,"9"*40,[],owner_user_id=10,
            message_id=20,policy=self.policy))
        self.assertTrue(self.arm())
        self.assertFalse(self.arm())
        attempt=self.claim()
        self.assertEqual(attempt["request"]["source"],"legacy_owner")
        self.assertEqual(len(attempt["request"]["artifacts"]),6)
        self.assertTrue(self.finish(attempt,evidence=self.evidence(attempt),remote_confirmed=True))
        after=self.store.latest(self.policy)
        self.assertEqual(after["task_ledger"][:3],before["task_ledger"][:3])
        t=after["task_ledger"][-1]
        self.assertEqual(t["result"]["recovery"]["original_terminal"],self.original)
        self.assertTrue(t["result"]["recovery"]["developer_report_missing"])
        self.assertEqual(t["result"]["result"]["developer_status"],"report_unavailable")
        self.assertEqual(t["result"]["event_id"],self.original["event_id"])
        self.assertEqual(t["work_status"],"completed")
        self.assertEqual(after["integration"]["head_sha"],SHA)
        self.assertEqual(self.work.feedback_snapshot(self.wid)["status"],"failed")
        with closing(self.f.f.f.f.journal._connect()) as db:
            self.assertEqual(db.execute("SELECT work_status FROM mission_native_tasks WHERE mission_id=? AND task_no=4",
                                       (self.mid,)).fetchone()[0],"failed")
        self.assertEqual((after["used_decisions"],after["used_tasks"],after["used_worker_turns"]),(4,4,4))
        self.assertIsNotNone(accumulated_checkpoint(after))
        final=self.f.review(fixture.FINISH)
        self.assertEqual((final["used_decisions"],final["used_tasks"],final["used_worker_turns"]),(5,4,4))
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")

    def test_durable_automatic_attempt_and_restart_no_replay(self):
        self.setup_failure(durable=True)
        attempt=self.claim()
        self.assertEqual(attempt["request"]["source"],"durable_checkpoint")
        restarted=MissionStore(self.f.f.f.f.journal,clock=lambda:self.f.f.f.f.now)
        restarted.recover_verification_attempts()
        self.assertIsNone(restarted.claim_verification_recovery(self.policy))
        self.assertEqual(restarted.latest(self.policy)["verification_recoveries"][-1]["state"],"interrupted")

    def test_passed_suite_without_final_remote_confirmation_stays_blocked(self):
        self.setup_failure()
        self.assertTrue(self.arm())
        a=self.claim()
        self.assertFalse(self.finish(a,evidence=self.evidence(a),reason="remote_mismatch"))
        after=self.store.latest(self.policy)
        self.assertEqual(after["integration"]["head_sha"],PARENT)
        self.assertEqual(after["verification_recoveries"][-1]["state"],"failed")
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertIsNone(self.store.claim_verification_recovery(self.policy))

    def test_failed_tests_not_promoted(self):
        self.setup_failure()
        self.assertTrue(self.arm())
        a=self.claim()
        self.assertFalse(self.finish(a,evidence=self.evidence(a,False),remote_confirmed=True))
        after=self.store.latest(self.policy)
        self.assertEqual(after["verification_recoveries"][-1]["evidence"]["execution"]["status"],"failed")
        self.assertEqual(after["task_ledger"][-1]["result"],self.original)

    def test_generation_fence(self):
        self.setup_failure()
        self.assertTrue(self.arm())
        a=self.claim()
        p=replace(self.policy,generation=1)
        self.assertFalse(self.store.finish_verification_recovery(self.mid,a["recovery_id"],p,
            evidence=self.evidence(a),remote_confirmed=True))
        self.assertEqual(self.store.latest(p)["verification_recoveries"][-1]["state"],"discarded")

    def test_host_recovery_exact_sha_no_developer(self):
        self.setup_failure()
        self.assertTrue(self.arm())
        h=self.f.f.f.host()
        h.bot_id=5
        h.local_tests={"demo":"unittest"}
        h.workspace_root=self.f.root
        h.artifact_projects={"demo"}
        h.config.work_timeout_seconds=30
        h._verification_capabilities.return_value=CAPS
        h._run_verification_recovery.side_effect=lambda *a:AgentRelay._run_verification_recovery(h,*a)
        plan=dict(route="local",preset="unittest",reason="Owner-authorized verification recovery")
        expected_paths=artifacts.requests(1,5)+artifacts.requests(5)
        e=self.observation(SHA,self.wid,self.branch,expected_paths,
                           status="report_unavailable",plan=plan)
        with patch("agent_relay.verify_remote_branch",return_value=True) as remote, \
             patch("agent_relay.read_commit_identity",return_value=dict(sha=SHA,tree=TREE,parents=[PARENT])), \
             patch("agent_relay.prepare_workspace",return_value=e["workspace"]) as prepare, \
             patch("agent_relay.run_local_tests",return_value=e["execution"]) as run, \
             patch("agent_relay.register_artifacts",return_value=e["artifacts"]):
            AgentRelay._tick_verification_recovery(h)
            AgentRelay._tick_verification_recovery(h)
        self.assertEqual(remote.call_count,4)
        prepare.assert_called_once()
        run.assert_called_once()
        h._background.run.assert_not_called()
        h.mission_cognition.turn.assert_not_called()
        after=self.store.latest(self.policy)
        self.assertEqual(after["integration"]["head_sha"],SHA)
        self.assertEqual(after["verification_recoveries"][-1]["state"],"observed")
        self.assertFalse(h._native_worker_lock.locked())
