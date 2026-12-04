"""Bounded autonomous adoption with synthetic peer observations and model returns."""
from unittest import TestCase
from unittest.mock import Mock,patch
from dataclasses import replace
from types import SimpleNamespace
import test_project_direction_proposals as fixture
from project_intent import IntentInbox
from project_task_graph import TaskGraph
from project_planning import PlanningLane
from project_direction_cognition import DirectionCognition,publication_live,parse


class NegotiationCognitionTests(TestCase):
    def setUp(self):
        self.f=fixture.ProposalTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.d=self.f.f.b
        self.k=self.f.f.k2
        self.pid=self.f.f.pid2
        self.p=self.f.f.p
        self.g=TaskGraph(self.k)
        self.i=IntentInbox(self.k)
        self.planner=PlanningLane(self.g,self.i,Mock(),Mock(),SimpleNamespace(main_id="main",get=lambda k:k))
        self.l=DirectionCognition(self.d,self.planner)
        self.f.scan([self.f.row],peer=True)

    def grant(self,msg=10):
        return self.l.grant(self.pid,10,2,"Preserve independent ownership and interface",owner=11,policy=self.p,message_id=msg)

    def finish(self,c,action="accept",cid="fresh",policy=None):
        return self.l.finish(c,policy or self.p,decision=dict(request_sha256=c["request_sha256"],action=action,reason="Fixture"),cid=cid)

    def status(self):
        return self.l.status(self.pid,owner=11,policy=self.p)[0]

    def test_nc01_no_authority_no_call_then_exact_adoption(self):
        self.assertIsNone(self.l.claim(self.p))
        gid=self.grant()
        self.assertEqual(self.grant(),gid)
        c=self.l.claim(self.p)
        self.assertEqual(c["proposal"]["manifest"],self.f.m)
        self.assertFalse(c["execution_authorized"])
        self.assertTrue(self.l.live(c,self.p))
        self.assertIsNone(self.l.claim(self.p))
        self.finish(c)
        self.assertEqual(self.status()["attempts"][0]["state"],"adopted")
        self.assertEqual(self.f.peer()["manifest"],self.f.m)
        self.assertEqual(self.f.peer()["active_manifest"],self.f.f.m)
        self.assertEqual(self.f.peer()["publication"]["state"],"queued")
        claim=self.f.scan([self.f.row],peer=True,reserve=True)
        self.assertEqual(claim["kind"],"vote")
        self.assertIsNone(self.l.claim(self.p))

    def test_nc02_defer_counter_no_effect_and_no_repeat(self):
        self.grant()
        c=self.l.claim(self.p)
        self.finish(c,"counter")
        self.assertEqual(self.status()["attempts"][0]["state"],"counter")
        self.assertEqual(self.f.peer()["manifest"],self.f.f.m)
        self.assertIsNone(self.f.peer()["publication"])
        self.assertIsNone(self.l.claim(self.p))

    def test_nc03_revoke_before_return(self):
        gid=self.grant()
        c=self.l.claim(self.p)
        self.l.revoke(gid,owner=11,policy=self.p,message_id=11)
        self.assertFalse(self.l.live(c,self.p))
        self.assertFalse(self.finish(c))
        self.assertEqual(self.status()["attempts"][0]["state"],"stale")
        self.assertIsNone(self.f.peer()["publication"])

    def test_nc04_revoke_after_adoption_fences_vote(self):
        gid=self.grant()
        self.finish(self.l.claim(self.p))
        self.l.revoke(gid,owner=11,policy=self.p,message_id=11)
        self.assertIsNone(self.f.scan([self.f.row],peer=True,reserve=True))
        self.assertEqual(self.f.peer()["publication"]["state"],"superseded")

    def test_nc05_new_local_goal_blocks_late_decision(self):
        self.grant()
        c=self.l.claim(self.p)
        self.k.objective(self.pid,"New goal",["Pass"],owner=11,policy=self.p,message_id=11)
        self.assertFalse(self.l.live(c,self.p))
        self.finish(c)
        self.assertEqual(self.status()["attempts"][0]["state"],"stale")
        self.assertIsNone(self.f.peer()["publication"])

    def test_nc06_scan_conflict_and_expiry(self):
        self.grant()
        c=self.l.claim(self.p)
        self.d.scan_failure(self.pid,11,self.p,"conflict")
        self.assertFalse(self.l.live(c,self.p))
        self.f.scan([self.f.row],peer=True)
        self.assertTrue(self.l.live(c,self.p))
        self.k.clock=lambda:1600
        self.assertFalse(self.l.live(c,self.p))
        self.finish(c)
        self.assertEqual(self.status()["attempts"][0]["state"],"stale")

    def test_nc07_restart_and_cross_generation_no_replay(self):
        self.grant()
        c=self.l.claim(self.p)
        self.assertFalse(self.l.live(c,replace(self.p,generation=1)))
        self.l=DirectionCognition(self.d,self.planner)
        self.l.recover()
        self.assertEqual(self.status()["attempts"][0]["state"],"interrupted")
        self.assertIsNone(self.l.claim(self.p))
        self.assertEqual(self.status()["used"],1)

    def test_nc08_queue_failure_rolls_back_and_keeps_debit(self):
        self.grant()
        c=self.l.claim(self.p)
        with patch("project_direction_cognition.insert",side_effect=ValueError("fixture")):
            self.finish(c)
        self.assertEqual(self.status()["attempts"][0]["state"],"failed")
        self.assertEqual(self.f.peer()["manifest"],self.f.f.m)
        self.assertIsNone(self.f.peer()["publication"])
        self.assertIsNone(self.l.claim(self.p))

    def test_nc09_invalid_contract_and_known_conversation(self):
        self.grant()
        c=self.l.claim(self.p)
        with self.assertRaises(ValueError):
            parse('{"request_sha256":"bad","action":"accept","reason":"bad"}',c)
        self.finish(c,cid="main")
        self.assertEqual(self.status()["attempts"][0]["state"],"failed")
        self.assertIsNone(self.f.peer()["publication"])

    def test_nc10_disabled_lane_and_local_change_fence_publication(self):
        self.grant()
        self.finish(self.l.claim(self.p))
        eid=self.f.peer()["publication"]["event_id"]
        with self.k.transaction() as db:
            self.assertTrue(publication_live(db,self.d,eid,self.p,1000))
            self.d.cognition=None
            self.assertFalse(publication_live(db,self.d,eid,self.p,1000))
        self.d.cognition=self.l
        self.k.objective(self.pid,"Changed",["Pass"],owner=11,policy=self.p,message_id=12)
        self.assertIsNone(self.f.scan([self.f.row],peer=True,reserve=True))
        self.assertEqual(self.f.peer()["publication"]["state"],"queued")
