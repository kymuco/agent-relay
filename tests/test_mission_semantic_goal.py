"""AR2: real remote mission claim, shared Gateway receipts, semantic verdict."""
import json
from threading import Event, Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from dataclasses import replace

from agent_relay import AgentRelay
from gateway_cwa import GatewayCwaTransport
from gateway_cognition import GatewayCognition
from mission_remote_goal_state import RemoteGoal
from mission_state import MissionStore
import test_mission_remote_lifecycle as lifecycle
from test_gateway_cwa import ProtectedCwaTests


class SemanticGoalTests(TestCase):
    def setUp(self):
        f=lifecycle.RemoteLifecycleTests()
        f.defer_goal=True
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f=f
        p=ProtectedCwaTests()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.journal=f.store.journal
        p.transport=GatewayCwaTransport(p.client,p.journal,p.control)
        self.p=p
        self.cognition=GatewayCognition(p.transport)
        self.policy=f.policy
        self.lane=RemoteGoal(f.store)
        self.lane.scoped_exchange=True
        self.req=self.lane.claim(self.policy,f.projects)
        self.assertIsNotNone(self.req)
        self.host=SimpleNamespace(missions=f.store,control=p.control,
            _shutdown=Event(),_native_worker_lock=Lock(),
            _remote_goal_route=lambda:(self.cognition,f.projects),
            _run_permitted=lambda gen:p.control.permits(gen),
            _mission_policy=lambda gen=None:self.policy)

    def response(self,status="satisfied",refs=None):
        return dict(schema_version=2,criteria=[
            dict(criterion_id=c["criterion_id"],status=status,reason="Fixture assessment",
                 evidence_ids=["RF01","RQ01"] if refs is None else refs)
            for c in self.f.goal_contract["criteria"]])

    def status(self):
        return self.f.store.latest(self.f.policy)["remote_goal"]

    def run_host(self,response,**kw):
        self.host._native_worker_lock.acquire()
        with self.p.send(json.dumps(response),**kw):
            AgentRelay._run_remote_goal(self.host,self.req,self.req["generation"])
        self.assertFalse(self.host._native_worker_lock.locked())

    def test_host_semantic_response_is_bound_and_completion_remains_separate(self):
        self.run_host(self.response())
        self.assertEqual(self.status()["state"],"observed")
        self.assertEqual(self.req.get("cognition_protocol"),"gateway.scoped.v1")
        intent,ack,receipt=self.p.rows()[0]
        self.assertEqual(json.loads(intent)["purpose"],"gateway.mission_goal")
        self.assertIsNotNone(ack)
        self.assertIsNotNone(receipt)
        m=self.f.store.latest(self.f.policy)
        self.assertEqual(m["status"],"active")
        self.assertEqual(m["used_decisions"],3)
        self.assertFalse(m["remote_goal"]["formal_finish_authorized"])
        req=self.f.store.claim_completion(self.f.policy,idle=True,mode="automatic",
                                          remote_projects=self.f.projects)
        self.assertIsNotNone(req)
        result=self.f.store.finish_completion(req,self.f.policy,idle=True,head=self.f.head,
            observed_at=int(self.f.store.clock()),remote_projects=self.f.projects)
        self.assertEqual(result["state"],"completed")

    def test_raw_legacy_text_cannot_settle_scoped_claim(self):
        c=self.f.goal_contract
        response=dict(self.response(),schema_version=1,manifest_sha256=c["manifest_sha256"],
                      contract_sha256=c["contract_sha256"])
        self.assertTrue(self.lane.finish(self.req,self.policy,self.f.projects,
                                         text=json.dumps(response),permitted=True))
        self.assertEqual(self.status()["state"],"failed")
        self.assertIsNone(self.f.store.claim_completion(self.policy,idle=True,mode="automatic",
                                                         remote_projects=self.f.projects))

    def test_scope_change_before_ack_blocks_dispatch(self):
        def revoke():
            self.policy=replace(self.policy,execution_enabled=False)
        self.run_host(self.response(),before_ack=revoke)
        self.assertEqual(self.p.rows()[0][1:],(None,None))
        self.assertNotEqual(self.status()["state"],"observed")

    def test_scope_change_after_ack_keeps_receipt_without_assessment(self):
        def revoke():
            self.policy=replace(self.policy,execution_enabled=False)
        self.run_host(self.response(),after_ack=revoke)
        self.assertIsNotNone(self.p.rows()[0][2])
        self.assertNotEqual(self.status()["state"],"observed")

    def test_invented_evidence_never_satisfies(self):
        self.run_host(self.response(refs=["invented"]))
        self.assertEqual(self.status()["state"],"failed")
        self.assertEqual(self.status()["reason"],"evidence_identity")

    def test_unknown_is_not_completion(self):
        self.run_host(self.response(status="unknown",refs=[]))
        self.assertEqual(self.status()["state"],"observed")
        self.assertIsNone(self.f.store.claim_completion(self.policy,idle=True,mode="automatic",
                                                         remote_projects=self.f.projects))

    def test_same_prompt_foreign_attempt_never_settles(self):
        from collaboration_protocol import encode
        from mission_remote_goal import SCOPED_PURPOSE
        original=self.lane.prompt_for(self.req,self.policy,self.f.projects)
        with self.p.send(json.dumps(self.response())):
            reply=self.p.transport.scoped_turn(original,purpose=SCOPED_PURPOSE,
                attempt_id="foreign-goal",snapshot=encode(self.req),
                generation=self.req["generation"],live=lambda db:True)
        self.assertTrue(self.lane.finish(self.req,self.policy,self.f.projects,
            conversation_id=reply.conversation_id,permitted=True))
        self.assertEqual(self.status()["state"],"failed")
        self.assertEqual(self.status()["reason"],"receipt_unverified")

    def test_corrupt_receipt_never_settles(self):
        from collaboration_protocol import encode
        from mission_remote_goal import SCOPED_PURPOSE,attempt_id
        from contextlib import closing
        original=self.lane.prompt_for(self.req,self.policy,self.f.projects)
        with self.p.send(json.dumps(self.response())):
            reply=self.p.transport.scoped_turn(original,purpose=SCOPED_PURPOSE,
                attempt_id=attempt_id(self.req),snapshot=encode(self.req),
                generation=self.req["generation"],live=lambda db:
                    self.lane.dispatch_live(db,self.req,self.policy,self.f.projects,original))
        with closing(self.f.store.journal._connect()) as db,db:
            db.execute("UPDATE gateway_cwa_turns SET receipt=x'7b7d' WHERE id=?",
                       (attempt_id(self.req),))
        self.assertTrue(self.lane.finish(self.req,self.policy,self.f.projects,
            conversation_id=reply.conversation_id,permitted=True))
        self.assertEqual(self.status()["state"],"failed")
        self.assertEqual(self.status()["reason"],"receipt_unverified")

    def test_protocol_rejects_technical_echo_or_completion_field(self):
        response=dict(self.response(),formal_finish_authorized=True)
        self.run_host(response)
        self.assertEqual(self.status()["state"],"failed")
        self.assertEqual(self.status()["reason"],"format_fields")

    def test_semantic_and_legacy_normalize_to_identical_assessment(self):
        from mission_remote_goal import parse
        c=self.f.goal_contract
        semantic=self.response()
        legacy=dict(semantic,schema_version=1,manifest_sha256=c["manifest_sha256"],
                    contract_sha256=c["contract_sha256"])
        self.assertEqual(parse(json.dumps(semantic),c,semantic=True),
                         parse(json.dumps(legacy),c))
        p=self.lane.prompt_for(self.req,self.policy,self.f.projects)
        self.assertIn("schema_version (2) and criteria",p)
        self.assertNotIn("Use exact digest strings",p)

    def test_restart_claim_has_no_replay_or_refund(self):
        restarted=RemoteGoal(MissionStore(self.f.store.journal,clock=self.f.store.clock),
                             scoped_exchange=True)
        self.assertEqual(restarted.recover(),1)
        self.assertIsNone(restarted.claim(self.policy,self.f.projects))
        self.assertIsNone(restarted.prompt_for(self.req,self.policy,self.f.projects))
        self.assertFalse(restarted.finish(self.req,self.policy,self.f.projects,
                                         conversation_id="fabricated",permitted=True))
        self.assertEqual(self.status()["state"],"interrupted")
        self.assertEqual(self.f.store.latest(self.f.policy)["used_decisions"],3)
        self.assertEqual(self.p.rows(),[])

    def test_route_replaced_after_return_cannot_apply(self):
        original=self.p.transport.scoped_turn
        def replace_route(*a,**kw):
            reply=original(*a,**kw)
            other=GatewayCognition(self.p.transport)
            self.host._remote_goal_route=lambda:(other,self.f.projects)
            return reply
        with patch.object(self.p.transport,"scoped_turn",side_effect=replace_route):
            self.run_host(self.response())
        self.assertIsNotNone(self.p.rows()[0][2])
        self.assertEqual(self.status()["state"],"discarded")
