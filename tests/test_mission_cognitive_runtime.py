"""Native initial and review receipts, with real mission store and chat registry."""
import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from agent_control import ControlState
from cognitive_response_contract import bind_intent, bind_dispatch, Observation, capture_receipt, encode_receipt, restore_receipt
from github_work import ChatRegistry
from mission_cognition import MissionCognition, CognitionFailure
from mission_state import MissionStore, parse_request
from mission_cognitive_runtime import turn, claim_or_pending, route_allowed, transaction
from project_cognitive_runtime import install
import test_mission_cognition as initial_fixture
import test_mission_review as review_fixture


class MissionCognitiveRuntimeTests(TestCase):
    def fixture(self, review=False):
        f = review_fixture.ReviewTests() if review else initial_fixture.CognitionTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        if review:
            m=f.store.create(parse_request("demo 60 10 3 12 | CLI | tests pass"),
                owner_user_id=10,message_id=1,policy=f.policy,arm_cognition=True,
                admission_preview=True,execution_grant=True,arm_review=True)
            f.mid=m["mission_id"]
        else:
            f.create()
        m=f.store.claim_cognition(f.policy)
        registry=ChatRegistry(str(f.root/"mission-chats.json"),main_id="main")
        cognition=MissionCognition(Mock(),registry,Mock(),agent_name="Fixture")
        host=SimpleNamespace(config=SimpleNamespace(cwa_mission_cognition_mode="durable-high"),
            control=ControlState(str(f.root/"control.json")),missions=f.store,
            mission_cognition=cognition,_shutdown=Event())
        host._mission_policy=lambda generation:replace(f.policy,generation=generation)
        with transaction(f.store,write=True) as db:
            install(db)
        return f,host,m

    def transport(self, f, host, decision, *, cid="mission-chat", parent="root",
                  uid="user1", aid="assistant1", bound=None, fail=False, before=None, recovered=False):
        calls=[]
        def send(prompt,**params):
            self.assertEqual(params["conversation"],bound)
            self.assertIs(params["verify_final_text"],True)
            self.assertIs(params["temporary"],False)
            self.assertEqual(params.get("reconcile_stalled_stream",False),bound is not None)
            if before:
                before()
            params["on_dispatch_identity"](dict(conversation_id=bound,parent_message_id=parent,
                                               user_message_id=uid,temporary=False))
            with transaction(f.store) as db:
                row=db.execute("""SELECT ack,receipt FROM project_cognitive_responses
                    WHERE purpose=? AND receipt IS NULL""",(params["purpose"],)).fetchone()
                self.assertIsInstance(row[0],bytes)
                self.assertIsNone(row[1])
            calls.append(prompt)
            if fail:
                raise OSError("fixture lost response")
            return SimpleNamespace(text=json.dumps(decision),submitted_user_message_id=uid,
                conversation=SimpleNamespace(conversation_id=cid,message_id=aid,finish_reason="stop"),
                request=SimpleNamespace(requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                    sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    conversation_id=cid,parent_message_id=parent,temporary=False,
                    is_continuation=bound is not None,has_media=False,
                    handoff_recovery_mode="stalled_stream_canonical" if recovered else None))
        host._cwa_send=send
        return calls

    def restart(self,f,host):
        f.store=MissionStore(f.journal,clock=lambda:f.now)
        host.missions=f.store
        old=host.mission_cognition
        host.mission_cognition=MissionCognition(old.client,
            ChatRegistry(str(f.root/"mission-chats.json"),main_id="main"),Mock(),agent_name="Fixture")
        f.store.recover_cognition(enabled=True,durable=True)
        f.store.recover_reviews(enabled=True,durable=True)

    def test_initial_and_review_recover_on_same_chat_without_second_debit(self):
        f,host,m=self.fixture(review=True)
        calls=self.transport(f,host,f.first)
        self.assertEqual(turn(host,m,0,"mission.observe"),f.first)
        self.assertEqual(host.mission_cognition.registry.get("mission"),"mission-chat")
        self.restart(f,host)
        pending=claim_or_pending(host,f.policy,"mission.observe")
        self.assertEqual(pending["used_decisions"],1)
        self.assertEqual(turn(host,pending,0,"mission.observe"),f.first)
        self.assertEqual(len(calls),1)
        self.assertTrue(f.store.finish_cognition(f.mid,f.policy,decision=f.first))
        d=f.store.reserve_dispatch(f.policy,f.facts)["dispatch"]
        f.wid=f.work.start("demo",repository="owner/repo",branch=d["branch"],mission_id=f.mid)
        f.store.bind_dispatch(f.mid,d["branch"],f.wid)
        f.branch=d["branch"]
        f.complete()
        m=f.store.claim_review(f.policy)
        calls2=self.transport(f,host,f.last,bound="mission-chat",parent="assistant1",
                              uid="user2",aid="assistant2",recovered=True)
        self.assertEqual(turn(host,m,0,"mission.review"),f.last)
        self.restart(f,host)
        pending=claim_or_pending(host,f.policy,"mission.review")
        self.assertEqual(pending["used_decisions"],2)
        self.assertEqual(turn(host,pending,0,"mission.review"),f.last)
        self.assertEqual((len(calls),len(calls2)),(1,1))
        self.assertTrue(f.store.finish_review(f.mid,pending["review"]["event_id"],f.policy,decision=f.last))
        after=f.store.latest(f.policy)
        self.assertEqual(after["status"],"active")
        self.assertEqual(after["used_decisions"],2)
        self.assertEqual(after["used_tasks"],1)
        self.assertEqual(after["review"]["decision"],f.last)
        self.assertIsNone(claim_or_pending(host,f.policy,"mission.review"))

    def test_lost_response_never_replays(self):
        f,host,m=self.fixture()
        calls=self.transport(f,host,f.decision,fail=True)
        for _ in range(2):
            with self.assertRaises(CognitionFailure):
                turn(host,m,0,"mission.observe")
        self.restart(f,host)
        self.assertEqual(f.store.latest(f.policy)["cognition"]["state"],"interrupted")
        self.assertIsNone(claim_or_pending(host,f.policy,"mission.observe"))
        self.assertEqual(len(calls),1)

    def test_first_receipt_survives_registry_write_failure(self):
        f,host,m=self.fixture()
        calls=self.transport(f,host,f.decision)
        host.mission_cognition.registry.remember=Mock(side_effect=OSError("fixture registry write"))
        with self.assertRaises(OSError):
            turn(host,m,0,"mission.observe")
        self.restart(f,host)
        pending=claim_or_pending(host,f.policy,"mission.observe")
        self.assertIsNone(host.mission_cognition.registry.get("mission"))
        self.assertEqual(turn(host,pending,0,"mission.observe"),f.decision)
        self.assertEqual(host.mission_cognition.registry.get("mission"),"mission-chat")
        self.assertEqual(len(calls),1)

    def test_existing_legacy_mission_chat_continues(self):
        f,host,m=self.fixture()
        host.mission_cognition.registry.remember("mission","mission-chat")
        calls=self.transport(f,host,f.decision,bound="mission-chat",parent="legacy-assistant")
        self.assertEqual(turn(host,m,0,"mission.observe"),f.decision)
        self.restart(f,host)
        self.assertEqual(turn(host,claim_or_pending(host,f.policy,"mission.observe"),0,"mission.observe"),f.decision)
        self.assertEqual(len(calls),1)

    def test_wrong_continuation_chat_denied_at_dispatch(self):
        f,host,m=self.fixture()
        host.mission_cognition.registry.remember("mission","mission-chat")
        calls=[]
        def wrong(prompt,**params):
            params["on_dispatch_identity"](dict(conversation_id="wrong",parent_message_id="root",
                                               user_message_id="user",temporary=False))
            calls.append(prompt)
        host._cwa_send=wrong
        with self.assertRaises(CognitionFailure):
            turn(host,m,0,"mission.observe")
        self.assertEqual(calls,[])

    def test_stop_before_ack_blocks_send(self):
        f,host,m=self.fixture()
        calls=self.transport(f,host,f.decision,before=host.control.stop)
        with self.assertRaises(CognitionFailure):
            turn(host,m,0,"mission.observe")
        self.assertEqual(calls,[])

    def test_route_exact_client_registered_chat_and_gateway(self):
        from chatgpt_web_adapter import BrowserlessHTTPClient
        f,host,m=self.fixture()
        client=object.__new__(BrowserlessHTTPClient)
        host.mission_cognition.client=client
        host.client=Mock()
        host.config.model="gpt-6-2-thinking"
        host.config.effort="high"
        params=dict(conversation=None,temporary=False,verify_final_text=True,on_dispatch_identity=lambda _:None)
        self.assertTrue(route_allowed(host,"mission.observe",client,params))
        host.mission_cognition.registry.remember("mission","mission-chat")
        self.assertFalse(route_allowed(host,"mission.observe",client,params))
        params.update(conversation="mission-chat",reconcile_stalled_stream=True)
        self.assertTrue(route_allowed(host,"mission.review",client,params))
        self.assertFalse(route_allowed(host,"mission.review",client,{**params,"conversation":"wrong"}))
        host._gateway_cwa_blocked=True
        self.assertFalse(route_allowed(host,"mission.review",client,params))

    def test_pure_continuation_binding_and_fresh_shape(self):
        i=bind_intent(attempt_id="a",purpose="mission.review",generation=0,
            snapshot_bytes=b"{}",wire_prompt="prompt",mode="continuing-persistent-high",
            max_chars=100,max_bytes=400,bound_conversation_id="chat")
        a=bind_dispatch(i,dict(conversation_id="chat",parent_message_id="p",user_message_id="u",temporary=False))
        o=Observation("chat","u","assistant","{}","gpt-6-2-thinking","gpt-6-2-thinking",
            "gpt-6-2-thinking","extended","extended",False,True,"stop","canonical-final")
        r=capture_receipt(i,a,o)
        self.assertEqual(restore_receipt(i,a,encode_receipt(i,a,r)),r)
        with self.assertRaises(ValueError):
            capture_receipt(i,a,replace(o,conversation_id="foreign"))
        with self.assertRaises(ValueError):
            capture_receipt(i,a,replace(o,continuation=False))
        with self.assertRaises(ValueError):
            bind_dispatch(i,dict(conversation_id=None,parent_message_id="p",user_message_id="u",temporary=False))
        fresh=bind_intent(attempt_id="b",purpose="mission.observe",generation=0,
            snapshot_bytes=b"{}",wire_prompt="prompt",mode="fresh-persistent-high",max_chars=100,max_bytes=400)
        self.assertNotIn("bound_conversation_id",fresh.payload())
