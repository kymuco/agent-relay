"""Formal dialogue receipts and plan-authority fences, no network."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from contextlib import closing
import json

from agent_control import ControlState
from collaboration_cognition import DialogueStore,prompt_for
from collaboration_dialogue_runtime import run_dialogue_once
from formal_dialogue_cognitive_runtime import exchange,pending
from collaboration_tasks import claim_launch,admit
from collaboration_cognitive_runtime import route_allowed
import test_collaboration_dialogue as dialogue_fixture
import test_collaboration_tasks as task_fixture


class FormalDialogueCognitionTests(TestCase):
    def host(self,f,store):
        control=ControlState(Path(f.tmp.name)/"durable-control.json")
        client=object()
        host=SimpleNamespace(config=SimpleNamespace(cwa_collaboration_cognition_mode="durable-high"),
            control=control,_shutdown=Event(),_mission_policy=lambda generation:None,
            _collaboration_cwa_client=client)
        lane=DialogueStore(store,clock=lambda:f.now,durable=True)
        return host,lane,client

    def transport(self,host,decision,*,lose=False,before=None):
        calls=[]
        def send(prompt,**params):
            if before:
                before()
            params["on_dispatch_identity"](dict(conversation_id=None,parent_message_id="root",
                                                user_message_id="user",temporary=False))
            calls.append(prompt)
            if lose:
                raise OSError("synthetic lost response")
            return SimpleNamespace(text=json.dumps(decision),submitted_user_message_id="user",
                conversation=SimpleNamespace(conversation_id="fresh",message_id="assistant",finish_reason="stop"),
                request=SimpleNamespace(requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                    sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    conversation_id="fresh",parent_message_id="root",temporary=False,
                    is_continuation=False,has_media=False,handoff_recovery_mode=None))
        host._cwa_send=send
        return calls

    def ordinary(self):
        f=dialogue_fixture.DialogueTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        host,lane,client=self.host(f,f.store)
        f.d=lane
        f.start(turns=1)
        f.receive()
        return f,host,lane,client

    def receipt(self,host,lane,client,**policy):
        claim=lane.claim(0,**policy)
        self.assertIsNotNone(claim)
        exchange(host,lane,claim,prompt_for(claim,lane.store.agent),client,generation=0,
                 forbidden_ids=(),policy=policy)
        return claim

    def run_once(self,host,lane,client,**policy):
        return run_dialogue_once(lane,host.control,client,host._cwa_send,host=host,
            generation=0,permitted=lambda:host.control.permits(0),**policy)

    def test_reply_recovers_with_last_turn_budget_and_one_outbox_event(self):
        f,host,lane,client=self.ordinary()
        calls=self.transport(host,dict(action="reply",text="Verified fixture"))
        claim=self.receipt(host,lane,client,owners={1})
        lane=DialogueStore(f.store,clock=lambda:f.now,durable=True)
        self.assertEqual(pending(lane),claim)
        self.assertTrue(self.run_once(host,lane,client,owners={1}))
        self.assertFalse(self.run_once(host,lane,client,owners={1}))
        self.assertEqual(len(calls),1)
        self.assertEqual(len(f.store.pending()),1)
        self.assertEqual(lane.status(0)[0]["used"],1)
        self.assertEqual(lane.status(0)[0]["state"],"exhausted")

    def test_removed_owner_denies_saved_response(self):
        f,host,lane,client=self.ordinary()
        calls=self.transport(host,dict(action="reply",text="No longer authorized"))
        self.receipt(host,lane,client,owners={1})
        lane=DialogueStore(f.store,clock=lambda:f.now,durable=True)
        self.assertTrue(self.run_once(host,lane,client,owners={2}))
        self.assertFalse(self.run_once(host,lane,client,owners={2}))
        self.assertEqual(f.store.pending(),[])
        self.assertEqual(len(calls),1)

    def test_lost_response_interrupts_no_replay(self):
        f,host,lane,client=self.ordinary()
        calls=self.transport(host,dict(action="ignore",text=""),lose=True)
        with self.assertRaises(OSError):
            self.receipt(host,lane,client,owners={1})
        lane=DialogueStore(f.store,clock=lambda:f.now,durable=True)
        self.assertIsNone(pending(lane))
        self.assertFalse(self.run_once(host,lane,client,owners={1}))
        self.assertEqual(len(calls),1)

    def test_shared_plan_proposal_recovers_then_host_admits_exact_acceptance(self):
        f=task_fixture.SharedWorkTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        host,lane,client=self.host(f,f.a)
        calls=self.transport(host,dict(action="propose_task",tasks=f.tasks))
        self.receipt(host,lane,client,owners={1},shared_work_enabled=True)
        lane=DialogueStore(f.a,clock=lambda:f.now,durable=True)
        self.assertTrue(self.run_once(host,lane,client,owners={1},shared_work_enabled=True))
        self.assertEqual(len(calls),1)
        self.assertIsNone(claim_launch(lane,0,{1}))
        p=f.move(f.a,f.b)["payload"]
        admit(f.db,0,{2})
        claim=f.db.claim(0,shared_work_enabled=True)
        self.assertTrue(f.db.finish(claim,dict(action="accept_task",plan_id=p["plan_id"],
            plan_sha256=p["plan_sha256"]),conversation_id="peer-fixture"))
        self.assertIsNone(claim_launch(lane,0,{1}))
        f.move(f.b,f.a)
        admit(lane,0,{1})
        self.assertIsNotNone(claim_launch(lane,0,{1}))
        self.assertIsNone(claim_launch(lane,0,{1}))

    def test_revoked_shared_work_capability_discards_saved_proposal(self):
        f=task_fixture.SharedWorkTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        host,lane,client=self.host(f,f.a)
        calls=self.transport(host,dict(action="propose_task",tasks=f.tasks))
        self.receipt(host,lane,client,owners={1},shared_work_enabled=True)
        lane=DialogueStore(f.a,clock=lambda:f.now,durable=True)
        self.assertTrue(self.run_once(host,lane,client,owners={1},shared_work_enabled=False))
        self.assertEqual(f.a.pending(),[])
        self.assertIsNone(claim_launch(lane,0,{1}))
        self.assertEqual(len(calls),1)

    def test_policy_changed_during_generation_is_rechecked_in_finish(self):
        f,host,lane,client=self.ordinary()
        owners={1}
        calls=self.transport(host,dict(action="reply",text="Stale"),before=None)
        original=host._cwa_send
        def send(*args,**kwargs):
            response=original(*args,**kwargs)
            owners.clear()
            return response
        host._cwa_send=send
        self.assertTrue(self.run_once(host,lane,client,owners=owners))
        self.assertEqual(f.store.pending(),[])
        self.assertEqual(len(calls),1)

    def test_exact_formal_route_only_native_client(self):
        from chatgpt_web_adapter import BrowserlessHTTPClient
        f,host,lane,_=self.ordinary()
        client=object.__new__(BrowserlessHTTPClient)
        host._collaboration_cwa_client=client
        host.config.model="gpt-6-2-thinking"
        host.config.effort="high"
        params=dict(conversation=None,temporary=False,verify_final_text=True,
                    on_dispatch_identity=lambda _:None)
        self.assertTrue(route_allowed(host,"collaboration.dialogue",client,params))
        self.assertFalse(route_allowed(host,"collaboration.dialogue",Mock(),params))
        host._gateway_cwa_blocked=True
        self.assertFalse(route_allowed(host,"collaboration.dialogue",client,params))
