"""SEC-02e3a: revocation during a single operation, real mission journals."""
from dataclasses import asdict
from unittest import TestCase
from unittest.mock import Mock
from capability_gateway import parse_request
from collaboration_protocol import manifest_digest
from github_gateway_mutation import Submission,MutationResult
from mission_gateway import MissionGateway
import test_mission_gateway as fixture


class FreshAuthorityTests(TestCase):
    def setUp(self):
        self.f=fixture.MissionGatewayTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.b=self.f.claim(enabled=True)
        self.raw=self.f.raw(self.b)
        self.adapter=Mock()

    def policy(self):
        return self.f.host._mission_policy(self.f.f.gen)

    def close_origin(self):
        self.f.f.a.close(self.f.f.m["id"],42)

    def submission(self,grant,raw):
        req=parse_request(raw)
        return Submission(grant.digest(),req.request_id,manifest_digest(asdict(req)),
            req.operation,"R_fixture",None,None,self.b.base_tree,"1"*64)

    def run_operation(self):
        return self.f.bridge.run(self.b,self.raw,self.f.policy,self.adapter,
            enabled=True,policy_reader=self.policy)

    def test_revocation_after_preflight_blocks_submission(self):
        def execute(g,raw,facts,*,permitted,begin_submission):
            self.assertTrue(permitted())
            s=self.submission(g,raw)
            self.close_origin()
            self.assertFalse(begin_submission(s))
            return MutationResult("not_submitted",s,"host_reservation_denied")
        self.adapter.execute.side_effect=execute
        result=self.run_operation()
        self.assertEqual(result.state,"not_submitted")
        self.assertEqual(self.f.ledger.status(self.b.mission_id)[0]["state"],"not_submitted")

    def test_revocation_after_reservation_before_post_blocks(self):
        def execute(g,raw,facts,*,permitted,begin_submission):
            s=self.submission(g,raw)
            self.assertTrue(begin_submission(s))
            self.close_origin()
            self.assertFalse(permitted())
            return MutationResult("not_submitted",s,"authority_changed")
        self.adapter.execute.side_effect=execute
        self.assertEqual(self.run_operation().state,"not_submitted")
        self.assertEqual(self.f.ledger.status(self.b.mission_id)[0]["state"],"not_submitted")

    def test_policy_failure_fails_closed_before_remote_io(self):
        def fail():
            raise OSError("policy unavailable")
        result=self.f.bridge.run(self.b,self.raw,self.f.policy,self.adapter,
            enabled=True,policy_reader=fail)
        self.assertIsNone(result)
        self.assertEqual(self.adapter.mock_calls,[])
        self.assertEqual(self.f.ledger.status(self.b.mission_id),[])

    def test_transaction_guard_rechecked_despite_unchanged_snapshot(self):
        active=True
        def guard(db,origin,policy,now):
            self.assertTrue(db.in_transaction)
            return active
        self.f.bridge=MissionGateway(self.f.store,self.f.ledger,local_guard=guard)
        def execute(g,raw,facts,*,permitted,begin_submission):
            nonlocal active
            s=self.submission(g,raw)
            self.assertTrue(permitted())
            active=False
            self.assertFalse(begin_submission(s))
            return MutationResult("not_submitted",s,"host_reservation_denied")
        self.adapter.execute.side_effect=execute
        result=self.f.bridge.run(self.b,self.raw,self.f.policy,self.adapter,
            enabled=True,policy_reader=lambda:self.f.policy)
        self.assertEqual(result.state,"not_submitted")

    def test_production_guard_requires_live_reader(self):
        bridge=MissionGateway(self.f.store,self.f.ledger,local_guard=lambda *a:True)
        self.assertIsNone(bridge.run(self.b,self.raw,self.f.policy,self.adapter,enabled=True))
        self.assertEqual(self.adapter.mock_calls,[])

    def test_late_receipt_is_historical(self):
        def execute(g,raw,facts,*,permitted,begin_submission):
            s=self.submission(g,raw)
            self.assertTrue(begin_submission(s))
            self.assertTrue(permitted())
            self.close_origin()
            self.assertFalse(permitted())
            return MutationResult("observed",s,"matching_mutation_response",
                g.base_sha,self.b.base_tree,"REF_fixture",False)
        self.adapter.execute.side_effect=execute
        self.assertEqual(self.run_operation().state,"observed")
        record=self.f.ledger.status(self.b.mission_id)[0]
        self.assertEqual(record["state"],"observed")
        self.assertFalse(record["result"]["authority_live_after"])
