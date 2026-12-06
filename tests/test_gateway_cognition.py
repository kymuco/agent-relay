"""Real mission and negotiation journals, simulated fixed model API."""
from contextlib import closing
from unittest import TestCase
from unittest.mock import Mock
from types import SimpleNamespace
import io
import json

from agent_relay import AgentRelay
from gateway_cognition import GatewayCognition
from gateway_model import ProposalTransport
from github_work import ChatRegistry
from mission_cognition import MissionCognition
from collaboration_commitment_negotiation import run_turn
import test_mission_cognition as missions
import test_collaboration_commitment_negotiation as negotiation


def response(text):
    return io.BytesIO(json.dumps(dict(choices=[dict(index=0,finish_reason="stop",
        message=dict(role="assistant",content=text))])).encode())


class CognitionGatewayTests(TestCase):
    def model(self,text):
        opener=Mock()
        opener.open.side_effect=lambda *a,**kw:response(text)
        return GatewayCognition(ProposalTransport("openai","test-model","k"*32,opener=opener)),opener

    def test_mission_claim_and_decision_without_cwa_or_remote_id(self):
        f=missions.CognitionTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.create()
        claim=f.store.claim_cognition(f.policy)
        gateway,opener=self.model(json.dumps(f.decision))
        registry=ChatRegistry(str(f.root/"chats.json"),main_id="main")
        send=Mock()
        c=MissionCognition(Mock(),registry,send,agent_name="Ragna")
        c.stateless=gateway.mission_text
        decision=c.turn(claim)
        self.assertEqual(decision,f.decision)
        self.assertTrue(f.store.finish_cognition(claim["mission_id"],f.policy,decision=decision))
        self.assertEqual(f.store.latest(f.policy)["used_decisions"],1)
        self.assertEqual(f.store.latest(f.policy)["used_tasks"],0)
        self.assertIsNone(registry.get("mission"))
        send.assert_not_called()
        self.assertEqual(opener.open.call_count,1)

    def test_dynamic_turn_uses_existing_debit_and_outbox(self):
        f=negotiation.NegotiationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        gateway,opener=self.model(json.dumps(f.offer()))
        host=Mock()
        host._gateway_cwa_blocked=True
        host._gateway_cognition=gateway
        client=Mock()
        def send(prompt,**kw):
            return AgentRelay._cwa_send(host,prompt,**kw)
        self.assertTrue(run_turn(f.a,f.control,client,send,generation=f.gen,
            owners=f.owners,permitted=f.permitted))
        self.assertEqual(f.view(f.a)["commitments"],[])
        self.assertIsNotNone(f.reserve(f.a))
        with closing(f.a.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(1,))
            cid=db.execute("SELECT conversation_id FROM dynamic_turns").fetchone()[0]
            self.assertTrue(cid.startswith("gateway-turn:"))
        client.send.assert_not_called()
        self.assertEqual(opener.open.call_count,1)

    def test_fresh_local_correlation_never_provider_session(self):
        gateway,opener=self.model('{"action":"wait"}')
        kw=dict(purpose="collaboration.dynamic_negotiation",conversation=None,
            temporary=False,verify_final_text=True)
        a=gateway.collaboration("one",**kw)
        b=gateway.collaboration("two",**kw)
        self.assertNotEqual(a.conversation.conversation_id,b.conversation.conversation_id)
        body=json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(body["messages"],[dict(role="user",content="two")])
        self.assertNotIn("conversation",body)
        self.assertNotIn("tools",body)

    def test_unknown_purpose_and_unsupported_options_denied_before_model(self):
        gateway,opener=self.model("x")
        kw=dict(purpose="collaboration.dynamic_negotiation",conversation=None,
            temporary=False,verify_final_text=True)
        for changes in (dict(purpose="chat"),dict(purpose="work#1.developer"),
                        dict(conversation="remote-id"),dict(media=["secret"]),
                        dict(temporary=True),dict(verify_final_text=False)):
            with self.assertRaisesRegex(ValueError,"gateway_opaque_cwa_denied"):
                gateway.collaboration("x",**{**kw,**changes})
        opener.open.assert_not_called()
        with self.assertRaises(ValueError):
            GatewayCognition(Mock())

    def test_review_and_objective_are_explicit_only(self):
        gateway,opener=self.model("{}")
        for purpose in ("collaboration.dynamic_source_review","collaboration.dynamic_objective_assessment"):
            result=gateway.collaboration("snapshot",purpose=purpose,conversation=None,
                temporary=False,verify_final_text=True)
            self.assertEqual(result.text,"{}")
        self.assertEqual(opener.open.call_count,2)

    def test_stop_after_model_prevents_negotiation_publication(self):
        f=negotiation.NegotiationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        gateway,opener=self.model(json.dumps(f.offer()))
        def stop(*args,**kw):
            f.control.stop()
            return response(json.dumps(f.offer()))
        opener.open.side_effect=stop
        self.assertTrue(run_turn(f.a,f.control,Mock(),
            lambda prompt,**kw:gateway.collaboration(prompt,**{k:v for k,v in kw.items() if k!="client"}),
            generation=f.gen,owners=f.owners,permitted=f.permitted))
        self.assertIsNone(f.reserve(f.a))
        self.assertEqual(f.view(f.a)["commitments"],[])
