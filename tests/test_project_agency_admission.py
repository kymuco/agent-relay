"""NA-09.6c1 atomic parent grant, debit, child and exact binding."""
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
from project_agency_admission import AgencyAdmission


class AtomicAgencyTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.now=1000
        self.j=EventJournal(Path(t.name)/"events.db","bot-5")
        self.m=MissionStore(self.j,clock=lambda:self.now)
        self.k=ProjectKernel(self.j,clock=lambda:self.now)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0,
            execution_enabled=True,project_agency_enabled=True)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.g=TaskGraph(self.k)
        self.i=IntentInbox(self.k)
        self.s=Steering(self.g,self.i)
        self.f=MissionFence(self.g)
        self.n=ProjectKnowledge(self.k)
        self.l=PlanningLane(self.g,self.i,Mock(),Mock(),SimpleNamespace(main_id="main",get=lambda k:k))
        self.a=AgencyStore(self.k)
        self.d=OpportunityDiscovery(self.a,self.l)
        self.ad=AgencyAdmission(self.d,self.m)
        self.g.revise(self.oid,dict(base_revision=0,ops=[dict(op="add",key="a",title="A",
            description="Work a",criteria=["Check"],priority=50,depends_on=[])]),
            owner=10,policy=self.p,message_id=3)
        self.gid=self.a.start(self.oid,10,0,1,owner=10,policy=self.p,message_id=4)

    def candidate(self):
        return self.d.preview(self.gid,owner=10,policy=self.p)["candidate"]

    def admit(self,c=None,policy=None,owner=10):
        c=self.candidate() if c is None else c
        return self.ad.admit(self.gid,c["opportunity"],c["context_sha256"],owner=owner,policy=policy or self.p)

    def used(self):
        return self.a.show(self.gid,owner=10,policy=self.p)["used"]["mission"]

    def test_c01_atomic_child_and_exhausted_parent_still_live(self):
        c=self.candidate()
        m=self.admit(c)
        self.assertEqual(self.used(),1)
        self.assertEqual(m["goal"],"Work a")
        self.assertEqual(m["max_worker_turns"],1)
        self.assertEqual(m["agency_origin"]["grant_id"],self.gid)
        self.assertEqual(m["expires_at"],1540)
        self.assertEqual(self.m.latest(self.p)["status"],"active")
        self.assertEqual(self.f.status(self.pid,owner=10,policy=self.p)["bindings"][0]["mission_id"],m["mission_id"])
        with self.assertRaises(ValueError):
            self.admit(c)
        self.assertEqual(self.used(),1)

    def test_sec01b04_child_cannot_use_overbudget_parent(self):
        m=self.admit()
        with self.k.transaction(write=True) as db:
            db.execute("""INSERT INTO project_agency_debits
                (id,grant_id,objective_id,kind,opportunity,created_at)
                VALUES (?,?,?,?,?,?)""",("b"*32,self.gid,self.oid,"mission","c"*64,self.now))
        self.assertEqual(self.m.latest(self.p)["end_reason"],"agency_parent_missing")
        self.assertFalse(self.m.begin_worker_turn(m["mission_id"],1,self.p))

    def test_sec01b05_legacy_parent_digest_remains_valid(self):
        import json
        with self.k.transaction(write=True) as db:
            g=json.loads(db.execute("SELECT body FROM project_agency_grants WHERE id=?",
                (self.gid,)).fetchone()[0])
            del g["authority_contract"]
            db.execute("UPDATE project_agency_grants SET body=? WHERE id=?",
                (json.dumps(g),self.gid))
        m=self.admit()
        self.assertEqual(self.m.latest(self.p)["status"],"active")
        self.assertEqual(m["agency_origin"]["grant_id"],self.gid)

    def test_c02_rollback_on_creation_failure(self):
        c=self.candidate()
        with patch.object(self.m,"create",side_effect=RuntimeError("failure")):
            with self.assertRaises(RuntimeError):
                self.admit(c)
        self.assertEqual(self.used(),0)
        self.assertIsNone(self.m.latest(self.p))
        self.assertEqual(self.admit(c)["status"],"active")

    def test_c03_stale_scope_or_digest_no_debit(self):
        c=self.candidate()
        with self.assertRaises(ValueError):
            self.admit(c,owner=11)
        with self.assertRaises(ValueError):
            self.admit(c,policy=replace(self.p,project_agency_enabled=False))
        with self.assertRaises(ValueError):
            self.admit({**c,"context_sha256":"b"*64})
        self.n.remember(self.pid,dict(base_revision=0,kind="decision",title="Choice",body="Changed"),
            owner=10,policy=self.p,message_id=5)
        with self.assertRaises(ValueError):
            self.admit(c)
        self.assertEqual(self.used(),0)

    def test_c04_revoke_invalidates_atomically(self):
        m=self.admit()
        self.a.revoke(self.gid,owner=10,policy=self.p,message_id=5)
        with self.k.transaction() as db:
            self.assertEqual(db.execute("SELECT status,end_reason FROM missions WHERE mission_id=?",
                (m["mission_id"],)).fetchone(),("invalidated","agency_parent_revoked"))
        self.assertFalse(self.m.begin_worker_turn(m["mission_id"],1,self.p))

    def test_c05_child_deadline_not_renewable_and_restart(self):
        m=self.admit()
        self.m=MissionStore(self.j,clock=lambda:self.now)
        self.now=m["expires_at"]
        self.assertEqual(self.m.latest(self.p)["end_reason"],"agency_child_deadline")
        self.assertIsNone(self.m.renew(m["mission_id"],10,owner_user_id=10,message_id=5,policy=self.p))
        self.assertEqual(self.used(),1)

    def test_c06_disabled_feature_and_changed_generation(self):
        self.admit()
        self.assertEqual(self.m.latest(replace(self.p,project_agency_enabled=False))["end_reason"],
            "project_agency_disabled")
        self.assertEqual(self.m.latest(self.p)["status"],"invalidated")

    def test_c07_task_revision_fences_child(self):
        self.admit()
        self.g.revise(self.oid,dict(base_revision=1,ops=[dict(op="revise",key="a",title="A",
            description="New task",criteria=["Check"],priority=50,depends_on=[])]),
            owner=10,policy=self.p,message_id=5)
        self.assertEqual(self.m.latest(self.p)["end_reason"],"project_task_contract_changed")

    def test_c08_parent_expiry_no_post_expiry_revival(self):
        self.admit()
        self.now=1600
        self.assertEqual(self.m.latest(self.p)["end_reason"],"agency_parent_deadline")
        self.assertEqual(self.used(),1)
