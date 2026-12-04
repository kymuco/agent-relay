"""Continuous runtime uses real local admission, synthetic model/worker observations."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
import threading
import test_project_agency_admission as fixture
from project_agency_runtime import ActivityRuntime
from project_agency import RUNTIME_POLICY
from project_agency_admission import AgencyAdmission
from project_opportunities import OpportunityDiscovery
from project_agency import AgencyStore
from project_kernel import ProjectKernel
from agent_events import EventJournal
from agent_control import ControlState
from agent_relay import AgentRelay


class RuntimeTests(TestCase):
    def setUp(self):
        self.f=fixture.AtomicAgencyTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.p=replace(self.f.p,agency_runtime_enabled=True,agency_evidence_projects=frozenset({"demo"}))
        self.runtime=ActivityRuntime(self.f.d,self.f.ad)

    def new(self,plans=1,missions=1):
        self.f.a.revoke(self.f.gid,owner=10,policy=self.f.p,message_id=10)
        self.f.gid=self.f.a.start(self.f.oid,10,plans,missions,owner=10,policy=self.f.p,message_id=11,automatic=True)
        return self.f.gid

    def tick(self,plan=True,mission=True):
        return self.runtime.tick(self.f.p,plan_idle=plan,mission_idle=mission)

    def finish_plan(self,ops=()):
        c=self.f.l.claim(self.f.p)
        self.assertIsNotNone(c)
        self.f.l.finish(c,self.f.p,decision=dict(request_sha256=c["request_sha256"],
            reason="Fixture",ops=list(ops)),cid="fresh")
        return c

    def test_rt01_old_allowance_never_automatically_admitted(self):
        self.assertIsNone(self.tick())
        self.assertEqual(self.f.used(),0)
        self.assertIsNone(self.f.m.latest(self.f.p))

    def test_rt02_mixed_allowance_plan_then_mission_once(self):
        self.new()
        out=self.tick()
        self.assertEqual(out["kind"],"plan")
        self.assertIsNone(self.tick())
        self.finish_plan()
        out=self.tick()
        self.assertEqual(out["kind"],"mission")
        self.assertFalse(out["execution_observed"])
        m=self.f.m.latest(self.f.p)
        self.assertEqual(m["agency_origin"]["runtime_policy"],RUNTIME_POLICY)
        self.assertEqual(m["mission_id"],out["operation_id"])
        self.assertIsNone(self.tick())
        self.assertEqual(self.f.used(),1)

    def test_rt03_plan_failure_blocks_unreviewed_mission(self):
        self.new()
        self.tick()
        c=self.f.l.claim(self.f.p)
        self.f.l.finish(c,self.f.p,permitted=False)
        self.assertIsNone(self.tick())
        self.assertIsNone(self.f.m.latest(self.f.p))
        self.assertEqual(self.f.used(),0)

    def test_rt04_busy_lane_and_disable(self):
        self.new(plans=0)
        self.assertIsNone(self.tick(mission=False))
        self.assertEqual(self.f.used(),0)
        self.tick()
        p=replace(self.f.p,agency_runtime_enabled=False)
        self.assertEqual(self.f.m.latest(p)["end_reason"],"agency_runtime_disabled")
        self.assertIsNone(self.runtime.tick(p,plan_idle=True,mission_idle=True))

    def test_rt05_restart_no_duplicate_and_deadline(self):
        self.new(plans=0)
        self.tick()
        k=ProjectKernel(EventJournal(self.f.j.path,"bot-5"),clock=lambda:self.f.now)
        a=AgencyStore(k)
        d=OpportunityDiscovery(a,self.f.l)
        self.runtime=ActivityRuntime(d,AgencyAdmission(d,self.f.m))
        self.assertIsNone(self.tick())
        self.f.now+=600
        self.assertIsNone(self.tick())
        self.assertEqual(self.f.used(),1)

    def test_rt06_explicit_policy_and_scope_required(self):
        self.f.a.revoke(self.f.gid,owner=10,policy=self.f.p,message_id=10)
        for p in (replace(self.f.p,agency_runtime_enabled=False),
                  replace(self.f.p,agency_evidence_projects=frozenset())):
            with self.assertRaises(ValueError):
                self.f.a.start(self.f.oid,10,0,1,owner=10,policy=p,message_id=11,automatic=True)
        self.assertIsNotNone(self.f.a.start(self.f.oid,10,1,0,owner=10,
            policy=replace(self.f.p,agency_evidence_projects=frozenset()),message_id=11,automatic=True))

    def test_rt07_metadata_only_change_does_not_repeat_attempt(self):
        self.new(plans=0,missions=2)
        m=self.tick()
        self.f.m.revoke(m["operation_id"],owner_user_id=10,policy=self.f.p)
        self.f.g.revise(self.f.oid,dict(base_revision=1,ops=[dict(op="revise",key="a",title="Renamed",
            description="Work a",criteria=["Check"],priority=99,depends_on=[])]),
            owner=10,policy=self.f.p,message_id=12)
        self.assertIsNone(self.tick())
        self.assertEqual(self.f.used(),1)

    def test_rt08_host_control_and_busy_worker(self):
        self.new(plans=0)
        h=object.__new__(AgentRelay)
        h.project_agency_runtime=self.runtime
        h.control=ControlState(str(self.f.j.path.parent/"control.json"))
        h._shutdown=threading.Event()
        h._native_worker_lock=threading.Lock()
        h._mission_thread=None
        h.mission_cognition=Mock()
        h.config=SimpleNamespace(action_mode="execute",work_executor="github")
        h.work=Mock()
        h.work.admission_snapshot.return_value=dict(status="running")
        h._mission_policy=lambda generation:replace(self.f.p,generation=generation)
        h._tick_agency_runtime()
        self.assertEqual(self.f.used(),0)
        h.work.admission_snapshot.return_value=dict(status="completed")
        h.control.stop()
        h._tick_agency_runtime()
        self.assertEqual(self.f.used(),0)
        h.control.resume()
        h._tick_agency_runtime()
        self.assertEqual(self.f.used(),0)
        h.work.start.assert_not_called()

    def test_rt09_fair_order_across_objectives(self):
        self.new(plans=2,missions=0)
        oid=self.f.k.objective(self.f.pid,"Second",["Pass"],owner=10,policy=self.f.p,message_id=12)
        other=self.f.a.start(oid,10,1,0,owner=10,policy=self.f.p,message_id=13,automatic=True)
        self.assertEqual(self.tick()["grant_id"],self.f.gid)
        self.finish_plan()
        self.f.n.remember(self.f.pid,dict(base_revision=0,kind="decision",title="Choice",body="Changed"),
            owner=10,policy=self.f.p,message_id=14)
        self.assertEqual(self.tick()["grant_id"],other)
