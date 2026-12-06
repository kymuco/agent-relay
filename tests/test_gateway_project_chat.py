"""SEC-02e2b2: protected project decisions and main text-only route."""
from unittest import TestCase
from unittest.mock import Mock
import json

from agent_relay import AgentRelay
from gateway_cognition import GatewayCognition,PROJECT_PURPOSES
from gateway_model import ProposalTransport
import test_gateway_cognition as models
import test_gateway_route_fence as routes
import test_project_intent_cognition as intents


class ProjectAndMainTests(TestCase):
    def model(self,text):
        opener=Mock()
        opener.open.side_effect=lambda *a,**kw:models.response(text)
        return GatewayCognition(ProposalTransport("openai","test-model","k"*32,opener=opener)),opener

    def test_project_intent_real_claim_and_advisory_settlement(self):
        f=intents.IntentCognitionTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        iid=f.receive()
        claim=f.c.claim(f.policy)
        gateway,opener=self.model(json.dumps(f.decision(claim)))
        host=Mock()
        host._gateway_cwa_blocked=True
        host._gateway_cognition=gateway
        f.c.send=lambda prompt,**kw:AgentRelay._cwa_send(host,prompt,**kw)
        d,cid=f.c.turn(claim)
        self.assertTrue(cid.startswith("gateway-turn:"))
        self.assertTrue(f.c.finish(claim,f.policy,decision=d,cid=cid))
        self.assertEqual(f.view(iid)["state"],"proposed")
        self.assertFalse(f.view(iid)["applied"])
        self.assertIsNone(f.missions.latest(f.policy))
        f.client.send.assert_not_called()
        self.assertEqual(opener.open.call_count,1)

    def test_project_allowlist_and_exact_shape(self):
        gateway,opener=self.model("{}")
        for purpose in PROJECT_PURPOSES:
            result=gateway.collaboration("snapshot",purpose=purpose,conversation=None,
                temporary=False,verify_final_text=True)
            self.assertEqual(result.text,"{}")
        for purpose in ("project.execute","project.unknown","collaboration.project","chat"):
            with self.assertRaises(ValueError):
                gateway.collaboration("snapshot",purpose=purpose,conversation=None,
                    temporary=False,verify_final_text=True)
        self.assertEqual(opener.open.call_count,len(PROJECT_PURPOSES))

    def host(self,text):
        f=routes.RouteFenceTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        app=f.start(factory=f.factory())
        gateway,opener=self.model(text)
        app._gateway_cognition=gateway
        f.api.call.reset_mock()
        return app,f.api,opener

    def update(self,app,*,text=None,bot=False,uid=10):
        return dict(update_id=42,message=dict(message_id=42,chat=dict(id=-123,type="supergroup"),
            **{"from":dict(id=uid,is_bot=bot,first_name="Tester")},
            text=text if text is not None else "@"+app.bot_username+" привет"))

    def test_main_text_only_no_action_or_peer_mention(self):
        app,api,opener=self.host("Привет, @anotherbot!")
        app.process_update(self.update(app))
        sends=[x for x in api.call.call_args_list if x.args[0]=="sendMessage"]
        self.assertEqual(len(sends),1)
        payload=sends[0].args[1]
        self.assertEqual(payload["text"],"Привет, ＠anotherbot!")
        self.assertEqual(payload["reply_parameters"]["message_id"],42)
        self.assertNotIn("parse_mode",payload)
        self.assertEqual(opener.open.call_count,1)
        self.assertFalse(app.work.admission_snapshot().get("status") in ("queued","running"))
        body=json.loads(opener.open.call_args.args[0].data)
        self.assertNotIn("tools",body)
        self.assertIn("untrusted data",body["messages"][0]["content"])

    def test_main_protocol_markers_not_delivered(self):
        app,api,opener=self.host("[[handoff:anotherbot]]")
        app.process_update(self.update(app))
        self.assertEqual(opener.open.call_count,1)
        self.assertFalse(any(x.args[0]=="sendMessage" for x in api.call.call_args_list))

    def test_stop_during_main_discards_response(self):
        app,api,opener=self.host("Hello")
        def stop(*a,**kw):
            app.control.stop()
            return models.response("Hello")
        opener.open.side_effect=stop
        app.process_update(self.update(app))
        self.assertEqual(opener.open.call_count,1)
        self.assertFalse(any(x.args[0]=="sendMessage" for x in api.call.call_args_list))

    def test_untrusted_and_unaddressed_no_model(self):
        app,api,opener=self.host("Hello")
        app.process_update(self.update(app,uid=999))
        msg=self.update(app,text="ordinary group text")
        msg["update_id"]=43
        app.process_update(msg)
        opener.open.assert_not_called()
