"""Exact mapping from existing observed commitment; synthetic transport receipts."""
from contextlib import closing
from unittest import TestCase
from unittest.mock import Mock,patch
from types import SimpleNamespace
from dataclasses import replace
import test_project_shared_direction as fixture
from collaboration_commitments import CommitmentLedger,event,SCHEMA
from collaboration_commitment_negotiation import Negotiation,render_message
from collaboration_protocol import manifest_digest
from project_commitment_mapping import create,show,list_mappings
from project_shared_direction import SharedDirection
from project_task_graph import TaskGraph
from project_intent import IntentInbox
from project_planning import PlanningLane
from project_agency import AgencyStore


class CommitmentMappingTests(TestCase):
    def setUp(self):
        self.f=fixture.DirectionTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.a=SharedDirection(self.f.k,self.f.a.store,transport_connected=True)
        self.f.a=self.a
        self.f.prep()
        from project_direction_outbox import wire
        self.rows=[dict(remote_id=1000+uid,author_id=uid,body=wire(self.f.m,actor))
            for actor,uid in self.f.accounts.items()]
        self.a.observe_scan(self.f.pid,10,self.rows,self.f.p)
        self.ledger=CommitmentLedger(self.a.store.path,"ragna",self.f.accounts,clock=lambda:1000)
        self.neg=Negotiation(self.ledger)
        self.m=dict(schema=SCHEMA,id="b"*32,repository="owner/repo",repository_id=55,
            participants=["ragna","yuki"],goal="Develop interface",criteria=["Interface passes"],
            paths=["api.py"],created_at=900,deadline=1500,max_commitments=4,max_events=16)
        self.ledger.register(self.m,owner=10,generation=0,deadline=1500)
        with closing(self.ledger.connect()) as db,db:
            db.execute("INSERT INTO dynamic_negotiation VALUES (?,?,?,0)",(self.m["id"],b"[8]",8))
        self.cid="c"*32
        self.of=event(self.m,self.cid,"yuki","offer",payload=dict(performer="ragna",mode="development",
            goal="Implement API",criteria=["Tests pass"],paths=["api.py"],dependencies=[],
            deadline=1400,supersedes=None),event_id="d"*32)
        self.ac=event(self.m,self.cid,"ragna","accept",previous=self.of["event_id"],event_id="e"*32)
        self.record(self.of,202,2001)
        self.record(self.ac,101,2002)

    def record(self,e,author,remote):
        self.ledger.apply(e,author_id=author,repository="owner/repo",repository_id=55,generation=0,owners={10})
        with closing(self.ledger.connect()) as db,db:
            db.execute("INSERT INTO dynamic_receipts VALUES (?,?,?,?,?,?)",
                (55,remote,8,author,render_message(e,"Synthetic receipt"),e["event_id"]))

    def create(self,**changes):
        args=dict(pid=self.f.pid,direction_sha=manifest_digest(self.f.m),dynamic_id=self.m["id"],
            dynamic_sha=manifest_digest(self.m),cid=self.cid,accepted=self.ac["event_id"],
            owner=10,policy=self.f.p,message_id=3)
        args.update(changes)
        return create(self.a,**args)

    def test_cm01_atomic_exact_objective_and_replay(self):
        oid=self.create()
        self.assertEqual(self.create(),oid)
        v=show(self.a,oid,owner=10,policy=self.f.p)
        self.assertEqual(v["offer"],self.of["payload"])
        self.assertEqual(v["accept_receipt"]["event"],self.ac)
        self.assertFalse(v["execution_authorized"])
        self.assertEqual(self.f.k.show(self.f.pid,owner=10,policy=self.f.p)["objectives"][0]["goal"],"Implement API")
        with self.assertRaises(ValueError):
            self.create(message_id=4)
        self.assertEqual(len(list_mappings(self.a,self.f.pid,owner=10,policy=self.f.p)),1)

    def test_cm02_wrong_digest_scope_and_accept_id(self):
        for kw in (dict(direction_sha="0"*64),dict(dynamic_sha="0"*64),dict(accepted="f"*32),
                   dict(owner=11),dict(policy=replace(self.f.p,generation=1))):
            with self.assertRaises(ValueError):
                self.create(**kw)
        self.assertEqual(self.f.k.show(self.f.pid,owner=10,policy=self.f.p)["objective_count"],0)

    def test_cm03_missing_observation_and_stale_scan(self):
        self.a.scan_failure(self.f.pid,10,self.f.p,"conflict")
        with self.assertRaises(ValueError):
            self.create()
        self.a.observe_scan(self.f.pid,10,self.rows,self.f.p)
        with closing(self.ledger.connect()) as db,db:
            db.execute("DELETE FROM dynamic_receipts WHERE event_id=?",(self.ac["event_id"],))
        with self.assertRaises(ValueError):
            self.create()

    def test_cm04_released_commitment_cannot_map(self):
        e=event(self.m,self.cid,"ragna","release_request",previous=self.ac["event_id"],
            payload={"reason":"Stop"},event_id="f"*32)
        self.record(e,101,2003)
        with self.assertRaises(ValueError):
            self.create()

    def test_cm05_historical_mapping_survives_restart_and_no_mission_grant(self):
        oid=self.create()
        self.a=SharedDirection(self.f.k,self.a.store,transport_connected=True)
        p=replace(self.f.p,execution_enabled=True)
        agency=AgencyStore(self.f.k)
        with self.assertRaisesRegex(ValueError,"mapped_commitment_execution_not_admitted"):
            agency.start(oid,10,0,1,owner=10,policy=p,message_id=4)
        gid=agency.start(oid,10,1,0,owner=10,policy=p,message_id=5)
        self.assertIsNotNone(gid)
        graph=TaskGraph(self.f.k)
        inbox=IntentInbox(self.f.k)
        planner=PlanningLane(graph,inbox,Mock(),Mock(),SimpleNamespace(main_id="main",get=lambda k:k))
        with self.f.k.transaction() as db:
            c=planner._context(db,oid,10,p)
        self.assertEqual(c["commitment_mapping"]["offer"]["paths"],["api.py"])
        self.assertFalse(c["commitment_mapping"]["current_remote_authority"])

    def test_cm06_rollback_and_no_remote_mutation(self):
        with self.f.k.transaction(write=True) as db:
            db.execute("""CREATE TRIGGER reject_mapping BEFORE INSERT ON project_commitment_mappings
                BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.create()
        self.assertEqual(self.f.k.show(self.f.pid,owner=10,policy=self.f.p)["objective_count"],0)
        self.assertEqual(self.ledger.view(self.m["id"],owner=10,generation=0)["commitments"][0]["state"],"accepted")

    def test_cm07_expired_or_closed_dynamic_scope(self):
        self.ledger.close(self.m["id"],10)
        with self.assertRaises(ValueError):
            self.create()
