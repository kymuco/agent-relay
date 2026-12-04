"""NA-09.7b2a publication reservation, independent receipt, uncertain POST."""
from unittest import TestCase
from unittest.mock import Mock,patch
from dataclasses import replace
import test_project_shared_direction as fixture
from collaboration_protocol import manifest_digest
from project_shared_direction import SharedDirection,vote
from project_direction_outbox import queue,wire,live
from project_direction_transport import scan_one


class PublicationTests(TestCase):
    def setUp(self):
        self.f=fixture.DirectionTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.now=1000
        self.f.k.clock=lambda:self.now
        self.f.a=SharedDirection(self.f.k,self.f.a.store,transport_connected=True,publish_enabled=True)
        self.f.prep()
        self.sha=manifest_digest(self.f.m)
        self.ad=Mock()
        self.ad.identity.return_value="owner/repo"
        self.addCleanup(patch.stopall)
        patch("project_direction_transport.surface",return_value=dict(number=7,state="open")).start()
        patch("project_direction_transport.comment",side_effect=lambda repo,raw,issue:raw).start()

    def enqueue(self,sha=None,minutes=5,msg=3):
        return queue(self.f.a,self.f.pid,sha or self.sha,minutes,owner=10,policy=self.f.p,message_id=msg)

    def scan(self,rows=(),link="",admit=lambda f:f(),permitted=lambda:True):
        self.ad.get.side_effect=[({},""),(list(rows),link)]+([([],link)] if link else [])
        return scan_one(self.f.a,self.ad,self.f.p,permitted=permitted,admit=admit)

    def row(self,actor):
        return dict(remote_id=1000+self.f.accounts[actor],author_id=self.f.accounts[actor],
            body=wire(self.f.m,actor))

    def state(self):
        return self.f.view()["publication"]["state"]

    def test_p01_explicit_exact_authority_and_replay(self):
        self.assertIsNone(self.f.view()["publication"])
        self.scan()
        self.ad.request.assert_not_called()
        with self.assertRaises(ValueError):
            self.enqueue("b"*64)
        eid=self.enqueue()
        self.assertEqual(self.enqueue(),eid)
        self.assertEqual(eid,vote(self.f.m,"ragna")["event_id"])
        self.assertEqual(self.state(),"queued")
        with self.assertRaises(ValueError):
            self.enqueue(msg=4)

    def test_p02_post_response_is_not_observation(self):
        self.enqueue()
        self.assertEqual(self.scan(),"publication_unconfirmed")
        self.ad.request.assert_called_once_with("/repos/owner/repo/issues/7/comments",
            {"body":wire(self.f.m,"ragna")})
        self.assertEqual(self.state(),"claimed")
        self.assertEqual(self.f.view()["receipts"],[])
        self.scan([self.row("ragna")])
        self.assertEqual(self.state(),"observed")
        self.assertEqual(self.f.view()["state"],"awaiting_observations")
        self.scan([self.row("ragna"),self.row("yuki")])
        self.assertEqual(self.f.view()["state"],"agreed_observed")
        self.ad.request.assert_called_once()

    def test_p03_lost_response_restart_never_reposts(self):
        self.enqueue()
        self.ad.request.side_effect=OSError("fixture lost response")
        self.assertEqual(self.scan(),"publication_uncertain")
        self.assertEqual(self.state(),"claimed")
        self.f.a=SharedDirection(self.f.k,self.f.a.store,transport_connected=True,publish_enabled=True)
        self.scan()
        self.ad.request.assert_called_once()
        self.scan([self.row("ragna")])
        self.assertEqual(self.state(),"observed")

    def test_p04_incomplete_or_conflicting_scan_does_not_post(self):
        self.enqueue()
        self.assertEqual(self.scan(link='rel="next"'),"incomplete")
        self.assertEqual(self.state(),"queued")
        self.assertEqual(self.scan([dict(self.row("yuki"),author_id=101)]),"conflict")
        self.assertEqual(self.state(),"queued")
        self.ad.request.assert_not_called()

    def test_p05_expiry_disable_and_generation(self):
        self.enqueue(minutes=1)
        self.now+=60
        self.scan()
        self.assertEqual(self.state(),"expired")
        self.ad.request.assert_not_called()
        self.assertIsNone(scan_one(self.f.a,self.ad,replace(self.f.p,generation=1),
            permitted=lambda:True,admit=lambda f:f()))
        self.f.a.publish_enabled=False
        with self.assertRaises(ValueError):
            self.enqueue(msg=4)

    def test_p06_stop_after_claim_does_not_post_or_replay(self):
        self.enqueue()
        def gate(fn):
            c=fn()
            return c
        calls=[True]
        def permit():
            # Permit the scan and its transaction, then stop at the
            # post boundary, without relying on wall time.
            return calls[0]
        def admit(fn):
            c=gate(fn)
            if isinstance(c,dict) and "event_id" in c:
                calls[0]=False
            return c
        self.scan(admit=admit,permitted=permit)
        self.assertEqual(self.state(),"claimed")
        self.ad.request.assert_not_called()
        self.scan()
        self.ad.request.assert_not_called()

    def test_p07_existing_exact_vote_satisfies_queue_without_post(self):
        self.enqueue()
        self.scan([self.row("ragna")])
        self.assertEqual(self.state(),"observed")
        self.ad.request.assert_not_called()

    def test_p08_revision_must_be_explicitly_authorized_again(self):
        self.enqueue()
        self.scan([self.row("ragna"),self.row("yuki")])
        m=dict(self.f.m,revision=2,previous_sha256=self.sha,direction="Revised")
        self.f.a.revise(self.f.pid,m,owner=10,policy=self.f.p,message_id=4)
        self.scan([self.row("ragna"),self.row("yuki")])
        self.ad.request.assert_not_called()
        self.assertIsNone(self.f.view()["publication"])
        self.enqueue(manifest_digest(m),msg=5)
        self.scan([self.row("ragna"),self.row("yuki")])
        self.ad.request.assert_called_once()
