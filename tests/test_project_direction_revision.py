"""NA-09.7b1 exact revision chain and bounded observation."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock,patch
import test_project_shared_direction as fixture
from collaboration_protocol import manifest_digest
from collaboration_commitment_negotiation import render_message
from project_shared_direction import vote,SharedDirection
from project_direction_transport import scan_one


class DirectionRevisionTests(TestCase):
    def setUp(self):
        self.f=fixture.DirectionTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.prep()
        self.f.prep(self.f.b,self.f.pid2,11)

    def rows(self,m,offset=0):
        return [dict(remote_id=1000+uid+offset,author_id=uid,
            body=render_message(vote(m,actor),"Accept")) for actor,uid in m["participants"].items()]

    def scan(self,rows,rep=None,pid=None,owner=10):
        (rep or self.f.a).observe_scan(pid or self.f.pid,owner,rows,self.f.p)

    def next(self):
        return dict(self.f.m,revision=2,previous_sha256=manifest_digest(self.f.m),direction="Updated direction")

    def revise(self,m=None):
        return self.f.a.revise(self.f.pid,m or self.next(),owner=10,policy=self.f.p,message_id=3)

    def test_v01_previous_agreement_survives_pending_revision(self):
        self.scan(self.rows(self.f.m))
        m=self.next()
        self.revise(m)
        self.assertEqual(self.revise(m),manifest_digest(m))
        self.scan(self.rows(self.f.m)+self.rows(m,100)[0:1])
        v=self.f.view()
        self.assertEqual(v["active_manifest"],self.f.m)
        self.assertEqual(v["state"],"awaiting_observations")
        self.scan(self.rows(self.f.m)+self.rows(m,100))
        self.assertEqual(self.f.view()["active_manifest"],m)
        self.assertEqual(self.f.view()["state"],"agreed_observed")
        self.f.a=SharedDirection(self.f.k,self.f.a.store)
        self.assertEqual(self.f.view()["active_manifest"],m)

    def test_v02_two_independent_replicas_and_future_vote(self):
        rows=self.rows(self.f.m)
        self.scan(rows)
        self.scan(rows,self.f.b,self.f.pid2,11)
        m=self.next()
        self.revise(m)
        both=rows+self.rows(m,100)
        self.scan(both,self.f.b,self.f.pid2,11)
        self.assertEqual(self.f.b.show(self.f.pid2,owner=11,policy=self.f.p)["active_manifest"],self.f.m)
        self.f.b.revise(self.f.pid2,m,owner=11,policy=self.f.p,message_id=3)
        self.scan(both,self.f.b,self.f.pid2,11)
        self.scan(both)
        self.assertEqual(self.f.view()["active_sha256"],self.f.b.show(self.f.pid2,owner=11,policy=self.f.p)["active_sha256"])

    def test_v03_no_unilateral_fork_or_scope_change(self):
        with self.assertRaises(ValueError):
            self.revise()
        self.scan(self.rows(self.f.m))
        for m in (dict(self.next(),previous_sha256="b"*64),dict(self.next(),number=8),
                  dict(self.next(),direction=self.f.m["direction"])):
            with self.assertRaises(ValueError):
                self.revise(m)
        self.revise()
        with self.assertRaises(ValueError):
            self.f.a.revise(self.f.pid,dict(self.next(),direction="Fork"),owner=10,policy=self.f.p,message_id=4)

    def test_v04_missing_or_edited_old_receipt_rolls_back_new_votes(self):
        rows=self.rows(self.f.m)
        self.scan(rows)
        self.revise()
        future=self.rows(self.next(),100)
        for bad in (rows[1:]+future,[dict(rows[0],body=rows[0]["body"]+" ")] + rows[1:]+future):
            with self.assertRaises(ValueError):
                self.scan(bad)
            self.assertEqual(self.f.view()["receipts"],[])
            self.assertEqual(self.f.view()["active_manifest"],self.f.m)

    def test_v05_conflicting_vote_rolls_back_entire_scan(self):
        rows=self.rows(self.f.m)
        with self.assertRaises(ValueError):
            self.scan([rows[0],dict(rows[1],author_id=101)])
        # Wrong author with valid participant is a conflict, not an agreement.
        self.assertEqual(self.f.view()["receipts"],[])

    def test_v06_transport_incomplete_and_complete(self):
        ad=Mock()
        ad.identity.return_value="owner/repo"
        rows=self.rows(self.f.m)
        with patch("project_direction_transport.surface",return_value=dict(number=7,state="open")), \
                patch("project_direction_transport.comment",side_effect=lambda repo,raw,issue:raw):
            ad.get.side_effect=[({}, ""), (rows,'rel="next"'), ([], 'rel="next"')]
            self.assertEqual(scan_one(self.f.a,ad,self.f.p,permitted=lambda:True,admit=lambda f:f()),"incomplete")
            self.assertEqual(self.f.view()["receipts"],[])
            ad.get.side_effect=[({}, ""), (rows,"")]
            self.assertEqual(scan_one(self.f.a,ad,self.f.p,permitted=lambda:True,admit=lambda f:f()),"observed")
            self.assertEqual(self.f.view()["state"],"agreed_observed")
            ad.get.side_effect=[({}, ""), (rows[1:],"")]
            self.assertEqual(scan_one(self.f.a,ad,self.f.p,permitted=lambda:True,admit=lambda f:f()),"conflict")
            self.assertEqual(self.f.view()["scan_state"],"conflict")

    def test_v07_stale_generation_never_scans(self):
        ad=Mock()
        self.assertIsNone(scan_one(self.f.a,ad,replace(self.f.p,generation=1),
            permitted=lambda:True,admit=lambda f:f()))
        ad.identity.assert_not_called()
