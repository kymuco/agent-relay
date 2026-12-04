"""NA-09.5b consolidation uses exact historical source and bounded authority."""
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
from mission_state import MissionPolicy,MissionRequest,MissionStore
from project_kernel import ProjectKernel
from project_knowledge import ProjectKnowledge,planning_context
from project_consolidation import Consolidation,parse
from project_task_graph import TaskGraph
from project_intent import IntentInbox
from project_planning import PlanningLane


class ConsolidationTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.now=1000
        self.j=EventJournal(self.root/"events.db","bot-5")
        self.m=MissionStore(self.j,clock=lambda:self.now)
        self.k=ProjectKernel(self.j,clock=lambda:self.now)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.n=ProjectKnowledge(self.k)
        self.send=Mock()
        self.registry=SimpleNamespace(main_id="main",get=lambda k:k)
        self.c=Consolidation(self.n,Mock(),self.send,self.registry)
        self.mission=self.m.create(MissionRequest("demo",10,2,1,1,"Test",("Check",)),
            owner_user_id=10,message_id=20,policy=self.p)
        self.mid=self.mission["mission_id"]

    def result(self,link=True):
        if link:
            self.k.link(self.oid,self.mid,owner=10,policy=self.p,message_id=21)
        body=json.dumps(dict(mission_id=self.mid,event_id="event",repository="owner/repo",project="demo",
            work_status="needs_review",remote_verified=False,commit_sha="",evidence_level="event_only",
            result=dict(developer_summary="Worker claim",secret="not forwarded")))
        with self.k.transaction(write=True) as db:
            db.execute("INSERT INTO mission_dispatch(mission_id,branch,proposal_sha256,work_id,state) VALUES (?,?,?,?,?)",
                (self.mid,"branch","a"*64,1,"returned"))
            db.execute("INSERT INTO mission_results VALUES (?,?,?)",(self.mid,"event",body))

    def grant(self,msg=3,count=1):
        return self.c.grant(self.pid,10,count,owner=10,policy=self.p,message_id=msg)

    def status(self):
        return self.c.status(self.pid,owner=10,policy=self.p)

    def context(self):
        with self.k.transaction() as db:
            return planning_context(db,self.k.project(db,self.pid,10,self.p),10,self.p.chat_id,self.j.agent_id)

    def decision(self,c):
        return dict(request_sha256=c["request_sha256"],notes=[dict(kind="hypothesis",title="Check claim",body="Not verified")])

    def test_n01_automatic_claim_only_after_link_and_grant(self):
        self.result(link=False)
        self.assertIsNone(self.c.claim(self.p))
        gid=self.grant()
        self.assertEqual(self.grant(),gid)
        self.assertIsNone(self.c.claim(self.p))
        self.k.link(self.oid,self.mid,owner=10,policy=self.p,message_id=21)
        c=self.c.claim(self.p)
        self.assertEqual(c["context"]["evidence"]["event_id"],"event")
        self.assertEqual(c["context"]["untrusted_report_excerpts"],{"developer_summary":"Worker claim"})
        self.assertEqual(self.status()["grant"]["used"],1)
        self.assertIsNone(self.c.claim(self.p))
        self.send.return_value=SimpleNamespace(text=json.dumps(self.decision(c)),
            conversation=SimpleNamespace(conversation_id="fresh"))
        d,cid=self.c.turn(c)
        self.assertTrue(self.c.finish(c,self.p,decision=d,cid=cid))
        self.assertEqual(self.context()["active_notes"],[])
        self.assertEqual(self.context()["advisory_results"][0]["source"],"model_proposal")
        self.assertEqual(self.context()["revision"],0)
        self.assertEqual(self.m.latest(self.p)["mission_id"],self.mid)
        self.grant(msg=4)
        self.assertIsNone(self.c.claim(self.p))

    def test_n02_revocation_replacement_expiry_and_generation(self):
        self.result()
        self.grant()
        c=self.c.claim(self.p)
        self.c.stop(self.pid,owner=10,policy=self.p,message_id=4)
        self.assertFalse(self.c.live(c,self.p))
        self.c.finish(c,self.p,decision=self.decision(c),cid="fresh")
        self.assertEqual(self.status()["attempts"][0]["state"],"stale")
        self.assertEqual(self.context()["advisory_results"],[])

    def test_n03_expired_claim_never_admitted(self):
        self.result()
        self.grant()
        c=self.c.claim(self.p)
        self.now+=600
        self.assertFalse(self.c.live(c,self.p))
        self.c.finish(c,self.p,decision=self.decision(c),cid="fresh")
        self.assertEqual(self.status()["attempts"][0]["state"],"stale")

    def test_n04_restart_debit_and_no_replay(self):
        self.result()
        self.grant(count=2)
        c=self.c.claim(self.p)
        self.c=Consolidation(ProjectKnowledge(ProjectKernel(self.j,clock=lambda:self.now)),Mock(),self.send,self.registry)
        self.c.recover()
        self.assertEqual(self.status()["attempts"][0]["state"],"interrupted")
        self.assertEqual(self.status()["grant"]["used"],1)
        self.assertIsNone(self.c.claim(self.p))
        self.assertFalse(self.c.finish(c,self.p,decision=self.decision(c),cid="fresh"))

    def test_n05_owner_change_and_planning_fence(self):
        self.result()
        self.grant()
        c=self.c.claim(self.p)
        self.n.remember(self.pid,dict(base_revision=0,kind="decision",title="Choice",body="Owner choice"),
            owner=10,policy=self.p,message_id=4)
        self.assertFalse(self.c.live(c,self.p))
        self.c.finish(c,self.p,decision=self.decision(c),cid="fresh")
        self.assertEqual(self.status()["attempts"][0]["state"],"stale")

    def test_n06_schema_and_conversation_scope(self):
        self.result()
        self.grant()
        c=self.c.claim(self.p)
        for d in ({**self.decision(c),"action":"execute"},
                  {**self.decision(c),"request_sha256":"wrong"},
                  dict(request_sha256=c["request_sha256"],notes=[dict(kind="decision",title="x",body="x")])):
            with self.assertRaises(ValueError):
                parse(json.dumps(d),c)
        self.c.finish(c,self.p,decision=self.decision(c),cid="main")
        self.assertEqual(self.status()["attempts"][0]["state"],"failed")
        with self.assertRaises(ValueError):
            self.c.status(self.pid,owner=11,policy=self.p)

    def test_n07_planner_receives_advisory_and_stale_return_fenced(self):
        self.result()
        self.grant()
        g=TaskGraph(self.k)
        i=IntentInbox(self.k)
        lane=PlanningLane(g,i,Mock(),Mock(),self.registry)
        rid=lane.request(self.oid,owner=10,policy=self.p,message_id=5)
        p=lane.claim(self.p)
        c=self.c.claim(self.p)
        self.c.finish(c,self.p,decision=self.decision(c),cid="fresh")
        self.assertFalse(lane.live(p,self.p))
        lane.finish(p,self.p,decision=dict(request_sha256=p["request_sha256"],reason="No change",ops=[]),cid="other")
        self.assertEqual(lane.status(rid,owner=10,policy=self.p)["state"],"stale")
        lane.request(self.oid,owner=10,policy=self.p,message_id=6)
        p=lane.claim(self.p)
        self.assertEqual(p["context"]["knowledge"]["advisory_results"][0]["notes"][0]["kind"],"hypothesis")

    def test_n08_host_serializes_and_fences_stop(self):
        self.result()
        self.grant()
        h=object.__new__(AgentRelay)
        h.project_consolidation=self.c
        h._intent_thread=Mock()
        h._intent_thread.is_alive.return_value=True
        h._planning_thread=None
        h._consolidation_thread=None
        h._consolidation_next_poll=0
        h.control=ControlState(str(self.root/"control.json"))
        h._shutdown=threading.Event()
        h._mission_policy=lambda generation=None:replace(self.p,generation=h.control.generation() if generation is None else generation)
        h._start_managed_thread=lambda t:t.run()
        h._tick_project_consolidation()
        self.assertEqual(self.status()["grant"]["used"],0)
        h._intent_thread=None
        def turn(c):
            h.control.stop()
            return self.decision(c),"fresh"
        self.c.turn=turn
        h._tick_project_consolidation()
        self.assertEqual(self.status()["attempts"][0]["state"],"stale")
        self.assertEqual(self.context()["advisory_results"],[])
