"""Counter publication and pre-vote convergence; no live GitHub effects."""
from unittest import TestCase
from unittest.mock import patch
import test_project_direction_cognition as fixture
from collaboration_protocol import manifest_digest
from project_direction_cognition import publication_live
from project_direction_proposals import proposal_wire
from project_direction_outbox import queue,wire
from project_direction_conflicts import view,resolve,archived_manifest


class CounterConflictTests(TestCase):
    def setUp(self):
        self.t=fixture.NegotiationCognitionTests()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()
        self.f=self.t.f
        self.a=self.f.f.a
        self.b=self.t.d
        self.pid=self.t.pid
        self.p=self.t.p

    def counter(self,allow=True):
        gid=self.t.l.grant(self.pid,10,2,"Preserve ownership",owner=11,policy=self.p,message_id=10,allow_counter=allow)
        c=self.t.l.claim(self.p)
        d=dict(request_sha256=c["request_sha256"],action="counter",reason="Alternative",
            alternative=dict(direction="Alternative interface",criteria=["Check compatibility"]))
        self.t.l.finish(c,self.p,decision=d,cid="fresh")
        return gid

    def publish_counter(self):
        self.counter()
        m=self.f.peer()["manifest"]
        claim=self.f.scan([self.f.row],peer=True,reserve=True)
        self.assertEqual(claim["kind"],"proposal")
        row=dict(remote_id=2100,author_id=202,body=proposal_wire(m,"yuki"))
        self.f.scan([self.f.row,row],peer=True)
        self.f.scan([self.f.row,row])
        return m,row

    def resolve(self,m,msg=11):
        return resolve(self.b,self.pid,manifest_digest(m),self.f.eid,self.f.sha,5,
            owner=11,policy=self.p,message_id=msg)

    def test_cf01_counter_requires_new_explicit_mode(self):
        self.counter(allow=False)
        self.assertEqual(self.t.status()["attempts"][0]["state"],"failed")
        self.assertIsNone(self.f.peer()["proposal_publication"])
        self.assertEqual(self.f.peer()["manifest"],self.f.f.m)

    def test_cf02_counter_only_queues_proposal(self):
        self.counter()
        v=self.f.peer()
        self.assertEqual(self.t.status()["attempts"][0]["state"],"counter_queued")
        self.assertEqual(v["active_manifest"],self.f.f.m)
        self.assertEqual(v["manifest"]["direction"],"Alternative interface")
        self.assertIsNone(v["publication"])
        self.assertEqual(v["proposal_publication"]["state"],"queued")
        self.assertIsNone(self.t.l.claim(self.p))

    def test_cf03_counter_revocation_fences_unsent_proposal(self):
        gid=self.counter()
        eid=self.f.peer()["proposal_publication"]["event_id"]
        with self.t.k.transaction() as db:
            self.assertTrue(publication_live(db,self.b,eid,self.p,1000,kind="proposal"))
        self.t.l.revoke(gid,owner=11,policy=self.p,message_id=11)
        self.assertIsNone(self.f.scan([self.f.row],peer=True,reserve=True))
        self.assertEqual(self.f.peer()["proposal_publication"]["state"],"superseded")

    def test_cf04_pre_vote_conflict_converges_without_rewriting_agreement(self):
        m,row=self.publish_counter()
        v=view(self.b,self.pid,owner=11,policy=self.p)
        self.assertTrue(v["can_resolve"])
        self.assertEqual(v["preferred"]["actor"],"ragna")
        self.f.queue("vote",5)
        self.assertIsNone(self.f.scan([self.f.row,row],reserve=True))
        eid=self.resolve(m)
        self.assertEqual(self.resolve(m),eid)
        self.assertEqual(self.f.peer()["active_manifest"],self.f.f.m)
        self.assertEqual(self.f.peer()["manifest"],self.f.m)
        with self.t.k.transaction() as db:
            self.assertEqual(archived_manifest(db,self.f.f.m,2,manifest_digest(m)),m)
        c=self.f.scan([self.f.row,row],peer=True,reserve=True)
        self.assertEqual(c["event_id"],eid)
        y=dict(remote_id=3100,author_id=202,body=wire(self.f.m,"yuki"))
        c=self.f.scan([self.f.row,row,y],reserve=True)
        self.assertEqual(c["kind"],"vote")
        r=dict(remote_id=3200,author_id=101,body=wire(self.f.m,"ragna"))
        self.f.scan([self.f.row,row,y,r])
        self.f.scan([self.f.row,row,y,r],peer=True)
        self.assertEqual(self.f.peer()["active_sha256"],self.f.sha)
        self.assertEqual(self.f.f.view()["active_sha256"],self.f.sha)
        self.assertEqual(self.f.peer()["proposal_publication"]["state"],"observed")

    def test_cf05_no_replacement_after_vote_authority(self):
        m,row=self.publish_counter()
        queue(self.b,self.pid,manifest_digest(m),5,owner=11,policy=self.p,message_id=11)
        with self.assertRaises(ValueError):
            self.resolve(m,msg=12)
        self.assertIsNone(self.f.scan([self.f.row,row],peer=True,reserve=True))
        self.assertEqual(self.f.peer()["manifest"],m)

    def test_cf06_stale_scan_and_rollback(self):
        m,row=self.publish_counter()
        self.b.scan_failure(self.pid,11,self.p,"conflict")
        with self.assertRaises(ValueError):
            self.resolve(m)
        self.f.scan([self.f.row,row],peer=True)
        with patch("project_direction_outbox.insert",side_effect=ValueError("fixture")):
            with self.assertRaises(ValueError):
                self.resolve(m)
        self.assertEqual(self.f.peer()["manifest"],m)
        with self.t.k.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_direction_candidate_archive").fetchone()[0],0)
        self.assertIsNotNone(self.resolve(m))

    def test_cf07_preferred_side_cannot_switch(self):
        m,row=self.publish_counter()
        v=view(self.a,self.f.f.pid,owner=10,policy=self.p)
        self.assertFalse(v["can_resolve"])
        self.assertEqual(v["blocker"],"preferred_candidate_waits_for_peer")
        with self.assertRaises(ValueError):
            resolve(self.a,self.f.f.pid,self.f.sha, v["proposals"][1]["event_id"],
                manifest_digest(m),5,owner=10,policy=self.p,message_id=6)
