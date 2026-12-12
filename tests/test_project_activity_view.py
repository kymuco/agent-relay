"""AR4a: real owner-scoped journal view, no model or GitHub calls."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import test_project_agency_admission as basic
import test_project_gateway_lifecycle as lifecycle
import test_unified_assessment as unified


class ActivityTests(TestCase):
    setUp=basic.AtomicAgencyTests.setUp
    admit=basic.AtomicAgencyTests.admit
    candidate=basic.AtomicAgencyTests.candidate
    used=basic.AtomicAgencyTests.used

    def view(self,**kw):
        from project_activity_view import activity_view
        return activity_view(self.d,self.gid,owner=kw.get("owner",10),
            policy=kw.get("policy",self.p),agent_id=kw.get("agent_id",self.j.agent_id))

    def snapshot(self):
        with self.k.transaction() as db:
            return tuple(db.iterdump())

    def test_read_only_preview_not_execution(self):
        before=self.snapshot()
        v=self.view()
        self.assertEqual(v,self.view())
        self.assertEqual(v["state"],"ready")
        self.assertEqual(v["reason"],"ready_task")
        self.assertEqual(v["next_condition"],"manual_admission")
        self.assertFalse(v["execution_authorized"])
        self.assertEqual(v["observed_at"],self.now)
        self.assertIsNone(v["current_work"])
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.used(),0)

    def test_owner_chat_agent_and_repository_mismatch_denied(self):
        for kw in (dict(owner=11),dict(policy=replace(self.p,chat_id=-999)),
                   dict(agent_id="bot-6"),
                   dict(policy=replace(self.p,projects={"demo":"owner/changed"}))):
            with self.subTest(kw=kw),self.assertRaises(ValueError):
                self.view(**kw)

    def test_exhausted_parent_does_not_hide_admitted_child(self):
        m=self.admit()
        v=self.view()
        self.assertEqual(v["state"],"working")
        self.assertEqual(v["current_work"]["stage"],"admitted")
        self.assertEqual(v["current_work"]["task_key"],"a")
        self.assertEqual(v["authority_state"],"exhausted")
        self.assertFalse(v["execution_authorized"])
        self.assertNotIn(m["mission_id"],str(v))

    def test_stored_active_but_expired_child_is_not_working(self):
        m=self.admit()
        self.now=m["expires_at"]
        before=self.snapshot()
        v=self.view()
        self.assertEqual(v["state"],"waiting")
        self.assertEqual(v["reason"],"active_mission_not_live")
        self.assertIsNone(v["current_work"])
        self.assertEqual(self.snapshot(),before)

    def test_other_objective_slot_is_not_this_work(self):
        self.admit()
        oid=self.k.objective(self.pid,"Other private goal",["Pass"],
                             owner=10,policy=self.p,message_id=5)
        self.g.revise(oid,dict(base_revision=0,ops=[dict(op="add",key="b",
            title="B",description="Other work",criteria=["Check"],priority=50,depends_on=[])]),
            owner=10,policy=self.p,message_id=6)
        self.gid=self.a.start(oid,10,0,1,owner=10,policy=self.p,message_id=7)
        v=self.view()
        self.assertEqual(v["state"],"waiting")
        self.assertEqual(v["reason"],"native_mission_slot_busy")
        self.assertIsNone(v["current_work"])
        self.assertNotIn("Work a",str(v))

    def test_pause_revoke_expiry_dominate(self):
        self.f.set_pause(self.pid,True,owner=10,policy=self.p,message_id=5)
        self.assertEqual(self.view()["state"],"paused")
        self.f.set_pause(self.pid,False,owner=10,policy=self.p,message_id=6)
        self.now=1600
        self.assertEqual(self.view()["reason"],"expired")
        self.a.revoke(self.gid,owner=10,policy=self.p,message_id=7)
        self.assertEqual(self.view()["reason"],"revoked")

    def test_unknown_reason_is_conservative(self):
        actual=self.d.preview(self.gid,owner=10,policy=self.p)
        with patch.object(self.d,"evaluate",return_value={**actual,"candidate":None,"reason":"future_reason"}):
            v=self.view()
        self.assertEqual(v["state"],"unavailable")
        self.assertEqual(v["reason"],"unrecognized_activity_state")

    def test_no_ready_work_is_idle_not_objective_complete(self):
        oid=self.k.objective(self.pid,"Empty objective",["Pass"],
                             owner=10,policy=self.p,message_id=5)
        self.gid=self.a.start(oid,10,0,1,owner=10,policy=self.p,message_id=6)
        v=self.view()
        self.assertEqual(v["state"],"idle")
        self.assertEqual(v["reason"],"no_ready_tasks")
        self.assertEqual(v["next_condition"],"new_valid_work_or_direction")
        self.assertNotIn("completed",str(v))


class ActivityResultTests(TestCase):
    defer_review=True
    make_loop=lifecycle.AgencyRemoteLifecycleTests.make_loop
    setUp=unified.UnifiedAssessmentTests.setUp
    claim=unified.UnifiedAssessmentTests.claim
    assess=unified.UnifiedAssessmentTests.assess
    task=unified.UnifiedAssessmentTests.task
    completion=unified.UnifiedAssessmentTests.completion

    def view(self):
        from project_activity_view import activity_view
        f=self.f.agency.f
        return activity_view(f.d,f.gid,owner=10,policy=self.policy,agent_id=f.j.agent_id)

    def test_negative_result_remains_visible_without_acceptance(self):
        self.assess("unknown")
        self.store.settle_agency_mission(self.policy,idle=True)
        v=self.view()
        r=v["latest_verified_result"]
        self.assertEqual(r["head_sha"],self.head)
        self.assertEqual(r["verification"],"passed")
        self.assertEqual(r["acceptance"],"not_accepted")
        self.assertEqual(r["integration"],"isolated_at_observation")
        self.assertEqual(r["assessment"],"unknown")
        self.assertNotIn(self.raw.decode(),str(v))
        self.assertNotIn("Controlled assessment",str(v))
        self.assertFalse(v["execution_authorized"])

    def test_accepted_result_is_still_isolated(self):
        self.assess()
        req=self.completion()
        self.store.finish_completion(req,self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        r=self.view()["latest_verified_result"]
        self.assertEqual(r["head_sha"],self.head)
        self.assertEqual(r["acceptance"],"accepted")
        self.assertEqual(r["integration"],"isolated_at_observation")
        self.assertEqual(r["current_remote_state"],"unknown")
