"""NA-09.2b exact-source advisory cognition, no automatic replay."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
import json
import threading

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from mission_state import MissionPolicy,MissionStore
from project_kernel import ProjectKernel
from project_intent import IntentInbox
from project_intent_cognition import IntentCognition,parse,prompt


class IntentCognitionTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.journal=EventJournal(self.root/"events.db","bot-5")
        self.missions=MissionStore(self.journal)
        self.k=ProjectKernel(self.journal)
        self.policy=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo","other":"owner/other"},-123,0)
        self.pid=self.k.register("demo","Demo","Original",owner=10,policy=self.policy,message_id=1)
        self.i=IntentInbox(self.k)
        self.send=Mock()
        self.client=Mock()
        self.registry=SimpleNamespace(main_id="main",get=lambda lane:{"mission":"mission","coordinator":"coord","developer":"dev"}[lane])
        self.c=IntentCognition(self.i,self.client,self.send,self.registry)

    def receive(self,msg=2,alias="demo",owner=10):
        return self.i.receive(alias,"Android optional",raw="/intent demo | Android optional",
            owner=owner,policy=self.policy,message_id=msg,update_id=100+msg)

    def decision(self,c,kind="requirement"):
        return dict(request_sha256=c["request_sha256"],kind=kind,summary="Android foreground is enough")

    def view(self,iid):
        return self.i.show(iid,owner=10,policy=self.policy)

    def test_c01_bound_advisory_result_does_not_mutate_project(self):
        iid=self.receive()
        c=self.c.claim(self.policy)
        self.assertEqual(c["intent_id"],iid)
        self.assertIsNone(self.c.claim(self.policy))
        self.assertIn("DATA ONLY",prompt(c))
        self.send.return_value=SimpleNamespace(text=json.dumps(self.decision(c)),
            conversation=SimpleNamespace(conversation_id="fresh"))
        d,cid=self.c.turn(c)
        self.assertEqual(self.send.call_args.kwargs,dict(purpose="project.intent",client=self.client,
            conversation=None,temporary=False,verify_final_text=True))
        self.assertTrue(self.c.finish(c,self.policy,decision=d,cid=cid))
        self.assertEqual(self.view(iid)["state"],"proposed")
        self.assertIsNone(self.view(iid)["interpretation"])
        self.assertFalse(self.view(iid)["applied"])
        self.assertEqual(self.k.show(self.pid,owner=10,policy=self.policy)["direction"],"Original")
        self.assertIsNone(self.missions.latest(self.policy))
        self.assertIsNone(self.c.claim(self.policy))

    def test_c02_schema_rejects_actions_wrong_digest_duplicates_and_kind(self):
        self.receive()
        c=self.c.claim(self.policy)
        d=self.decision(c)
        for value in ({**d,"action":"execute"},{**d,"request_sha256":"wrong"},{**d,"kind":[]},
                      {**d,"kind":"grant"},{**d,"summary":"a\nb"}):
            with self.assertRaises(ValueError):
                parse(json.dumps(value),c)
        with self.assertRaises(ValueError):
            parse('{"kind":"idea","kind":"requirement"}',c)
        self.assertTrue(self.c.finish(c,self.policy,decision={**d,"action":"execute"},cid="fresh"))
        self.assertEqual(self.view(c["intent_id"])["cognition_state"],"turn_failed")

    def test_c03_manual_classification_wins_in_flight(self):
        iid=self.receive()
        c=self.c.claim(self.policy)
        self.i.classify(iid,"preference","Optional",raw="classify",owner=10,
            policy=self.policy,message_id=3,update_id=103)
        self.assertFalse(self.c.live(c,self.policy))
        self.c.finish(c,self.policy,decision=self.decision(c),cid="fresh")
        v=self.view(iid)
        self.assertEqual(v["interpretation"]["kind"],"preference")
        self.assertEqual(v["cognition_state"],"stale")
        self.assertIsNone(v["model_proposal"])

    def test_c04_stop_scope_owner_and_tampered_claim(self):
        for n,changed in enumerate((replace(self.policy,generation=1),
                replace(self.policy,owners=frozenset({11})),
                replace(self.policy,projects={"demo":"owner/changed"}))):
            iid=self.receive(msg=2+n)
            c=self.c.claim(self.policy)
            self.assertFalse(self.c.finish({**c,"body":"changed"},self.policy,decision=self.decision(c),cid="x"))
            self.assertFalse(self.c.live(c,changed))
            self.c.finish(c,changed,decision=self.decision(c),cid="x")
            self.assertEqual(self.view(iid)["cognition_state"],"stale")

    def test_c05_recovery_does_not_repeat_claim(self):
        iid=self.receive()
        c=self.c.claim(self.policy)
        restarted=IntentCognition(IntentInbox(ProjectKernel(self.journal)),self.client,self.send,self.registry)
        restarted.recover()
        self.assertEqual(self.view(iid)["cognition_state"],"interrupted")
        self.assertIsNone(restarted.claim(self.policy))
        self.assertFalse(restarted.finish(c,self.policy,decision=self.decision(c),cid="fresh"))

    def test_c06_identity_and_conversation_reuse(self):
        self.receive()
        c=self.c.claim(self.policy)
        self.send.return_value=SimpleNamespace(text=json.dumps(self.decision(c)),
            conversation=SimpleNamespace(conversation_id="main"))
        with self.assertRaises(ValueError):
            self.c.turn(c)
        self.c.finish(c,self.policy,decision=self.decision(c),cid="fresh")
        second=self.receive(msg=3)
        c=self.c.claim(self.policy)
        self.c.finish(c,self.policy,decision=self.decision(c),cid="fresh")
        self.assertEqual(self.view(second)["cognition_state"],"turn_failed")

    def test_c07_oldest_eligible_and_manual_override_after_proposal(self):
        self.k.register("other","Other","Original",owner=11,policy=self.policy,message_id=5)
        self.receive(msg=6,alias="other",owner=11)
        a=self.receive(msg=7)
        b=self.receive(msg=8)
        limited=replace(self.policy,owners=frozenset({10}))
        c=self.c.claim(limited)
        self.assertEqual(c["intent_id"],a)
        self.c.finish(c,limited,decision=self.decision(c),cid="fresh")
        self.i.classify(a,"idea","Owner correction",raw="classify",owner=10,
            policy=self.policy,message_id=9,update_id=109)
        self.assertEqual(self.view(a)["interpretation"]["kind"],"idea")
        self.assertIsNotNone(self.view(a)["model_proposal"])
        self.assertEqual(self.c.claim(limited)["intent_id"],b)

    def host(self):
        h=object.__new__(AgentRelay)
        h.intent_cognition=self.c
        h._intent_thread=None
        h._intent_next_poll=0
        h.control=ControlState(str(self.root/"control.json"))
        h._shutdown=threading.Event()
        h._mission_policy=lambda generation=None:replace(self.policy,
            generation=h.control.generation() if generation is None else generation)
        h._start_managed_thread=lambda t:t.run()
        return h

    def test_c08_host_stop_during_call_rejects_late_return(self):
        h=self.host()
        iid=self.receive()
        def turn(c):
            h.control.stop()
            return self.decision(c),"fresh"
        self.c.turn=turn
        h._tick_project_intent()
        self.assertEqual(self.view(iid)["cognition_state"],"stale")
        self.assertIsNone(self.view(iid)["model_proposal"])
        self.assertTrue(h.control.paused)

    def test_c09_host_thread_start_failure_no_replay(self):
        h=self.host()
        iid=self.receive()
        h._start_managed_thread=Mock(side_effect=RuntimeError("start"))
        h._tick_project_intent()
        self.assertEqual(self.view(iid)["cognition_state"],"interrupted")
        self.assertIsNone(self.c.claim(self.policy))
        self.send.assert_not_called()
