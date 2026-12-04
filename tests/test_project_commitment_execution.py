"""Mapped native launch gate and exact result links with controlled journals."""
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
import test_project_commitment_mapping as fixture
from collaboration_dynamic_native import DynamicNative,origin_for
from collaboration_protocol import encode
from project_commitment_execution import arm,allowed,reconcile
from mission_state import MissionStore
from project_agency import AgencyStore


class MappedExecutionTests(TestCase):
    def setUp(self):
        self.f=fixture.CommitmentMappingTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.oid=self.f.create()
        self.p=replace(self.f.f.p,execution_enabled=True)
        self.missions=MissionStore(self.f.f.k.journal,clock=lambda:1000)
        self.bridge=DynamicNative(SimpleNamespace(neg=self.f.neg,store=self.f.a.store,
            clock=lambda:1000,legacy_routes=set()))
        self.host=SimpleNamespace(missions=self.missions,project_shared_direction=self.f.a)
        with closing(self.f.ledger.connect()) as db:
            c=self.f.ledger._graph(db,self.f.m["id"])[self.f.cid]
        self.origin=origin_for(self.f.m,c,"ragna",10)

    def arm(self,msg=4):
        return arm(self.f.a,self.oid,self.f.ac["event_id"],owner=10,policy=self.p,message_id=msg)

    def test_me01_mapped_consent_and_scope(self):
        self.assertFalse(allowed(self.host,self.origin,self.p))
        self.assertEqual(self.arm(),self.oid)
        self.assertEqual(self.arm(),self.oid)
        self.assertTrue(allowed(self.host,self.origin,self.p))
        self.assertFalse(allowed(self.host,dict(self.origin,paths=["other.py"]),self.p))
        self.assertFalse(allowed(self.host,self.origin,replace(self.p,generation=1)))
        self.host.project_shared_direction=None
        self.assertFalse(allowed(self.host,self.origin,self.p))

    def test_me02_unmapped_native_and_no_second_agency_lane(self):
        self.assertTrue(allowed(self.host,dict(self.origin,plan_id="1"*32),self.p))
        self.arm()
        with self.assertRaisesRegex(ValueError,"mapped_commitment_execution_not_admitted"):
            AgencyStore(self.f.f.k).start(self.oid,10,0,1,owner=10,policy=self.p,message_id=5)

    def test_me03_scan_conflict_and_existing_launch_block_arm(self):
        self.f.a.scan_failure(self.f.f.pid,10,self.p,"conflict")
        with self.assertRaises(ValueError):
            self.arm()
        self.f.a.observe_scan(self.f.f.pid,10,self.f.rows,self.p)
        with closing(self.f.ledger.connect()) as db,db:
            db.execute("INSERT INTO dynamic_launches VALUES (?,?,?,'claimed',NULL,NULL)",
                (self.f.m["id"],self.f.cid,encode(self.origin)))
        with self.assertRaises(ValueError):
            self.arm()

    def test_me04_native_claim_filter_and_no_duplicate_slot(self):
        self.bridge.enable(self.f.m["id"],1,owner=10,generation=0)
        with closing(self.f.ledger.connect()) as db,db:
            db.execute("INSERT INTO dynamic_route_context VALUES (?,?,?,?)",
                (55,8,1000,encode(dict(usable=True))))
        def claim():
            return self.bridge.claim(0,{10},allowed=lambda o:allowed(self.host,o,self.p))
        self.assertIsNone(claim())
        self.arm()
        c=claim()
        self.assertIsNotNone(c)
        self.assertEqual(c["origin"],self.origin)
        self.assertIsNone(claim())

    def test_me05_exact_reconcile_no_acceptance_and_replay(self):
        self.arm()
        from mission_state import MissionRequest
        req=MissionRequest("demo",3,12,1,1,
            "Implement API\nModify only these exact paths: api.py. Do not merge.",("Tests pass",))
        p=replace(self.p,dynamic_origins=frozenset({encode(self.origin).decode("utf-8")}))
        with closing(self.f.ledger.connect()) as db,db:
            db.execute("INSERT INTO dynamic_launches VALUES (?,?,?,'claimed',NULL,NULL)",
                (self.f.m["id"],self.f.cid,encode(self.origin)))
        m=self.missions.create(req,owner_user_id=10,message_id=None,policy=p,
            arm_cognition=True,admission_preview=True,execution_grant=True,arm_review=True,
            integration=True,format_recovery=True,autonomous=True,auto_completion=True,auto_evidence=True,
            shared_origin=self.origin)
        reconcile(self.host,self.bridge)
        reconcile(self.host,self.bridge)
        with self.f.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT mission_id FROM project_mission_links WHERE objective_id=?",
                (self.oid,)).fetchall(),[(m["mission_id"],)])
        with self.assertRaisesRegex(ValueError,"mapped_commitment_link_requires_native_origin"):
            self.f.f.k.link(self.oid,m["mission_id"],owner=10,policy=p,message_id=5)
        self.f.a.scan_failure(self.f.f.pid,10,self.p,"conflict")
        self.assertFalse(allowed(self.host,self.origin,self.p))
        reconcile(self.host,self.bridge)
