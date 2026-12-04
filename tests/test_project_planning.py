"""NA-09.3b exact context, bounded model metadata and atomicity."""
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
from project_task_graph import TaskGraph
from project_planning import PlanningLane,parse


def task(k,deps=(),op="add"):
    return dict(op=op,key=k,title=k,description="Work "+k,criteria=["Check"],
        priority=70,depends_on=list(deps))


class PlanningTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.j=EventJournal(self.root/"events.db","bot-5")
        self.m=MissionStore(self.j)
        self.k=ProjectKernel(self.j)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.i=IntentInbox(self.k)
        self.g=TaskGraph(self.k)
        self.send=Mock()
        self.client=Mock()
        self.registry=SimpleNamespace(main_id="main",get=lambda lane:lane)
        self.l=PlanningLane(self.g,self.i,self.client,self.send,self.registry)

    def request(self,msg=3):
        return self.l.request(self.oid,owner=10,policy=self.p,message_id=msg)

    def view(self):
        return self.g.snapshot(self.oid,owner=10,policy=self.p)

    def status(self,rid):
        return self.l.status(rid,owner=10,policy=self.p)

    def decision(self,c,ops):
        return dict(request_sha256=c["request_sha256"],reason="Useful next step",ops=ops)

    def test_p01_request_replay_apply_and_no_execution(self):
        rid=self.request()
        self.assertEqual(self.request(),rid)
        c=self.l.claim(self.p)
        self.assertEqual(c["context"]["revision"],0)
        self.assertIsNone(self.l.claim(self.p))
        self.send.return_value=SimpleNamespace(text=json.dumps(self.decision(c,[task("a"),task("b",["a"])])),
            conversation=SimpleNamespace(conversation_id="fresh"))
        d,cid=self.l.turn(c)
        self.assertTrue(self.l.finish(c,self.p,decision=d,cid=cid))
        self.assertEqual(self.view()["next_candidate"],"a")
        self.assertEqual(self.status(rid)["state"],"applied")
        self.assertEqual(self.status(rid)["applied_revision"],1)
        self.assertFalse(self.l.finish(c,self.p,decision=d,cid=cid))
        self.assertIsNone(self.m.latest(self.p))
        self.assertEqual(self.request(),rid)

    def test_p02_stale_owner_revision(self):
        rid=self.request()
        c=self.l.claim(self.p)
        self.g.revise(self.oid,dict(base_revision=0,ops=[task("owner")]),owner=10,policy=self.p,message_id=4)
        self.l.finish(c,self.p,decision=self.decision(c,[task("model")]),cid="fresh")
        self.assertEqual(self.status(rid)["state"],"stale")
        self.assertEqual(self.view()["next_candidate"],"owner")

    def test_p03_new_intent_and_classification_fence(self):
        rid=self.request()
        c=self.l.claim(self.p)
        iid=self.i.receive("demo","New direction",raw="New direction",owner=10,policy=self.p,message_id=4,update_id=100)
        self.l.finish(c,self.p,decision=self.decision(c,[task("a")]),cid="fresh")
        self.assertEqual(self.status(rid)["state"],"stale")
        rid=self.request(5)
        c=self.l.claim(self.p)
        self.i.classify(iid,"direction","Mobile first",raw="classify",owner=10,policy=self.p,message_id=6,update_id=101)
        self.l.finish(c,self.p,decision=self.decision(c,[task("b")]),cid="fresh2")
        self.assertEqual(self.status(rid)["state"],"stale")
        self.assertEqual(self.view()["revision"],0)

    def test_p04_invalid_patch_rolls_back_and_terminal_ops_denied(self):
        rid=self.request()
        c=self.l.claim(self.p)
        for ops in ([dict(op="accept",key="a",reason="done")],[dict(op="cancel",key="a",reason="stop")]):
            with self.assertRaises(ValueError):
                parse(json.dumps(self.decision(c,ops)),c)
        self.l.finish(c,self.p,decision=self.decision(c,[task("a",["b"]),task("b",["a"])]),cid="fresh")
        self.assertEqual(self.status(rid)["state"],"failed")
        self.assertEqual(self.view()["tasks"],[])

    def test_p05_recovery_scope_and_no_change(self):
        rid=self.request()
        c=self.l.claim(self.p)
        self.l.recover()
        self.assertEqual(self.status(rid)["state"],"interrupted")
        self.assertIsNone(self.l.claim(self.p))
        rid=self.request(4)
        self.assertIsNone(self.l.claim(replace(self.p,generation=1)))
        self.assertEqual(self.status(rid)["state"],"stale")
        rid=self.request(5)
        c=self.l.claim(self.p)
        self.l.finish(c,self.p,decision=self.decision(c,[]),cid="fresh")
        self.assertEqual(self.status(rid)["state"],"no_change")
        self.assertEqual(self.view()["revision"],0)

    def test_p06_owner_and_identity(self):
        with self.assertRaises(ValueError):
            self.l.request(self.oid,owner=11,policy=self.p,message_id=3)
        rid=self.request()
        c=self.l.claim(self.p)
        self.l.finish(c,self.p,decision=self.decision(c,[task("a")]),cid="main")
        self.assertEqual(self.status(rid)["state"],"failed")
        with self.assertRaises(ValueError):
            self.l.status(rid,owner=11,policy=self.p)
        self.assertEqual(self.view()["revision"],0)

    def test_p07_host_shared_lane_and_stop(self):
        h=object.__new__(AgentRelay)
        h.project_planning=self.l
        h._planning_thread=None
        h._intent_thread=Mock()
        h._intent_thread.is_alive.return_value=True
        h.control=ControlState(str(self.root/"control.json"))
        h._shutdown=threading.Event()
        h._mission_policy=lambda generation=None:replace(self.p,generation=h.control.generation() if generation is None else generation)
        h._start_managed_thread=lambda t:t.run()
        rid=self.request()
        h._tick_project_planning()
        self.assertEqual(self.status(rid)["state"],"queued")
        h._intent_thread=None
        def turn(c):
            h.control.stop()
            return self.decision(c,[task("a")]),"fresh"
        self.l.turn=turn
        h._tick_project_planning()
        self.assertEqual(self.status(rid)["state"],"stale")
        self.assertEqual(self.view()["revision"],0)
