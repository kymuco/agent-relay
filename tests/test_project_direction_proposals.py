"""Proposal exchange with two independent local replicas and one-shot outboxes."""
from unittest import TestCase
from unittest.mock import Mock,patch
import test_project_shared_direction as fixture
from collaboration_protocol import manifest_digest
from project_shared_direction import SharedDirection
from project_direction_outbox import queue,wire
from project_direction_proposals import proposal,proposal_wire,list_proposals,adopt
from project_direction_transport import scan_one


class ProposalTests(TestCase):
    def setUp(self):
        self.f=fixture.DirectionTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.a=SharedDirection(self.f.k,self.f.a.store,transport_connected=True,publish_enabled=True)
        self.f.b=SharedDirection(self.f.k2,self.f.b.store,transport_connected=True,publish_enabled=True)
        self.f.prep()
        self.f.prep(self.f.b,self.f.pid2,11)
        self.rows=[dict(remote_id=1000+uid,author_id=uid,body=wire(self.f.m,actor))
            for actor,uid in self.f.accounts.items()]
        self.scan()
        self.scan(peer=True)
        self.m=dict(self.f.m,revision=2,previous_sha256=manifest_digest(self.f.m),direction="Revised")
        self.sha=manifest_digest(self.m)
        self.f.a.revise(self.f.pid,self.m,owner=10,policy=self.f.p,message_id=3)
        self.eid=proposal(self.m,"ragna")["event_id"]
        self.row=dict(remote_id=2000,author_id=101,body=proposal_wire(self.m,"ragna"))

    def scan(self,extra=(),peer=False,reserve=False):
        return (self.f.b if peer else self.f.a).observe_scan(self.f.pid2 if peer else self.f.pid,
            11 if peer else 10,self.rows+list(extra),self.f.p,reserve=reserve)

    def queue(self,kind="proposal",msg=4):
        return queue(self.f.a,self.f.pid,self.sha,5,owner=10,policy=self.f.p,message_id=msg,kind=kind)

    def adopt(self,sha=None,msg=3):
        return adopt(self.f.b,self.f.pid2,self.eid,sha or self.sha,5,owner=11,policy=self.f.p,message_id=msg)

    def peer(self):
        return self.f.b.show(self.f.pid2,owner=11,policy=self.f.p)

    def test_x01_proposal_not_vote_and_exact_adoption(self):
        self.scan([self.row],peer=True)
        self.assertEqual(self.peer()["manifest"],self.f.m)
        p=list_proposals(self.f.b,self.f.pid2,owner=11,policy=self.f.p)["items"][0]
        self.assertEqual(p["manifest"],self.m)
        self.assertEqual(p["authority"],"none")
        self.adopt()
        self.assertEqual(self.peer()["manifest"],self.m)
        self.assertEqual(self.peer()["active_manifest"],self.f.m)
        self.assertEqual(self.peer()["publication"]["state"],"queued")
        self.assertEqual(self.peer()["receipts"],[])
        self.assertEqual(self.adopt(),self.peer()["publication"]["event_id"])

    def test_x02_one_claim_shared_across_both_outboxes(self):
        self.queue()
        self.queue("vote",5)
        c=self.scan(reserve=True)
        self.assertEqual(c["kind"],"proposal")
        self.assertIsNone(self.scan(reserve=True))
        self.f.a=SharedDirection(self.f.k,self.f.a.store,transport_connected=True,publish_enabled=True)
        self.assertIsNone(self.scan(reserve=True))
        c=self.scan([self.row],reserve=True)
        self.assertEqual(c["kind"],"vote")
        self.assertEqual(self.f.view()["proposal_publication"]["state"],"observed")

    def test_x03_bilateral_round_trip(self):
        self.queue()
        self.scan(reserve=True)
        self.scan([self.row],peer=True)
        self.adopt()
        self.queue("vote",5)
        self.scan([self.row],reserve=True)
        self.scan([self.row],peer=True,reserve=True)
        both=[self.row]+[dict(remote_id=3000+uid,author_id=uid,body=wire(self.m,actor))
            for actor,uid in self.f.accounts.items()]
        self.scan(both)
        self.scan(both,peer=True)
        self.assertEqual(self.peer()["active_sha256"],self.sha)
        self.assertEqual(self.f.view()["active_sha256"],self.sha)

    def test_x04_wrong_author_and_predecessor(self):
        with self.assertRaises(ValueError):
            self.scan([dict(self.row,author_id=202)],peer=True)
        other=dict(self.m,previous_sha256="b"*64)
        with self.assertRaises(ValueError):
            self.scan([dict(self.row,body=proposal_wire(other,"ragna"))],peer=True)
        self.assertEqual(list_proposals(self.f.b,self.f.pid2,owner=11,policy=self.f.p)["items"],[])

    def test_x05_edited_or_missing_proposal_and_stale_adoption(self):
        self.scan([self.row],peer=True)
        with self.assertRaises(ValueError):
            self.scan([],peer=True)
        with self.assertRaises(ValueError):
            self.scan([dict(self.row,body=self.row["body"]+" ")],peer=True)
        self.f.b.scan_failure(self.f.pid2,11,self.f.p,"conflict")
        with self.assertRaises(ValueError):
            self.adopt()
        self.scan([self.row],peer=True)
        with self.assertRaises(ValueError):
            self.adopt("c"*64)
        self.f.k2.clock=lambda:1181
        with self.assertRaises(ValueError):
            self.adopt()
        self.assertEqual(self.peer()["manifest"],self.f.m)

    def test_x06_conflicting_prepared_candidate_not_overwritten(self):
        self.scan([self.row],peer=True)
        other=dict(self.m,direction="Counterproposal")
        self.f.b.revise(self.f.pid2,other,owner=11,policy=self.f.p,message_id=3)
        with self.assertRaises(ValueError):
            self.adopt(msg=4)
        self.assertEqual(self.peer()["manifest"],other)

    def test_x07_actual_transport_uncertain_proposal_no_repeat(self):
        self.queue()
        ad=Mock()
        ad.identity.return_value="owner/repo"
        ad.request.side_effect=OSError("lost")
        with patch("project_direction_transport.surface",return_value=dict(number=7,state="open")), \
                patch("project_direction_transport.comment",side_effect=lambda repo,raw,issue:raw):
            def run(extra=()):
                ad.get.side_effect=[({},""),(self.rows+list(extra),"")]
                return scan_one(self.f.a,ad,self.f.p,permitted=lambda:True,admit=lambda f:f())
            self.assertEqual(run(),"publication_uncertain")
            self.assertEqual(run(),"observed")
            ad.request.assert_called_once()
            run([self.row])
            self.assertEqual(self.f.view()["proposal_publication"]["state"],"observed")

    def test_x08_adoption_outbox_failure_rolls_back_revision(self):
        self.scan([self.row],peer=True)
        with patch("project_direction_outbox.insert",side_effect=ValueError("fixture")):
            with self.assertRaises(ValueError):
                self.adopt()
        self.assertEqual(self.peer()["manifest"],self.f.m)
        self.assertIsNone(self.peer()["publication"])
