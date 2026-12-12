"""AR4c controlled continuity: real journal, admission and settlement.

Provider replies and Git observations are controlled by existing fixtures.
Not a live provider run, full Host restart or usability experiment.
"""
from unittest import TestCase

from mission_state import MissionStore
from project_activity_view import activity_view
from project_agency_admission import AgencyAdmission
from project_agency_runtime import ActivityRuntime
from project_task_results import terminal_context
import test_project_gateway_admission as admission
import test_project_gateway_lifecycle as lifecycle
import test_unified_assessment as unified


class ContinuityAcceptanceTests(TestCase):
    defer_review=True
    claim=unified.UnifiedAssessmentTests.claim
    assess=unified.UnifiedAssessmentTests.assess
    completion=unified.UnifiedAssessmentTests.completion

    def setUp(self):
        self.a=admission.RemoteAgencyTests()
        self.addCleanup(self.a.doCleanups)
        self.a.setUp()
        f=self.a.f
        f.g.revise(f.oid,dict(base_revision=2,ops=[dict(op="add",key="b",
            title="B",description="Work b",criteria=["Check"],priority=40,
            depends_on=[],gateway_paths=["src/b.py"])]),
            owner=10,policy=f.p,message_id=15)
        self.gid=f.a.start_standing(f.oid,self.a.sha,owner=10,
            policy=f.p,message_id=13,planning=False)
        f.gid=self.gid
        self.cycle=0

    def make_loop(self):
        f=lifecycle.AgencyLoopFixture()
        self.addCleanup(f.doCleanups)
        f.existing_agency=self.a
        f.expect_direct_task=True
        f.work_id=42+self.cycle
        f.setUp()
        return f

    def begin(self):
        unified.UnifiedAssessmentTests.setUp(self)
        self.assertEqual(self.store.latest(self.policy)["agency_origin"]["grant_id"],self.gid)
        self.assertEqual(self.store.latest(self.policy)["agency_origin"]["task_key"],
                         ("a","b")[self.cycle])
        self.assertEqual(self.store.latest(self.policy)["review"]["state"],"ready")

    def complete(self):
        self.assess()
        req=self.completion()
        self.assertIsNotNone(req)
        result=self.store.finish_completion(req,self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(result["state"],"completed")
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],2)
        return result

    def view(self):
        f=self.a.f
        return activity_view(f.d,self.gid,owner=10,policy=f.p,agent_id=f.j.agent_id)

    def reopen_store(self):
        # Reopen actual persisted mission state, not an in-memory replacement
        # of terminal results. The controlled Host and planner remain fixtures.
        f=self.a.f
        f.m=MissionStore(f.j,clock=lambda:f.now)
        f.ad=AgencyAdmission(f.d,f.m)
        self.a.runtime=ActivityRuntime(f.d,f.ad)

    def assert_budget(self,missions):
        f=self.a.f
        v=f.a.show(self.gid,owner=10,policy=f.p)
        self.assertEqual(v["used"],{"plan":0,"mission":missions})
        self.assertIsNone(v["grant"]["expires_at"])
        self.assertFalse(v["grant"]["merge_allowed"])

    def history(self):
        f=self.a.f
        with f.k.transaction() as db:
            p,_=f.a._objective(db,f.oid,10,f.p)
            return terminal_context(db,f.oid,p,10,f.p.chat_id,f.j.agent_id)["items"]

    def test_two_accepted_isolated_results_same_standing_grant(self):
        self.begin()
        first=self.complete()
        head,mid,branch=self.head,self.mid,self.b.grant.branch
        self.assertEqual(self.view()["latest_verified_result"]["acceptance"],"accepted")
        self.assertEqual(self.view()["state"],"ready")
        self.assert_budget(1)
        self.reopen_store()
        self.assertEqual(self.a.f.m.latest(self.a.f.p)["completion"]["completion_sha256"],
                         first["completion_sha256"])
        self.cycle=1
        self.begin()
        self.assertNotEqual(self.mid,mid)
        self.assertNotEqual(self.b.grant.branch,branch)
        self.assertNotEqual(self.head,head)
        self.assertEqual(self.b.grant.paths,("src/b.py",))
        self.complete()
        self.assert_budget(2)
        self.assertEqual({r["remote_result"]["head_sha"] for r in self.history()},{head,self.head})
        self.assertTrue(all(r["remote_result"]["integrated_into_base"] is False for r in self.history()))
        self.assertEqual(self.view()["state"],"idle")
        for _ in range(3):
            self.assertIsNone(self.a.tick())
        self.assert_budget(2)

    def test_unknown_result_preserved_and_independent_work_can_continue(self):
        self.begin()
        head=self.head
        self.assess("unknown")
        self.assertIsNone(self.completion())
        out=self.store.settle_agency_mission(self.policy,idle=True)
        self.assertEqual(out["reason"],"agency_remote_criteria_not_satisfied")
        self.assertEqual(self.view()["latest_verified_result"]["acceptance"],"not_accepted")
        self.assertEqual(self.view()["latest_verified_result"]["assessment"],"unknown")
        self.reopen_store()
        self.cycle=1
        self.begin()
        self.assertEqual(self.b.grant.paths,("src/b.py",))
        self.complete()
        self.assert_budget(2)
        items={x["task_key"]:x for x in self.history()}
        self.assertEqual(items["a"]["artifact"]["head_sha"],head)
        self.assertEqual(items["a"]["artifact"]["acceptance"],"not_accepted")
        self.assertEqual(items["b"]["remote_result"]["head_sha"],self.head)
        self.assertIsNone(self.a.tick())

    def test_revocation_between_results_survives_reopen(self):
        self.begin()
        self.complete()
        f=self.a.f
        f.a.revoke(self.gid,owner=10,policy=f.p,message_id=16)
        self.reopen_store()
        self.assertEqual(self.view()["state"],"stopped")
        self.assertEqual(self.view()["reason"],"revoked")
        self.assertEqual(self.view()["latest_verified_result"]["acceptance"],"accepted")
        self.assertIsNone(self.a.tick())
        self.assert_budget(1)
        tasks=f.g.snapshot(f.oid,owner=10,policy=f.p)["tasks"]
        self.assertEqual({x["key"]:x["state"] for x in tasks},{"a":"accepted","b":"open"})
