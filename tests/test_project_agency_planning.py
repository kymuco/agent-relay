"""NA-09.6c2 parent-bound planning admission and no implicit retry."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from agent_events import EventJournal
from mission_state import MissionPolicy,MissionStore
from project_kernel import ProjectKernel
from project_task_graph import TaskGraph
from project_intent import IntentInbox
from project_steering import Steering
from project_mission_fence import MissionFence
from project_knowledge import ProjectKnowledge
from project_planning import PlanningLane
from project_agency import AgencyStore
from project_opportunities import OpportunityDiscovery
from project_agency_planning import admit


class AgencyPlanningTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.now=1000
        self.j=EventJournal(Path(t.name)/"events.db","bot-5")
        self.m=MissionStore(self.j,clock=lambda:self.now)
        self.k=ProjectKernel(self.j,clock=lambda:self.now)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0,
            project_agency_enabled=True)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.g=TaskGraph(self.k)
        self.i=IntentInbox(self.k)
        self.s=Steering(self.g,self.i)
        self.f=MissionFence(self.g)
        self.n=ProjectKnowledge(self.k)
        self.send=Mock()
        self.l=PlanningLane(self.g,self.i,Mock(),self.send,SimpleNamespace(main_id="main",get=lambda k:k))
        self.a=AgencyStore(self.k)
        self.d=OpportunityDiscovery(self.a,self.l)
        self.gid=self.a.start(self.oid,10,1,0,owner=10,policy=self.p,message_id=3)

    def candidate(self):
        return self.d.preview(self.gid,owner=10,policy=self.p)["candidate"]

    def admit(self,c=None,policy=None,owner=10):
        c=self.candidate() if c is None else c
        return admit(self.d,self.gid,c["opportunity"],c["context_sha256"],owner=owner,policy=policy or self.p)

    def used(self):
        return self.a.show(self.gid,owner=10,policy=self.p)["used"]["plan"]

    def status(self,rid):
        return self.l.status(rid,owner=10,policy=self.p)

    def finish(self,c,ops=None):
        return self.l.finish(c,self.p,decision=dict(request_sha256=c["request_sha256"],reason="Useful",
            ops=ops if ops is not None else []),cid="fresh")

    def test_ap01_atomic_queue_and_last_budget_live(self):
        candidate=self.candidate()
        rid=self.admit(candidate)
        self.assertEqual(self.used(),1)
        self.assertEqual(self.status(rid)["state"],"queued")
        self.send.assert_not_called()
        c=self.l.claim(self.p)
        self.assertEqual(c["agency_origin"]["grant_id"],self.gid)
        self.assertTrue(self.l.live(c,self.p))
        self.finish(c,[dict(op="add",key="a",title="A",description="Work a",
            criteria=["Check"],priority=50,depends_on=[])])
        self.assertEqual(self.status(rid)["state"],"applied")
        self.assertEqual(self.status(rid)["applied_revision"],1)
        self.assertIsNone(self.m.latest(self.p))
        with self.assertRaises(ValueError):
            self.admit(candidate)
        self.assertEqual(self.used(),1)

    def test_ap02_rollback_after_debit(self):
        candidate=self.candidate()
        # Fail at the final binding insert, after request and debit insertion.
        with self.k.transaction(write=True) as db:
            db.execute("""CREATE TRIGGER fail_plan BEFORE INSERT ON project_agency_plan_bindings
                BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.admit(candidate)
        self.assertEqual(self.used(),0)
        self.assertIsNone(self.l.claim(self.p))
        with self.k.transaction(write=True) as db:
            db.execute("DROP TRIGGER fail_plan")
        self.assertIsNotNone(self.admit(candidate))

    def test_ap03_exact_context_at_claim_and_no_retry(self):
        rid=self.admit()
        self.n.remember(self.pid,dict(base_revision=0,kind="decision",title="Choice",body="Changed"),
            owner=10,policy=self.p,message_id=4)
        self.assertIsNone(self.l.claim(self.p))
        self.assertEqual(self.status(rid)["state"],"stale")
        self.assertEqual(self.used(),1)

    def test_ap04_context_change_after_claim(self):
        rid=self.admit()
        c=self.l.claim(self.p)
        self.i.receive("demo","New intent",raw="New intent",owner=10,policy=self.p,message_id=4,update_id=100)
        self.assertFalse(self.l.live(c,self.p))
        self.finish(c)
        self.assertEqual(self.status(rid)["state"],"stale")

    def test_ap05_revocation_and_pause_resume_do_not_revive(self):
        rid=self.admit()
        c=self.l.claim(self.p)
        self.f.set_pause(self.pid,True,owner=10,policy=self.p,message_id=4)
        self.f.set_pause(self.pid,False,owner=10,policy=self.p,message_id=5)
        self.assertFalse(self.l.live(c,self.p))
        self.assertFalse(self.finish(c))
        self.assertEqual(self.status(rid)["state"],"stale")
        self.n.remember(self.pid,dict(base_revision=0,kind="decision",title="Choice",body="New"),
            owner=10,policy=self.p,message_id=6)
        self.gid=self.a.start(self.oid,10,1,0,owner=10,policy=self.p,message_id=7)
        rid=self.admit()
        self.a.revoke(self.gid,owner=10,policy=self.p,message_id=8)
        self.assertEqual(self.status(rid)["state"],"stale")
        self.assertIsNone(self.l.claim(self.p))

    def test_ap06_expiry_and_disabled_policy(self):
        rid=self.admit()
        c=self.l.claim(self.p)
        self.assertFalse(self.l.live(c,replace(self.p,project_agency_enabled=False)))
        self.assertFalse(self.l.live(c,replace(self.p,generation=1)))
        self.now=1600
        self.assertFalse(self.l.live(c,self.p))
        self.finish(c)
        self.assertEqual(self.status(rid)["state"],"stale")

    def test_ap07_restart_queued_then_interrupted(self):
        rid=self.admit()
        self.l=PlanningLane(self.g,self.i,Mock(),self.send,self.l.registry)
        self.l.recover()
        c=self.l.claim(self.p)
        self.assertEqual(c["id"],rid)
        self.l.recover()
        self.assertEqual(self.status(rid)["state"],"interrupted")
        self.assertIsNone(self.l.claim(self.p))
        self.assertEqual(self.used(),1)

    def test_ap08_owner_policy_and_manual_compatibility(self):
        candidate=self.candidate()
        with self.assertRaises(ValueError):
            self.admit(candidate,owner=11)
        with self.assertRaises(ValueError):
            self.admit(candidate,policy=replace(self.p,project_agency_enabled=False))
        with self.assertRaises(ValueError):
            self.admit({**candidate,"context_sha256":"b"*64})
        self.assertEqual(self.used(),0)
        rid=self.l.request(self.oid,owner=10,policy=self.p,message_id=4)
        c=self.l.claim(replace(self.p,project_agency_enabled=False))
        self.assertNotIn("agency_origin",c)
        self.finish(c)
        self.assertEqual(self.status(rid)["state"],"no_change")
        self.assertEqual(self.used(),0)
