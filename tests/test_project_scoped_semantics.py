"""AR2b: exercise real Host project lanes with a controlled Gateway boundary."""
from types import SimpleNamespace
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import json

from agent_relay import AgentRelay
from gateway_cwa import GatewayCwaTransport
from gateway_cognition import GatewayCognition
from gateway_runtime import GatewayRuntime
from test_gateway_cwa import ProtectedCwaTests
import test_project_intent_cognition as intent
import test_project_consolidation as knowledge
import test_project_direction_cognition as direction


class ScopedProjectSemanticsTests(TestCase):
    def fixture(self,kind):
        f={"intent":intent.IntentCognitionTests,"knowledge":knowledge.ConsolidationTests,
           "direction":direction.NegotiationCognitionTests}[kind]()
        self.addCleanup(f.doCleanups)
        f.setUp()
        if kind=="intent":
            f.receive()
            lane,policy=f.c,f.policy
            response=dict(kind="idea",summary="Consider Android")
            status=lambda:f.view(claim["intent_id"])["cognition_state"]
            revoke=lambda:f.i.classify(claim["intent_id"],"preference","Optional",
                raw="classify",owner=10,policy=policy,message_id=3,update_id=103)
        elif kind=="knowledge":
            f.result()
            f.grant()
            lane,policy=f.c,f.p
            response=dict(notes=[dict(kind="hypothesis",title="Check claim",body="Not verified")])
            status=lambda:f.status()["attempts"][0]["state"]
            revoke=lambda:f.c.stop(f.pid,owner=10,policy=policy,message_id=4)
        else:
            gid=f.grant()
            lane,policy=f.l,f.p
            response=dict(action="accept",reason="Within owner boundaries")
            status=lambda:f.status()["attempts"][0]["state"]
            revoke=lambda:f.l.revoke(gid,owner=11,policy=policy,message_id=11)
        lane.scoped_exchange=True
        claim=lane.claim(policy)
        self.assertIsNotNone(claim)
        p=ProtectedCwaTests()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.journal=lane.kernel.journal
        p.transport=GatewayCwaTransport(p.client,p.journal,p.control)
        route=object.__new__(GatewayRuntime)
        route.propose=p.transport
        c=GatewayCognition(p.transport)
        host=SimpleNamespace(config=SimpleNamespace(cwa_project_cognition_mode="legacy"),
            _gateway_cwa_blocked=True,_gateway_runtime=route,_gateway_cognition=c,
            _shutdown=Event(),control=p.control,
            _run_permitted=lambda gen:p.control.permits(gen),_mission_policy=lambda gen=None:policy)
        name={"intent":"intent_cognition","knowledge":"project_consolidation",
              "direction":"project_direction_cognition"}[kind]
        setattr(host,name,lane)
        lane.send=lambda prompt,*,purpose,client,**kw:c.collaboration(prompt,purpose=purpose,**kw)
        run={"intent":AgentRelay._run_project_intent,"knowledge":AgentRelay._run_project_consolidation,
             "direction":AgentRelay._run_direction_cognition}[kind]
        def execute(data,**kw):
            with p.send(json.dumps(data),**kw):
                run(host,claim,policy.generation)
        return SimpleNamespace(f=f,lane=lane,policy=policy,claim=claim,p=p,status=status,
                               revoke=revoke,response=response,execute=execute,host=host)

    def test_semantic_only_host_returns_preserve_existing_effects(self):
        for kind in ("intent","knowledge","direction"):
            with self.subTest(kind=kind):
                x=self.fixture(kind)
                x.execute(x.response)
                self.assertEqual(x.status(),"adopted" if kind=="direction" else "observed")
                self.assertEqual(x.claim.get("cognition_protocol"),"gateway.scoped.v1")
                self.assertEqual(len(x.p.calls),1)
                self.assertEqual(json.loads(x.p.rows()[0][0])["purpose"],"gateway.project_"+kind)
                if kind=="intent":
                    self.assertFalse(x.f.view(x.claim["intent_id"])["applied"])
                elif kind=="knowledge":
                    self.assertEqual(x.f.context()["active_notes"],[])
                else:
                    self.assertEqual(x.f.f.peer()["publication"]["state"],"queued")
                    self.assertEqual(x.f.f.peer()["active_manifest"],x.f.f.f.m)

    def test_unbound_legacy_decision_cannot_apply(self):
        for kind in ("intent","knowledge","direction"):
            with self.subTest(kind=kind):
                x=self.fixture(kind)
                x.lane.finish(x.claim,x.policy,
                    decision=dict(x.response,request_sha256=x.claim["request_sha256"]),cid="fabricated")
                self.assertEqual(x.status(),"turn_failed" if kind=="intent" else "failed")
                if kind=="direction":
                    self.assertIsNone(x.f.f.peer()["publication"])

    def test_owner_change_before_ack_denies_generation(self):
        for kind in ("intent","knowledge","direction"):
            with self.subTest(kind=kind):
                x=self.fixture(kind)
                x.execute(x.response,before_ack=x.revoke)
                self.assertEqual(x.p.rows()[0][1:],(None,None))
                self.assertEqual(x.status(),"stale")

    def test_late_change_retains_receipt_without_applying(self):
        for kind in ("intent","knowledge","direction"):
            with self.subTest(kind=kind):
                x=self.fixture(kind)
                x.execute(x.response,after_ack=x.revoke)
                self.assertIsNotNone(x.p.rows()[0][2])
                self.assertEqual(x.status(),"stale")
                if kind=="direction":
                    self.assertIsNone(x.f.f.peer()["publication"])

    def test_model_cannot_return_technical_digest_or_extra_action(self):
        for kind in ("intent","knowledge","direction"):
            with self.subTest(kind=kind):
                x=self.fixture(kind)
                x.execute(dict(x.response,request_sha256=x.claim["request_sha256"]))
                self.assertEqual(x.status(),"turn_failed" if kind=="intent" else "failed")

    def test_foreign_attempt_and_changed_decision_rejected(self):
        from project_scoped_cognition import snapshot,wire_purpose,attempt_id
        from importlib import import_module
        modules={"intent":"project_intent_cognition","knowledge":"project_consolidation",
                 "direction":"project_direction_cognition"}
        for kind in modules:
            for foreign in (True,False):
                with self.subTest(kind=kind,foreign=foreign):
                    x=self.fixture(kind)
                    mod=import_module(modules[kind])
                    purpose="project."+kind
                    original=mod.prompt(x.claim,semantic=True)
                    with x.p.send(json.dumps(x.response)):
                        reply=x.p.transport.scoped_turn(original,purpose=wire_purpose(purpose),
                            attempt_id="foreign-attempt" if foreign else attempt_id(x.claim,purpose),
                            snapshot=snapshot(x.claim),generation=x.policy.generation,
                            live=lambda db:True)
                    decision=dict(x.response,request_sha256=x.claim["request_sha256"])
                    if not foreign:
                        if kind=="intent":
                            decision["summary"]="Different claim"
                        elif kind=="knowledge":
                            decision["notes"]=[]
                        else:
                            decision["action"]="defer"
                    x.lane.finish(x.claim,x.policy,decision=decision,cid=reply.conversation_id)
                    self.assertEqual(x.status(),"turn_failed" if kind=="intent" else "failed")
                    if kind=="direction":
                        self.assertIsNone(x.f.f.peer()["publication"])

    def test_legacy_turn_and_restart_cannot_replay(self):
        for kind in ("intent","knowledge","direction"):
            with self.subTest(kind=kind):
                x=self.fixture(kind)
                with self.assertRaises(ValueError):
                    x.lane.turn(x.claim)
                x.lane.recover()
                self.assertEqual(x.status(),"interrupted")
                self.assertIsNone(x.lane.claim(x.policy))
                self.assertFalse(x.lane.finish(x.claim,x.policy,
                    decision=dict(x.response,request_sha256=x.claim["request_sha256"]),cid="fake"))
                self.assertEqual(x.p.rows(),[])

    def test_advisory_no_change_and_direction_defer(self):
        x=self.fixture("knowledge")
        x.execute(dict(notes=[]))
        self.assertEqual(x.status(),"no_change")
        self.assertEqual(x.f.context()["active_notes"],[])
        x=self.fixture("direction")
        x.execute(dict(action="defer",reason="Not enough evidence"))
        self.assertEqual(x.status(),"defer")
        self.assertIsNone(x.f.f.peer()["publication"])
