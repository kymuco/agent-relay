"""SEC-02e3b: real protocol replica plus controlled remote observations."""
from dataclasses import replace
from contextlib import closing
from unittest import TestCase
from unittest.mock import Mock
from gateway_remote_authority import RemoteAuthority,FRESH_SECONDS
from mission_gateway import MissionGateway
from github_gateway_mutation import Submission,MutationResult
from capability_gateway import parse_request
from collaboration_protocol import encode,manifest_digest
from dataclasses import asdict
import test_mission_gateway as fixture


class RemoteFenceTests(TestCase):
    def setUp(self):
        self.f=fixture.MissionGatewayTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.b=self.f.bridge.claim(self.f.mid,self.f.wid,99,self.f.policy,enabled=True)
        self.assertIsNotNone(self.b)
        self.t=0
        self.remote=RemoteAuthority(self.f.host,monotonic=lambda:self.t)
        self.git=self.f.f.a
        self.posts=len(self.f.f.remote.posts)

    def policy(self):
        return self.f.host._mission_policy(self.f.f.gen)

    def test_fresh_complete_all_routes_no_publication(self):
        calls=[]
        original=self.git.request
        def request(path,body=None):
            self.assertIsNone(body)
            calls.append(path)
            return original(path,body)
        self.git.request=request
        proof=self.remote.refresh(self.b,self.policy)
        self.assertTrue(callable(proof))
        self.assertTrue(proof())
        self.assertTrue(any("/issues/1/comments?" in p for p in calls))
        self.assertTrue(any("/issues/2/comments?" in p for p in calls))
        self.assertEqual(len(self.f.f.remote.posts),self.posts)
        self.t=FRESH_SECONDS+1
        self.assertFalse(proof())

    def test_closed_or_incomplete_route_blocks_even_with_cached_origin(self):
        self.assertIsNotNone(self.remote.refresh(self.b,self.policy))
        self.f.f.remote.incomplete=True
        self.assertIsNone(self.remote.refresh(self.b,self.policy))
        self.f.f.remote.incomplete=False
        self.f.f.remote.issues[0]["state"]="closed"
        self.assertIsNone(self.remote.refresh(self.b,self.policy))

    def test_edited_historical_receipt_blocks(self):
        self.assertIsNotNone(self.remote.refresh(self.b,self.policy))
        self.f.f.remote.comments[-1]["body"]="removed formal receipt"
        self.assertIsNone(self.remote.refresh(self.b,self.policy))

    def test_identity_mismatch_or_busy_scanner_denies(self):
        bad=replace(self.b,grant=replace(self.b.grant,repository_id=55))
        self.assertIsNone(self.remote.refresh(bad,self.policy))
        with self.git._scan_lock:
            self.assertIsNone(self.remote.refresh(self.b,self.policy))

    def test_local_invalidation_or_revocation_invalidates_proof(self):
        proof=self.remote.refresh(self.b,self.policy)
        self.assertTrue(proof())
        with closing(self.git.store.connect()) as db,db:
            db.execute("UPDATE dynamic_route_context SET body=? WHERE number=1",
                (encode(dict(usable=False,state="scanning")),))
        self.assertFalse(proof())
        proof=self.remote.refresh(self.b,self.policy)
        self.assertTrue(proof())
        self.f.f.a.close(self.f.f.m["id"],42)
        self.assertFalse(proof())

    def test_gateway_rechecks_proof_after_durable_submission(self):
        bridge=MissionGateway(self.f.store,self.f.ledger,remote_guard=self.remote.refresh)
        adapter=Mock()
        def execute(g,raw,facts,*,permitted,begin_submission):
            req=parse_request(raw)
            s=Submission(g.digest(),req.request_id,manifest_digest(asdict(req)),
                req.operation,"R_fixture",None,None,self.b.base_tree,"1"*64)
            self.assertTrue(begin_submission(s))
            self.t=FRESH_SECONDS+1
            self.assertFalse(permitted())
            return MutationResult("not_submitted",s,"authority_changed")
        adapter.execute.side_effect=execute
        result=bridge.run(self.b,self.f.raw(self.b),self.f.policy,adapter,
            enabled=True,policy_reader=self.policy)
        self.assertEqual(result.state,"not_submitted")
        self.assertEqual(self.f.ledger.status(self.b.mission_id)[0]["state"],"not_submitted")

    def test_gateway_failed_scan_never_admits_submission(self):
        bridge=MissionGateway(self.f.store,self.f.ledger,remote_guard=self.remote.refresh)
        adapter=Mock()
        def execute(g,raw,facts,*,permitted,begin_submission):
            req=parse_request(raw)
            s=Submission(g.digest(),req.request_id,manifest_digest(asdict(req)),
                req.operation,"R_fixture",None,None,self.b.base_tree,"1"*64)
            self.f.f.remote.incomplete=True
            self.assertFalse(begin_submission(s))
            return MutationResult("not_submitted",s,"host_reservation_denied")
        adapter.execute.side_effect=execute
        result=bridge.run(self.b,self.f.raw(self.b),self.f.policy,adapter,
            enabled=True,policy_reader=self.policy)
        self.assertEqual(result.state,"not_submitted")
        self.assertEqual(self.f.ledger.status(self.b.mission_id)[0]["state"],"not_submitted")
