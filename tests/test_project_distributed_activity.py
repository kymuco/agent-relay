"""Scoped automatic mapping/consent with independent Dynamic Native grant."""
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
import test_project_commitment_mapping as fixture
from collaboration_dynamic_native import DynamicNative,origin_for
from collaboration_protocol import encode,manifest_digest
from mission_state import MissionStore
from project_commitment_execution import allowed
from project_distributed_activity import grant,advance,revoke
from project_commitment_mapping import list_mappings


class DistributedActivityTests(TestCase):
    def setUp(self):
        self.f=fixture.CommitmentMappingTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.p=replace(self.f.f.p,execution_enabled=True)
        self.bridge=DynamicNative(SimpleNamespace(neg=self.f.neg,store=self.f.a.store,
            clock=lambda:1000,legacy_routes=set()))
        self.host=SimpleNamespace(missions=MissionStore(self.f.f.k.journal,clock=lambda:1000),
            project_shared_direction=self.f.a)
        with closing(self.f.ledger.connect()) as db,db:
            c=self.f.ledger._graph(db,self.f.m["id"])[self.f.cid]
            db.execute("INSERT INTO dynamic_route_context VALUES (?,?,?,?)",
                (55,8,1000,encode(dict(usable=True))))
        self.origin=origin_for(self.f.m,c,"ragna",10)

    def grant(self,**kw):
        args=dict(pid=self.f.f.pid,direction_sha=manifest_digest(self.f.f.m),
            dynamic_id=self.f.m["id"],dynamic_sha=manifest_digest(self.f.m),
            minutes=8,count=1,owner=10,policy=self.p,message_id=3)
        args.update(kw)
        return grant(self.f.a,**args)

    def enable(self):
        self.bridge.enable(self.f.m["id"],1,owner=10,generation=0)

    def advance(self):
        return advance(self.f.a,self.bridge,self.p)

    def claim(self):
        return self.bridge.claim(0,{10},allowed=lambda o:allowed(self.host,o,self.p))

    def test_da01_binding_fences_unmapped_and_automatic_admission(self):
        self.assertTrue(allowed(self.host,self.origin,self.p))
        gid=self.grant()
        self.assertEqual(self.grant(),gid)
        self.assertFalse(allowed(self.host,self.origin,self.p))
        self.assertIsNone(self.advance())
        self.enable()
        self.assertIsNone(self.claim())
        oid=self.advance()
        self.assertIsNotNone(oid)
        self.assertIsNone(self.advance())
        self.assertTrue(allowed(self.host,self.origin,self.p))
        self.assertEqual(self.claim()["origin"],self.origin)
        self.assertIsNone(self.claim())
        rows=list_mappings(self.f.a,self.f.f.pid,owner=10,policy=self.p)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["source"],"owner_activity_grant")

    def test_sec01b3_activity_contract_cannot_enlarge_admission_budget(self):
        import json
        self.grant()
        self.enable()
        self.assertIsNotNone(self.advance())
        self.assertTrue(allowed(self.host,self.origin,self.p))
        with self.f.f.k.transaction(write=True) as db:
            body=json.loads(db.execute("SELECT body FROM project_activity_grants").fetchone()[0])
            self.assertEqual(body["activity_authority"]["max_admissions"],1)
            body["limit"]=2
            db.execute("UPDATE project_activity_grants SET body=?",(json.dumps(body),))
        self.assertFalse(allowed(self.host,self.origin,self.p))
        self.assertIsNone(self.claim())
        self.assertIsNone(self.advance())

    def test_da02_revocation_and_disabled_direction_are_fail_closed(self):
        gid=self.grant()
        self.enable()
        self.assertIsNotNone(self.advance())
        revoke(self.f.a,gid,owner=10,policy=self.p,message_id=4)
        self.assertFalse(allowed(self.host,self.origin,self.p))
        self.assertIsNone(self.claim())
        self.assertIsNone(self.advance())
        self.host.project_shared_direction=None
        self.assertFalse(allowed(self.host,self.origin,self.p))

    def test_da03_wrong_scope_and_prior_manual_mapping(self):
        with self.assertRaises(ValueError):
            self.grant(dynamic_sha="0"*64)
        self.f.create(policy=self.p)
        with self.assertRaisesRegex(ValueError,"activity_existing_mapping"):
            self.grant(message_id=4)

    def test_da04_stale_scan_and_expiry(self):
        self.grant()
        self.enable()
        self.f.a.scan_failure(self.f.f.pid,10,self.p,"conflict")
        self.assertIsNone(self.advance())
        self.f.a.observe_scan(self.f.f.pid,10,self.f.rows,self.p)
        self.assertIsNotNone(self.advance())
        self.host.missions.clock=lambda:1480
        self.assertFalse(allowed(self.host,self.origin,self.p))

    def test_da05_manual_bypass_and_atomic_rollback(self):
        self.grant()
        self.enable()
        with self.assertRaisesRegex(ValueError,"activity_bound"):
            self.f.create(policy=self.p,message_id=4)
        with self.f.f.k.transaction(write=True) as db:
            db.execute("""CREATE TRIGGER reject_admission BEFORE INSERT ON project_activity_admissions
                BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.advance()
        self.assertEqual(list_mappings(self.f.a,self.f.f.pid,owner=10,policy=self.p),[])
        self.assertFalse(allowed(self.host,self.origin,self.p))


    def attach_reader(self):
        from project_distributed_activity import negotiation_context
        self.f.neg.project_activity_reader=lambda scope,generation:negotiation_context(
            self.f.f.k.journal,self.host.project_shared_direction,scope,
            replace(self.p,generation=generation),1000)

    def snapshot(self):
        with closing(self.f.ledger.connect()) as db:
            scope=self.f.neg._scope(db,self.f.m["id"],0,{10})
            return self.f.neg._snapshot(db,self.f.m["id"],scope)

    def offer(self,deadline=1400):
        return dict(action="offer",number=8,text="Review the next concrete improvement.",
            offer=dict(performer="yuki",mode="analysis",goal="Review interface",
                criteria=["Report findings"],paths=[],dependencies=[],deadline=deadline,supersedes=None))

    def test_da06_bound_context_and_no_stale_offer_after_revocation(self):
        self.attach_reader()
        self.assertNotIn("project_activity",self.snapshot())
        gid=self.grant()
        context=self.snapshot()["project_activity"]
        self.assertEqual(context["direction"],self.f.f.m["direction"])
        self.assertEqual(context["criteria"],self.f.f.m["criteria"])
        self.assertFalse(context["execution_authorized"])
        q=self.f.neg.claim(0,{10})
        self.assertIsNotNone(q)
        self.assertTrue(self.f.neg.finish(q,self.offer(),"followup-1",0,{10}))
        revoke(self.f.a,gid,owner=10,policy=self.p,message_id=4)
        self.assertIsNone(self.f.neg.reserve(0,{10}))
        with closing(self.f.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_outbox").fetchone(),("discarded",))
        self.assertFalse(self.snapshot()["can_offer"])

    def test_da07_current_offer_uses_existing_outbox(self):
        self.attach_reader()
        self.grant()
        q=self.f.neg.claim(0,{10})
        self.assertIsNotNone(q)
        self.assertTrue(self.f.neg.finish(q,self.offer(),"followup-2",0,{10}))
        p=self.f.neg.reserve(0,{10})
        self.assertIsNotNone(p)
        self.assertIsNone(self.f.neg.reserve(0,{10}))
        self.assertEqual(self.f.neg.ledger.view(self.f.m["id"],owner=10,generation=0)["commitments"][0]["state"],"accepted")

    def test_da08_deadline_and_budget_are_checked(self):
        from collaboration_commitment_negotiation import decision_event,activity_effect
        self.attach_reader()
        self.grant()
        s=self.snapshot()
        with self.assertRaises(ValueError):
            decision_event(s,self.offer(deadline=1490))
        self.enable()
        self.assertIsNotNone(self.advance())
        context=self.snapshot()["project_activity"]
        self.assertEqual(context["remaining_admissions"],0)
        self.assertFalse(activity_effect(context,"accept",self.f.of["payload"],"ragna"))
        self.assertTrue(activity_effect(context,"offer",self.offer()["offer"],"ragna"))

    def test_da09_changed_direction_observation_discards_late_decision(self):
        self.attach_reader()
        self.grant()
        q=self.f.neg.claim(0,{10})
        self.assertIsNotNone(q)
        self.f.a.scan_failure(self.f.f.pid,10,self.p,"conflict")
        self.assertFalse(self.f.neg.finish(q,self.offer(),"followup-3",0,{10}))
        self.assertFalse(self.snapshot()["can_offer"])
        self.host.project_shared_direction=None
        self.assertEqual(self.snapshot()["project_activity"]["state"],"blocked")
