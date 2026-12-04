"""Explainable attention scheduling: actual local stores, controlled I/O."""
from contextlib import closing
import unittest

from collaboration_attention import select,readiness,MAX_SKIP
from collaboration_natural import NaturalReader
from collaboration_protocol import decode
from test_collaboration_natural import REPO,message
import test_collaboration_attention as fixture
import test_collaboration_dynamic_reporting as reporting


class PriorityTests(unittest.TestCase):
    setUp=fixture.AttentionTests.setUp
    node=fixture.AttentionTests.node
    tick=fixture.AttentionTests.tick
    setup_two=fixture.AttentionTests.setup_two
    offer=fixture.AttentionTests.offer
    visits=fixture.AttentionTests.visits
    view=fixture.AttentionTests.view

    def enable(self):
        self.setup_two()
        self.a.priority_attention=True

    def reason(self,m):
        with closing(self.a.store.connect()) as db:
            return db.execute("SELECT reason,score FROM dynamic_attention_priority WHERE objective_id=?",(m["id"],)).fetchone()

    def choose(self):
        return select(self.a,self.gen,self.owners)

    def test_p01_queued_work_overtakes_older_idle_context(self):
        self.enable()
        self.assertTrue(self.tick(self.a,{"action":"wait"}))
        self.assertTrue(self.tick(self.a,self.offer(self.two,2)))
        self.assertTrue(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),1)
        self.assertEqual(self.reason(self.two),("queued_publication",90))
        self.assertEqual(self.visits(self.a),{self.one["id"]:1,self.two["id"]:2})
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.reason(self.one),("observe_idle",0))

    def test_p02_persistent_fairness_overrides_continuously_ready_work(self):
        self.enable()
        self.assertTrue(self.tick(self.a,self.offer(self.one,1)))
        self.assertTrue(self.tick(self.a,{"action":"wait"}))
        for _ in range(MAX_SKIP):
            self.assertEqual(self.choose(),self.one["id"])
        self.a=self.node("ragna")
        self.a.priority_attention=True
        self.assertEqual(self.choose(),self.two["id"])
        self.assertEqual(self.reason(self.two),("fairness_deadline",0))
        self.assertEqual(len(self.remote.posts),0)
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT sum(used) FROM dynamic_negotiation").fetchone(),(2,))

    def test_p03_new_peer_revision_is_one_shot_hint_not_trigger(self):
        self.enable()
        self.tick(self.a,{"action":"wait"})
        self.tick(self.a,{"action":"wait"})
        self.remote.comments.append(message(2,11,"My own comment",user=1))
        NaturalReader(self.a.store,self.a.request).scan(REPO,now=self.now)
        self.assertEqual(self.choose(),self.one["id"])
        self.remote.comments.append(message(1,12,"Peer has new information",user=2))
        NaturalReader(self.a.store,self.a.request).scan(REPO,now=self.now)
        self.assertEqual(self.choose(),self.one["id"])
        self.assertEqual(self.reason(self.one),("new_peer_observation",60))
        self.assertEqual(self.choose(),self.two["id"])
        # Observation alone cannot wake negotiation cognition.
        self.assertFalse(self.tick(self.a))
        self.assertEqual(len(self.calls),2)
        self.assertEqual(len(self.remote.posts),0)

    def test_p04_urgency_only_for_positive_hint_and_legacy_round_robin(self):
        self.enable()
        self.tick(self.a,{"action":"wait"})
        self.tick(self.a,self.offer(self.two,2))
        self.now=1850
        with closing(self.a.store.connect()) as db:
            s1=self.a.neg._scope(db,self.one["id"],self.gen,self.owners)
            s2=self.a.neg._scope(db,self.two["id"],self.gen,self.owners)
            r1=db.execute("SELECT peer_revision FROM dynamic_attention_priority WHERE objective_id=?",(self.one["id"],)).fetchone()[0]
            r2=db.execute("SELECT peer_revision FROM dynamic_attention_priority WHERE objective_id=?",(self.two["id"],)).fetchone()[0]
            self.assertEqual(readiness(self.a,db,s1,r1)[:2],(0,"observe_idle"))
            self.assertEqual(readiness(self.a,db,s2,r2)[:2],(105,"queued_publication+deadline"))
        self.a.priority_attention=False
        self.assertEqual(self.choose(),self.one["id"])
        self.assertEqual(self.reason(self.one),("round_robin",0))

    def test_p05_uncertain_publication_priority_does_not_replay(self):
        self.enable()
        self.tick(self.a,self.offer(self.one,1))
        self.tick(self.a,{"action":"wait"})
        self.remote.lose=True
        with self.assertRaises(OSError):
            self.tick(self.a)
        self.assertEqual(len(self.remote.posts),1)
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.reason(self.one),("reconcile_publication",80))
        self.assertEqual(len(self.remote.posts),1)
        self.assertEqual(self.view(self.a,self.one)["commitments"][0]["state"],"offered")


class NativePriorityTests(unittest.TestCase):
    setUp=reporting.ReportingTests.setUp
    node=reporting.ReportingTests.node
    tick=reporting.ReportingTests.tick
    accept=reporting.ReportingTests.accept
    view=reporting.ReportingTests.view
    setup_bridge=reporting.ReportingTests.setup_bridge
    offer_dev=reporting.ReportingTests.offer_dev
    accepted=reporting.ReportingTests.accepted
    enable=reporting.ReportingTests.enable
    step=reporting.ReportingTests.step
    latest=reporting.ReportingTests.latest
    rows=reporting.ReportingTests.rows
    start_native=reporting.ReportingTests.start_native
    expire=reporting.ReportingTests.expire

    def test_p06_actual_native_expiry_prioritized_only_with_bridge(self):
        self.expire()
        self.a.priority_attention=True
        with closing(self.a.store.connect()) as db:
            s=self.a.neg._scope(db,self.m["id"],self.gen,self.owners)
            rev=db.execute("SELECT peer_revision FROM dynamic_attention_priority WHERE objective_id=?",(self.m["id"],)).fetchone()[0]
            score,reason,_=readiness(self.a,db,s,rev,native=self.bridge)
            self.assertIn(score,(95,110))
            self.assertIn(reason,("native_result_pending","native_result_pending+deadline"))
            self.assertFalse(readiness(self.a,db,s,rev)[1].startswith("native_result_pending"))
        self.assertEqual(decode(self.rows()[0][2])["status"],"expired")
        self.assertEqual(len(self.remote.posts),2)

    def test_p07_native_candidate_is_hint_and_not_a_launch(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        with closing(self.a.store.connect()) as db:
            s=self.a.neg._scope(db,self.m["id"],self.gen,self.owners)
            score,reason,_=readiness(self.a,db,s,0,native=self.bridge)
            self.assertEqual((score,reason),(70,"native_candidate"))
        self.assertEqual(self.rows(),[])
        self.assertIsNone(self.latest())
        self.step()
        self.assertEqual(self.latest()["status"],"active")
        with closing(self.a.store.connect()) as db:
            s=self.a.neg._scope(db,self.m["id"],self.gen,self.owners)
            self.assertNotEqual(readiness(self.a,db,s,0,native=self.bridge)[1],"native_candidate")
