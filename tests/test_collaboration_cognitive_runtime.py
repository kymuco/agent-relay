"""Durable native discussion and project initiative; synthetic transport."""
from types import SimpleNamespace
from threading import Event
from unittest import TestCase
import json

from collaboration_cognitive_runtime import exchange, pending, transaction, route_allowed
from collaboration_natural_dialogue import NaturalDialogue, prompt, run_turn, stamp
from collaboration_project import ProjectContext, run_once
import test_collaboration_natural_dialogue as natural_fixture
import test_collaboration_project as project_fixture


class CollaborationCognitiveRuntimeTests(TestCase):
    def fixture(self,project=False):
        f=project_fixture.ProjectTests() if project else natural_fixture.NaturalDialogueTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        if project:
            f.setup_project()
            f.p=ProjectContext(f.store,clock=lambda:f.git.now,durable=True)
            f.start_project()
            f.scan()
            lane=f.p
        else:
            f.d=NaturalDialogue(f.store,clock=lambda:f.git.now,durable=True)
            f.start()
            f.new()
            lane=f.d
        client=object()
        host=SimpleNamespace(config=SimpleNamespace(cwa_collaboration_cognition_mode="durable-high"),
            control=f.control,_shutdown=Event(),_mission_policy=lambda generation:None,
            _collaboration_cwa_client=client)
        return f,host,lane,client

    def transport(self,f,host,decision,*,lose=False,before=None):
        calls=[]
        def send(text,**params):
            if before:
                before()
            params["on_dispatch_identity"](dict(conversation_id=None,parent_message_id="root",
                                                user_message_id="user",temporary=False))
            with transaction(SimpleNamespace(store=f.store)) as db:
                row=db.execute("SELECT ack,receipt FROM project_cognitive_responses").fetchone()
                self.assertIsInstance(row[0],bytes)
                self.assertIsNone(row[1])
            calls.append(text)
            if lose:
                raise OSError("fixture lost response")
            return SimpleNamespace(text=json.dumps(decision),submitted_user_message_id="user",
                conversation=SimpleNamespace(conversation_id="fresh",message_id="assistant",finish_reason="stop"),
                request=SimpleNamespace(requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                    sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    conversation_id="fresh",parent_message_id="root",temporary=False,
                    is_continuation=False,has_media=False,handoff_recovery_mode=None))
        host._cwa_send=send
        return calls

    def natural_receipt(self,f,host,lane,client):
        claim=lane.claim(f.generation,f.owners)
        self.assertIsNotNone(claim)
        exchange(host,lane,"collaboration.natural",claim,prompt(claim,f.store.agent),client,
            generation=f.generation,owners=f.owners,forbidden_ids=())
        return claim

    def test_natural_receipt_recovers_without_new_generation_or_debit(self):
        f,host,lane,client=self.fixture()
        calls=self.transport(f,host,dict(action="reply",text="Check exact evidence"))
        claim=self.natural_receipt(f,host,lane,client)
        lane=NaturalDialogue(f.store,clock=lambda:f.git.now,durable=True)
        self.assertEqual(pending(lane,"collaboration.natural"),claim)
        self.assertTrue(run_turn(lane,f.control,client,host._cwa_send,host=host,
            generation=f.generation,owners=f.owners,permitted=f.permitted))
        self.assertEqual(len(calls),1)
        self.assertEqual(f.counts(),(1,1))
        self.assertEqual(f.git.posts,[])
        self.assertIsNone(pending(lane,"collaboration.natural"))
        f.d=lane
        self.assertTrue(f.publish())
        self.assertFalse(f.publish())
        self.assertEqual(len(f.git.posts),1)

    def test_edited_source_cannot_settle_saved_reply(self):
        f,host,lane,client=self.fixture()
        calls=self.transport(f,host,dict(action="reply",text="Old evidence"))
        self.natural_receipt(f,host,lane,client)
        f.advance()
        f.git.comments[-1].update(body="Changed",updated_at=stamp(f.git.now))
        f.scan()
        lane=NaturalDialogue(f.store,clock=lambda:f.git.now,durable=True)
        self.assertTrue(run_turn(lane,f.control,client,host._cwa_send,host=host,
            generation=f.generation,owners=f.owners,permitted=f.permitted))
        self.assertEqual(len(calls),1)
        self.assertEqual(f.counts(),(1,0))
        self.assertEqual(f.git.posts,[])

    def test_ack_only_interrupted_and_no_replay(self):
        f,host,lane,client=self.fixture()
        calls=self.transport(f,host,dict(action="wait",text=""),lose=True)
        with self.assertRaises(OSError):
            self.natural_receipt(f,host,lane,client)
        lane=NaturalDialogue(f.store,clock=lambda:f.git.now,durable=True)
        self.assertFalse(run_turn(lane,f.control,client,host._cwa_send,host=host,
            generation=f.generation,owners=f.owners,permitted=f.permitted))
        self.assertEqual(len(calls),1)
        self.assertEqual(f.counts(),(1,0))

    def test_project_receipt_survives_interrupted_settlement(self):
        f,host,lane,client=self.fixture(project=True)
        calls=self.transport(f,host,dict(action="comment",number=2,text="Check implementation"))
        # Simulate process loss immediately before ordinary finish.
        def interrupt(*args,**kw):
            raise KeyboardInterrupt()
        lane.finish=interrupt
        with self.assertRaises(KeyboardInterrupt):
            run_once(lane,f.control,client,host._cwa_send,host=host,
                generation=f.generation,owners=f.owners,permitted=f.permitted)
        lane=ProjectContext(f.store,clock=lambda:f.git.now,durable=True)
        self.assertIsNotNone(pending(lane,"collaboration.project"))
        self.assertTrue(run_once(lane,f.control,client,host._cwa_send,host=host,
            generation=f.generation,owners=f.owners,permitted=f.permitted))
        self.assertEqual(len(calls),1)
        self.assertEqual(f.git.posts,[])
        f.p=lane
        self.assertTrue(f.publish())
        self.assertFalse(f.publish())
        self.assertEqual(f.binding(),(2,"pr"))
        self.assertEqual(len(f.git.posts),1)

    def test_stop_before_ack_blocks_send(self):
        f,host,lane,client=self.fixture()
        calls=self.transport(f,host,dict(action="wait",text=""),before=f.control.stop)
        with self.assertRaises(ValueError):
            self.natural_receipt(f,host,lane,client)
        self.assertEqual(calls,[])

    def test_native_route_is_exact_and_gateway_denied(self):
        from chatgpt_web_adapter import BrowserlessHTTPClient
        _,host,_,_=self.fixture()
        client=object.__new__(BrowserlessHTTPClient)
        host._collaboration_cwa_client=client
        host.config.model="gpt-6-2-thinking"
        host.config.effort="high"
        params=dict(conversation=None,temporary=False,verify_final_text=True,
                    on_dispatch_identity=lambda _:None)
        self.assertTrue(route_allowed(host,"collaboration.natural",client,params))
        self.assertFalse(route_allowed(host,"collaboration.peer_review",client,params))
        self.assertFalse(route_allowed(host,"collaboration.natural",object(),params))
        host._gateway_cwa_blocked=True
        self.assertFalse(route_allowed(host,"collaboration.natural",client,params))
