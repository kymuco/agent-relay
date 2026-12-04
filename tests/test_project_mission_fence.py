"""NA-09.4b exact binding, selective invalidation and project-local pause."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from agent_events import EventJournal
from mission_state import MissionPolicy,MissionRequest,MissionStore
from project_kernel import ProjectKernel
from project_task_graph import TaskGraph
from project_intent import IntentInbox
from project_steering import Steering
from project_mission_fence import MissionFence


def task(k,deps=(),op="add"):
    return dict(op=op,key=k,title=k,description="Work "+k,criteria=["Check"],
        priority=70,depends_on=list(deps))


class FenceTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path=Path(t.name)/"events.db"
        self.j=EventJournal(self.path,"bot-5")
        self.now=1000
        self.m=MissionStore(self.j,clock=lambda:self.now)
        self.k=ProjectKernel(self.j,clock=lambda:self.now)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo","other":"owner/other"},-123,0)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.g=TaskGraph(self.k)
        self.i=IntentInbox(self.k)
        self.s=Steering(self.g,self.i)
        self.f=MissionFence(self.g)
        self.patch(0,[task("a"),task("b",["a"]),task("c")],3)

    def patch(self,rev,ops,msg):
        return self.g.revise(self.oid,dict(base_revision=rev,ops=ops),owner=10,policy=self.p,message_id=msg)

    def mission(self,k="a",msg=20,alias="demo",owner=10):
        return self.m.create(MissionRequest(alias,10,2,1,1,"Work "+k,("Check",)),
            owner_user_id=owner,message_id=msg,policy=self.p)

    def bind(self,m,k="a",rev=1,msg=21):
        return self.f.bind(self.oid,k,m["mission_id"],rev,owner=10,policy=self.p,message_id=msg)

    def latest(self):
        return self.m.latest(self.p)

    def steer(self,k,rev,msg=32):
        iid=self.i.receive("demo","New requirement",raw="New requirement",owner=10,policy=self.p,
            message_id=30,update_id=100)
        self.i.classify(iid,"requirement","New requirement",raw="classify",owner=10,policy=self.p,
            message_id=31,update_id=101)
        self.s.apply(self.oid,iid,rev,0,[k],owner=10,policy=self.p,message_id=msg)

    def test_f01_exact_binding_and_unrelated_revisions(self):
        m=self.mission()
        self.assertEqual(self.bind(m),m["mission_id"])
        self.assertEqual(self.bind(m),m["mission_id"])
        self.patch(1,[task("c",op="revise")],4)
        self.assertEqual(self.latest()["status"],"active")
        self.patch(2,[task("a",op="revise")],5)
        self.assertEqual(self.latest()["end_reason"],"project_task_contract_changed")
        self.assertEqual(self.latest()["goal"],"Work a")

    def test_f02_steering_invalidates_bound_mission_atomically(self):
        m=self.mission()
        self.bind(m)
        self.steer("a",1)
        with self.k.transaction() as db:
            self.assertEqual(db.execute("SELECT status,end_reason FROM missions WHERE mission_id=?",(m["mission_id"],)).fetchone(),
                ("invalidated","project_task_contract_changed"))
        self.assertFalse(self.m.begin_worker_turn(m["mission_id"],1,self.p))
        self.s.review(self.oid,"a",2,1,"Rechecked",owner=10,policy=self.p,message_id=33)
        self.assertEqual(self.latest()["status"],"invalidated")

    def test_f03_unrelated_steering_preserves_bound_mission(self):
        m=self.mission("c")
        self.bind(m,"c")
        self.steer("a",1)
        self.assertEqual(self.latest()["status"],"active")

    def test_f04_dependency_hold_fences_descendant(self):
        self.patch(1,[dict(op="accept",key="a",reason="Reviewed")],4)
        m=self.mission("b")
        self.bind(m,"b",2)
        self.steer("a",2)
        self.assertEqual(self.latest()["end_reason"],"project_task_contract_changed")

    def test_f05_scope_and_stale_binding_rejected(self):
        m=self.mission("c")
        for k,rev in (("a",1),("b",1),("c",0)):
            with self.assertRaises(ValueError):
                self.bind(m,k,rev)
        self.bind(m,"c")
        with self.assertRaises(ValueError):
            self.bind(m,"c",1,22)

    def test_f06_pause_persists_and_does_not_resurrect_grant(self):
        m=self.mission()
        self.f.set_pause(self.pid,True,owner=10,policy=self.p,message_id=40)
        self.assertEqual(self.latest()["end_reason"],"project_mission_paused")
        self.m=MissionStore(EventJournal(self.path,"bot-5"),clock=lambda:self.now)
        with self.assertRaisesRegex(ValueError,"project_mission_paused"):
            self.mission(msg=41)
        other=self.mission(msg=42,alias="other")
        self.assertEqual(other["status"],"active")
        self.f.set_pause(self.pid,False,owner=10,policy=self.p,message_id=43)
        self.assertEqual(self.latest()["mission_id"],other["mission_id"])
        self.assertEqual(self.m.inspect(owner_user_id=10,mission_id=m["mission_id"])["status"],"invalidated")

    def test_f07_pause_does_not_affect_other_owner(self):
        m=self.mission(owner=11)
        self.f.set_pause(self.pid,True,owner=10,policy=self.p,message_id=40)
        self.assertEqual(self.latest()["mission_id"],m["mission_id"])
        self.assertEqual(self.latest()["status"],"active")
        with self.assertRaises(ValueError):
            self.f.set_pause(self.pid,False,owner=11,policy=self.p,message_id=41)
