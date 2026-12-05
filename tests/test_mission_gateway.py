"""SEC-02d1: real shared mission admission and fake GitHub transport."""
from dataclasses import replace
from contextlib import closing
import json
from unittest import TestCase
from capability_gateway import SCHEMA
from mission_admission import AdmissionFacts
from gateway_ledger import GatewayLedger
from mission_gateway import MissionGateway
from github_gateway_mutation import Submission,MutationResult
from collaboration_protocol import manifest_digest
import test_collaboration_dynamic_native as fixture


class MissionGatewayTests(TestCase):
    def setUp(self):
        self.f=fixture.NativeBridgeTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.setup_bridge()
        self.f.accepted()
        self.f.enable()
        self.f.step()
        self.host=self.f.host
        self.store=self.host.missions
        self.policy=self.host._mission_policy(self.f.gen)
        self.mid=self.f.latest()["mission_id"]
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision=dict(
            action="propose_task",reason="Implement agreed path",task="Implement boundary check"))
        m=self.store.reserve_dispatch(self.policy,AdmissionFacts(True,False,{"status":"idle","id":0}))
        self.assertIsNotNone(m)
        self.branch=m["dispatch"]["branch"]
        self.wid=42
        self.assertTrue(self.store.bind_dispatch(self.mid,self.branch,self.wid))
        self.assertTrue(self.store.pin_initial_base(self.mid,self.wid,self.policy,
            base_ref="refs/heads/main",base_sha="b"*40,base_tree="c"*40))
        self.ledger=GatewayLedger(self.host.journal,self.host.control)
        self.bridge=MissionGateway(self.store,self.ledger)

    def claim(self,**kw):
        return self.bridge.claim(self.mid,self.wid,55,self.policy,**kw)

    def raw(self,b,op="create_branch",rid="1"*32,**kw):
        v=dict(schema=SCHEMA,request_id=rid,authority_sha256=b.grant.digest(),
            repository=b.grant.repository,branch=b.grant.branch,expected_sha=b.grant.base_sha,operation=op)
        v.update(kw)
        return json.dumps(v)

    def test_exclusive_existing_turn_no_new_budget(self):
        self.assertIsNone(self.claim())
        b=self.claim(enabled=True)
        self.assertIsNotNone(b)
        self.assertEqual(b.grant.paths,("a.py",))
        self.assertEqual(b.grant.base_sha,"b"*40)
        self.assertEqual(b.grant.authority_id,self.mid)
        self.assertIsNone(self.claim(enabled=True))
        self.assertFalse(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        m=self.f.latest()
        self.assertEqual(m["used_worker_turns"],1)
        self.assertEqual(m["used_tasks"],1)

    def test_legacy_turn_started_prevents_gateway_claim(self):
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.assertIsNone(self.claim(enabled=True))

    def test_exact_path_and_branch_order_checked_before_transport(self):
        b=self.claim(enabled=True)
        from unittest.mock import Mock
        adapter=Mock()
        raw=self.raw(b,"read_file",path="other.py")
        self.assertIsNone(self.bridge.run(b,raw,self.policy,adapter,enabled=True))
        raw=self.raw(b,"commit_files",edits=[dict(path="a.py",expected_blob=None,text="x")])
        self.assertIsNone(self.bridge.run(b,raw,self.policy,adapter,enabled=True))
        self.assertEqual(adapter.mock_calls,[])
        self.assertEqual(self.ledger.status(self.mid),[])

    def test_revocation_and_control_stop_block_operations(self):
        from unittest.mock import Mock
        b=self.claim(enabled=True)
        self.f.a.close(self.f.m["id"],42)
        fresh=self.host._mission_policy(self.f.gen)
        a=Mock()
        self.assertIsNone(self.bridge.run(b,self.raw(b),fresh,a,enabled=True))
        self.host.control.stop()
        self.assertIsNone(self.bridge.run(b,self.raw(b),self.policy,a,enabled=True))
        self.assertEqual(a.mock_calls,[])

    def test_returned_or_interrupted_turn_cannot_reopen(self):
        from unittest.mock import Mock
        b=self.claim(enabled=True)
        self.store.record_worker_return(self.mid)
        a=Mock()
        self.assertIsNone(self.bridge.run(b,self.raw(b),self.policy,a,enabled=True))
        self.assertEqual(a.mock_calls,[])
        self.assertIsNone(self.claim(enabled=True))

    def test_mutation_sequence_uses_one_direct_child_only(self):
        from unittest.mock import Mock
        from dataclasses import asdict
        from capability_gateway import parse_request
        b=self.claim(enabled=True)
        adapter=Mock()
        def execute(grant,raw,facts,*,permitted,begin_submission):
            req=parse_request(raw)
            create=req.operation=="create_branch"
            s=Submission(grant.digest(),req.request_id,manifest_digest(asdict(req)),req.operation,
                "R_fixture",None if create else "REF_fixture",None if create else grant.base_sha,
                b.base_tree if create else "d"*40,"1"*64)
            self.assertTrue(permitted())
            self.assertTrue(begin_submission(s))
            return MutationResult("observed",s,"matching_mutation_response",
                grant.base_sha if create else "e"*40,s.expected_tree,"REF_fixture",True)
        adapter.execute.side_effect=execute
        create=self.raw(b)
        commit=self.raw(b,"commit_files",rid="2"*32,edits=[dict(path="a.py",expected_blob=None,text="x")])
        self.assertEqual(self.bridge.run(b,create,self.policy,adapter,enabled=True).state,"observed")
        self.assertEqual(self.bridge.run(b,commit,self.policy,adapter,enabled=True).state,"observed")
        self.assertIsNone(self.bridge.run(b,self.raw(b,"commit_files",rid="3"*32,
            edits=[dict(path="a.py",expected_blob=None,text="y")]),self.policy,adapter,enabled=True))
        self.assertEqual(adapter.execute.call_count,2)
