"""Factory-10.1d: real local admission/settlement, controlled providers."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

from agent_control import ControlState
from agent_events import EventJournal
from gateway_ledger import GatewayLedger
from mission_admission import AdmissionFacts
from mission_gateway import MissionGateway
from mission_state import MissionStore
from project_adaptive_planning import can_continue
from project_agency import AgencyStore
from project_agency_admission import AgencyAdmission
from project_agency_runtime import ActivityRuntime
from project_intent_cognition import digest
from project_kernel import ProjectKernel
from project_opportunities import OpportunityDiscovery
from project_standing_authority import WINDOW_LIMITS
import test_project_gateway_lifecycle as gateway_fixture
import test_mission_remote_lifecycle as lifecycle_fixture
import test_project_gateway_planning as planning_fixture


class StandingLoop(gateway_fixture.AgencyLoopFixture):
    """Reuse the actual Gateway/CI/settlement fixture with an admitted plan."""
    def make_mission(self):
        a=self.existing_agency
        out=a.tick()
        self.assertIsNotNone(out)
        self.assertEqual(out["kind"],"mission")
        self.agency=a
        store,policy=a.f.m,a.f.p
        m=store.latest(policy)
        mid=m["mission_id"]
        # Standing single-file tasks can already have a Host-direct proposal.
        # Keep the older fixture compatible with the normal cognitive lane.
        if store.claim_cognition(policy) is not None:
            store.finish_cognition(mid,policy,decision=dict(
                action="propose_task",reason="Fixture",task=m["goal"]))
        m=store.reserve_dispatch(policy,AdmissionFacts(True,False,{"status":"idle","id":0}))
        self.assertIsNotNone(m)
        wid=self.work_id
        self.assertTrue(store.bind_dispatch(mid,m["dispatch"]["branch"],wid))
        self.assertTrue(store.pin_initial_base(mid,wid,policy,base_ref="refs/heads/main",
                                               base_sha="a"*40,base_tree="b"*40))
        control=ControlState(str(a.f.j.path.parent/"control.json"))
        ledger=GatewayLedger(a.f.j,control)
        bridge=MissionGateway(store,ledger,agency_enabled=True,
            local_guard=lambda *args:self.fail("shared local guard used"),
            remote_guard=lambda *args:self.fail("shared remote guard used"))
        return SimpleNamespace(store=store,policy=policy,bridge=bridge,ledger=ledger,
            host=SimpleNamespace(control=control),claim=lambda **kw:bridge.claim(mid,wid,99,policy,**kw))


class AdaptiveTests(TestCase):
    claim=lifecycle_fixture.RemoteLifecycleTests.claim

    def setUp(self):
        self.s=planning_fixture.ScopedPlanningTests()
        self.addCleanup(self.s.doCleanups)
        self.s.setUp()
        self.a=self.s.a
        self.s.save()
        self.assertEqual(self.s.finish([planning_fixture.op("first","a.py"),
                                        planning_fixture.op("second","src/b.py")]),"applied")
        self.a.f.oid=self.s.oid
        self.a.f.gid=self.s.gid
        self.work_id=42
        lifecycle_fixture.RemoteLifecycleTests.setUp(self)

    def make_loop(self):
        f=StandingLoop()
        self.addCleanup(f.doCleanups)
        f.existing_agency=self.a
        f.work_id=self.work_id
        f.setUp()
        return f

    def preview(self):
        f=self.a.f
        return f.d.preview(self.s.gid,owner=10,policy=f.p)

    def used(self):
        f=self.a.f
        return f.a.show(self.s.gid,owner=10,policy=f.p)["used"]

    def context(self):
        f=self.a.f
        with f.k.transaction() as db:
            return f.l._context(db,self.s.oid,10,f.p)

    def complete(self):
        r=self.store.finish_completion(self.claim(),self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(r["state"],"completed")

    def finish_replan(self,*,valid=True):
        f=self.a.f
        r=self.a.tick()
        self.assertEqual(r["kind"],"plan")
        claim=f.l.claim(f.p)
        self.assertIsNotNone(claim)
        self.assertTrue(f.l.record_source(claim,f.p,self.s.source))
        decision=dict(request_sha256=claim["request_sha256"],reason="No new useful work",
                      source_sha256=self.s.sha if valid else "0"*64,ops=[])
        self.assertTrue(f.l.finish(claim,f.p,decision=decision,cid="replan-"+r["operation_id"]))
        return f.l.status(claim["id"],owner=10,policy=f.p)["state"]

    def test_intermediate_worker_evidence_not_a_new_signal(self):
        f=self.a.f
        ctx=self.context()
        self.assertGreater(ctx["knowledge"]["recent_results"]["total"],
                           self.s.c["context"]["knowledge"]["recent_results"]["total"])
        self.assertNotEqual(digest(ctx),digest(self.s.c["context"]))
        with f.k.transaction() as db:
            self.assertEqual(digest(f.d._plan_signal(db,self.s.oid,ctx)),
                             self.s.c["agency_origin"]["opportunity"])
        self.assertEqual(self.preview()["reason"],"active_mission_settlement_pending")
        self.assertIsNone(self.a.tick())
        self.assertEqual(self.used(),{"plan":1,"mission":1})

    def test_two_tasks_two_plans_then_idle(self):
        self.complete()
        v=self.preview()
        self.assertEqual(v["reason"],"ready_task_continuation")
        self.assertEqual(v["candidate"]["task_key"],"second")
        self.assertEqual(self.used(),{"plan":1,"mission":1})
        self.work_id=43
        lifecycle_fixture.RemoteLifecycleTests.setUp(self)
        self.assertEqual(self.preview()["reason"],"active_mission_settlement_pending")
        self.assertIsNone(self.a.tick())
        self.complete()
        self.assertEqual(self.finish_replan(),"no_change")
        self.assertEqual(self.used(),{"plan":2,"mission":2})
        self.assertEqual(self.preview()["reason"],"no_ready_tasks")
        self.assertIsNone(self.a.tick())
        self.assertEqual({t["state"] for t in self.s.view()["tasks"]},{"accepted"})

    def test_negative_settlement_requires_replan(self):
        self.store.revoke(self.mid,owner_user_id=10,policy=self.policy)
        self.assertEqual(self.preview()["candidate"]["kind"],"plan")
        self.assertEqual(self.used(),{"plan":1,"mission":1})
        self.assertEqual(self.finish_replan(),"no_change")
        self.assertEqual(self.preview()["candidate"]["task_key"],"second")

    def test_owner_note_changes_direction(self):
        self.complete()
        f=self.a.f
        f.n.remember(f.pid,dict(base_revision=0,kind="decision",title="New constraint",
                     body="Reconsider the remaining work"),owner=10,policy=f.p,message_id=100)
        self.assertEqual(self.preview()["candidate"]["kind"],"plan")
        self.assertEqual(self.finish_replan(valid=False),"failed")
        self.assertEqual(self.preview()["reason"],"continuous_plan_not_admitted")
        self.assertIsNone(self.a.tick())
        self.assertEqual(self.used(),{"plan":2,"mission":1})

    def test_owner_graph_change_requires_replan(self):
        self.complete()
        f=self.a.f
        rev=self.s.view()["revision"]
        edit=planning_fixture.op("second","src/b.py",action="revise")
        edit["description"]="Changed owner task"
        f.g.revise(self.s.oid,dict(base_revision=rev,ops=[edit]),
                   owner=10,policy=f.p,message_id=100)
        self.assertEqual(self.preview()["candidate"]["kind"],"plan")

    def test_continuation_recomputed_after_restart(self):
        self.complete()
        f=self.a.f
        j=EventJournal(f.j.path,"bot-5")
        k=ProjectKernel(j,clock=lambda:f.now)
        a=AgencyStore(k)
        m=MissionStore(j,clock=lambda:f.now)
        d=OpportunityDiscovery(a,f.l)
        r=ActivityRuntime(d,AgencyAdmission(d,m))
        out=r.tick(f.p,plan_idle=True,mission_idle=True)
        self.assertEqual(out["kind"],"mission")
        self.assertEqual(m.latest(f.p)["agency_origin"]["task_key"],"second")
        self.assertIsNone(r.tick(f.p,plan_idle=True,mission_idle=True))

    def test_revoked_or_changed_scope_never_continues(self):
        self.complete()
        f=self.a.f
        p=replace(f.p,agency_gateway_projects=frozenset())
        self.assertIsNone(self.a.tick(p))
        f.a.revoke(self.s.gid,owner=10,policy=f.p,message_id=100)
        self.assertIsNone(self.a.tick())

    def test_receipt_and_nonacceptance_graph_delta_fail_closed(self):
        self.complete()
        f=self.a.f
        with f.k.transaction(write=True) as db:
            grant=f.a._view(db,f.a._row(db,self.s.gid),f.p,f.now)["grant"]
            ctx=f.l._context(db,self.s.oid,10,f.p)
            self.assertTrue(can_continue(db,grant,ctx))
            bad=deepcopy(ctx)
            bad["revision"]+=1
            self.assertFalse(can_continue(db,grant,bad))
            db.execute("UPDATE project_planning_sources SET body='{}' WHERE request_id=?",
                       (self.s.c["id"],))
            self.assertFalse(can_continue(db,grant,ctx))
        self.assertEqual(self.preview()["candidate"]["kind"],"plan")

    def test_exhausted_planning_budget_does_not_bypass_new_direction(self):
        self.complete()
        f=self.a.f
        # Profile-wide capacity includes debits from other objectives and
        # revoked parents. Exercise that primitive, not provider work.
        other=f.k.objective(f.pid,"Other objective",["Pass"],owner=10,policy=f.p,message_id=100)
        other_grant=f.a.start_standing(other,self.a.sha,owner=10,policy=f.p,
                                       message_id=101,planning=True)
        with f.k.transaction(write=True) as db:
            for i in range(WINDOW_LIMITS["plan"]-1):
                self.assertIsNotNone(f.a.reserve(db,other_grant,"plan",f"{i+100:064x}",f.p))
        f.a.revoke(other_grant,owner=10,policy=f.p,message_id=102)
        self.assertEqual(self.preview()["reason"],"ready_task_continuation")
        f.n.remember(f.pid,dict(base_revision=0,kind="decision",title="New constraint",
                     body="Require reconsideration"),owner=10,policy=f.p,message_id=103)
        self.assertEqual(self.preview()["reason"],"continuous_plan_not_admitted")
        self.assertIsNone(self.a.tick())
