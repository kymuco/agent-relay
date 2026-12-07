"""PA-02: controlled durable journal tests; no model calls or remote writes."""
from dataclasses import replace
import json
from unittest import TestCase
from unittest.mock import patch

from agent_events import EventJournal
from mission_state import MissionStore
from project_kernel import ProjectKernel, canonical
from project_agency import AgencyStore, authority_valid
from project_agency_admission import AgencyAdmission
from project_agency_runtime import ActivityRuntime
from project_opportunities import OpportunityDiscovery
from project_standing_authority import WINDOW_LIMITS, WINDOW_SECONDS, PLAN_SECONDS
import test_project_gateway_admission as fixture


class StandingTests(TestCase):
    def setUp(self):
        self.a=fixture.RemoteAgencyTests()
        self.addCleanup(self.a.doCleanups)
        self.a.setUp()
        self.f=self.a.f

    def start(self, planning=False, msg=13, policy=None):
        self.f.gid=self.f.a.start_standing(self.f.oid,self.a.sha,owner=10,
            policy=policy or self.f.p,message_id=msg,planning=planning)
        return self.f.gid

    def view(self):
        return self.f.a.show(self.f.gid,owner=10,policy=self.f.p)

    def tick(self):
        return self.a.tick()

    def restart(self):
        j=EventJournal(self.f.j.path,"bot-5")
        self.f.k=ProjectKernel(j,clock=lambda:self.f.now)
        self.f.a=AgencyStore(self.f.k)
        self.f.m=MissionStore(j,clock=lambda:self.f.now)
        self.f.d=OpportunityDiscovery(self.f.a,self.f.l)
        self.f.ad=AgencyAdmission(self.f.d,self.f.m)
        self.a.runtime=ActivityRuntime(self.f.d,self.f.ad)

    def add(self,i):
        with self.f.k.transaction() as db:
            rev,_=self.f.g._load(db,self.f.oid)
        self.f.g.revise(self.f.oid,dict(base_revision=rev,ops=[dict(op="add",key="task-"+str(i),
            title="Work "+str(i),description="Work "+str(i),criteria=["Check"],priority=50,
            depends_on=[],gateway_paths=["a.py"])]),owner=10,policy=self.f.p,message_id=100+i)

    def test_standing_explicit_receipt_restart_and_child_deadline(self):
        gid=self.start()
        g=self.view()["grant"]
        self.assertTrue(authority_valid(g))
        self.assertIsNone(g["expires_at"])
        self.assertIsNone(g["limits"])
        self.assertEqual(self.start(),gid)
        self.restart()
        self.f.now+=25*3600
        self.assertEqual(self.view()["state"],"live")
        self.assertIsNotNone(self.tick())
        m=self.f.m.latest(self.f.p)
        self.assertEqual(m["agency_origin"]["grant_id"],gid)
        self.assertLessEqual(m["expires_at"]-m["created_at"],30*60)
        self.assertEqual(m["max_worker_turns"],1)
        self.assertFalse(m["merge_allowed"])
        self.assertIsNone(self.tick())
        self.f.now=m["expires_at"]
        self.assertEqual(self.f.m.latest(self.f.p)["end_reason"],"agency_child_deadline")
        self.assertEqual(self.view()["state"],"live")
        self.assertIsNone(self.tick())  # no replay after expiry
        self.restart()
        self.add(1)
        self.assertIsNotNone(self.tick())
        self.assertEqual(self.f.m.latest(self.f.p)["agency_origin"]["grant_id"],gid)

    def test_no_lifetime_mission_count_ceiling(self):
        gid=self.start()
        for i in range(13):
            if i:
                self.f.now+=WINDOW_SECONDS+1
                self.f.m.latest(self.f.p)  # expire prior child, no success claim
                self.add(i)
            self.assertIsNotNone(self.tick())
            self.assertEqual(self.f.m.latest(self.f.p)["agency_origin"]["grant_id"],gid)
        self.assertEqual(self.view()["used"]["mission"],13)
        self.assertEqual(self.view()["state"],"live")

    def test_window_guard_and_atomic_rollback(self):
        self.start()
        with patch.object(self.f.m,"create",side_effect=RuntimeError("fixture")):
            with self.assertRaisesRegex(RuntimeError,"fixture"):
                self.tick()
        self.assertEqual(self.view()["used"]["mission"],0)
        # Exercise the debit primitive in isolation, not claim external effects.
        for i in range(WINDOW_LIMITS["mission"]):
            with self.f.k.transaction(write=True) as db:
                self.assertIsNotNone(self.f.a.reserve(db,self.f.gid,"mission",f"{i:064x}",self.f.p))
        self.restart()
        self.assertEqual(self.view()["remaining"]["mission"],0)
        self.assertEqual(self.view()["state"],"live")
        self.assertIsNone(self.tick())
        self.f.now-=1
        self.assertEqual(self.view()["state"],"clock_invalid")
        self.f.now+=WINDOW_SECONDS+1
        self.assertEqual(self.view()["remaining"]["mission"],WINDOW_LIMITS["mission"])
        self.assertIsNotNone(self.tick())

    def test_pause_revoke_and_no_automatic_revival(self):
        gid=self.start()
        self.f.f.set_pause(self.f.pid,True,owner=10,policy=self.f.p,message_id=14)
        self.assertEqual(self.view()["state"],"paused")
        self.assertIsNone(self.tick())
        self.f.f.set_pause(self.f.pid,False,owner=10,policy=self.f.p,message_id=15)
        self.assertIsNotNone(self.tick())
        mid=self.f.m.latest(self.f.p)["mission_id"]
        self.f.a.revoke(gid,owner=10,policy=self.f.p,message_id=16)
        self.assertEqual(self.f.m.latest(self.f.p)["end_reason"],"agency_parent_revoked")
        self.restart()
        self.add(1)
        self.assertEqual(self.view()["state"],"revoked")
        self.assertIsNone(self.tick())
        self.assertFalse(self.f.m.begin_worker_turn(mid,42,self.f.p))

    def test_wrong_scope_receipt_and_unknown_schema_fail_closed(self):
        with self.assertRaises(ValueError):
            self.start(policy=replace(self.f.p,agency_gateway_projects=frozenset()))
        gid=self.start()
        g=self.view()["grant"]
        self.assertFalse(authority_valid({**g,"expires_at":10**10}))
        self.assertFalse(authority_valid({**g,"authority_contract":{**g["authority_contract"],"schema":"unknown"}}))
        self.assertFalse(authority_valid({**g,"merge_allowed":True}))
        with self.assertRaisesRegex(ValueError,"agency_already_live"):
            self.start(msg=14)
        with self.f.k.transaction(write=True) as db:
            altered={**g,"source_message_id":99}
            db.execute("UPDATE project_agency_grants SET body=? WHERE id=?",(canonical(altered),gid))
        with self.assertRaisesRegex(ValueError,"agency_standing_receipt"):
            self.view()
        with self.assertRaisesRegex(ValueError,"agency_standing_receipt"):
            self.tick()

    def test_opt_in_planning_has_bounded_claim_and_no_replay(self):
        self.start(planning=True)
        out=self.tick()
        self.assertEqual(out["kind"],"plan")
        self.assertEqual(self.view()["used"]["plan"],1)
        self.f.now+=PLAN_SECONDS
        self.assertIsNone(self.f.l.claim(self.f.p))
        self.assertEqual(self.view()["state"],"live")
        self.assertIsNone(self.tick())  # stale planning signal cannot authorize a mission
        self.assertEqual(self.view()["used"]["mission"],0)

    def test_legacy_bounded_parent_unchanged(self):
        gid=self.a.start()
        g=self.view()["grant"]
        self.assertEqual(g["expires_at"],self.f.now+600)
        self.assertEqual(g["limits"],{"plan":0,"mission":2})
        self.f.now+=601
        self.assertEqual(self.view()["state"],"expired")
        self.assertIsNone(self.tick())
        self.assertEqual(self.view()["grant"],g)
        self.assertEqual(self.f.gid,gid)
