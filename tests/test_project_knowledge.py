"""NA-09.5a append-only continuity and exact historical result provenance."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
import hashlib
import json

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from mission_state import MissionPolicy,MissionRequest,MissionStore
from project_kernel import ProjectKernel
from project_intent import IntentInbox
from project_task_graph import TaskGraph
from project_planning import PlanningLane
from project_knowledge import ProjectKnowledge,planning_context


class KnowledgeTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.j=EventJournal(self.root/"events.db","bot-5")
        self.m=MissionStore(self.j)
        self.k=ProjectKernel(self.j)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo","other":"owner/other"},-123,0)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.n=ProjectKnowledge(self.k)

    def patch(self,base=0,**kw):
        return dict(base_revision=base,kind="decision",title="Use SQLite",body="Keep one journal",**kw)

    def remember(self,patch=None,msg=3,owner=10,policy=None,pid=None):
        return self.n.remember(pid or self.pid,patch or self.patch(),owner=owner,
            policy=policy or self.p,message_id=msg)

    def show(self,nid):
        return self.n.show(self.pid,nid,owner=10,policy=self.p)

    def context(self):
        with self.k.transaction() as db:
            p=self.k.project(db,self.pid,10,self.p)
            return planning_context(db,p,10,self.p.chat_id,self.j.agent_id)

    def ledger_result(self,*,link=True):
        m=self.m.create(MissionRequest("demo",10,2,1,1,"Test",("Check",)),
            owner_user_id=10,message_id=20,policy=self.p)
        mid=m["mission_id"]
        if link:
            self.k.link(self.oid,mid,owner=10,policy=self.p,message_id=21)
        event="fixture-event"
        body=json.dumps(dict(mission_id=mid,event_id=event,repository="owner/repo",project="demo",
            work_status="needs_review",remote_verified=False,commit_sha="",
            observed_at="2026-12-04T00:00:00Z",evidence_level="event_only",
            result={"worker_summary":"Untrusted claim"}),sort_keys=True)
        # Synthetic Host ledger fixture: not a live remote verification.
        with self.k.transaction(write=True) as db:
            db.execute("INSERT INTO mission_dispatch(mission_id,branch,proposal_sha256,work_id,state) VALUES (?,?,?,?,?)",
                (mid,"branch","a"*64,1,"returned"))
            db.execute("INSERT INTO mission_results VALUES (?,?,?)",(mid,event,body))
        return dict(mission_id=mid,event_id=event),body

    def test_k01_restart_replay_and_no_authority(self):
        nid=self.remember()
        self.n=ProjectKnowledge(ProjectKernel(EventJournal(self.j.path,"bot-5")))
        self.assertEqual(self.remember(),nid)
        self.assertEqual(self.show(nid)["record"]["source"],"owner_statement")
        self.assertEqual(self.context()["active_notes"][0]["id"],nid)
        self.assertEqual(self.context()["authority"],"none")
        self.assertIsNone(self.m.latest(self.p))

    def test_k02_supersession_retirement_and_stale_cas(self):
        a=self.remember()
        b=self.remember(self.patch(1,supersedes=a),4)
        self.assertFalse(self.show(a)["active"])
        self.assertEqual(self.show(a)["successor"]["id"],b)
        self.assertEqual([r["id"] for r in self.context()["active_notes"]],[b])
        with self.assertRaisesRegex(ValueError,"knowledge_stale"):
            self.remember(self.patch(1),5)
        with self.assertRaises(ValueError):
            self.remember(self.patch(2,supersedes=a),5)
        rid=self.n.retire(self.pid,b,2,"No longer relevant",owner=10,policy=self.p,message_id=5)
        self.assertEqual(self.n.retire(self.pid,b,2,"No longer relevant",owner=10,policy=self.p,message_id=5),rid)
        self.assertEqual(self.context()["active_notes"],[])
        self.assertEqual(self.show(b)["successor"]["kind"],"retire")
        self.assertEqual(self.context()["revision"],3)

    def test_k03_source_conflict_scope_and_cross_project_replacement(self):
        a=self.remember()
        with self.assertRaises(ValueError):
            self.remember({**self.patch(),"body":"Different"})
        with self.assertRaises(ValueError):
            self.n.show(self.pid,a,owner=11,policy=self.p)
        with self.assertRaises(ValueError):
            self.remember(self.patch(1),4,policy=replace(self.p,projects={"demo":"owner/changed"}))
        other=self.k.register("other","Other","Direction",owner=10,policy=self.p,message_id=5)
        with self.assertRaises(ValueError):
            self.remember(self.patch(0,supersedes=a),6,pid=other)
        self.assertEqual(self.context()["revision"],1)

    def test_k04_exact_linked_result_and_nonsemantic_evidence(self):
        ref,body=self.ledger_result()
        nid=self.remember({**self.patch(evidence=[ref]),"kind":"finding"})
        proof=self.show(nid)["record"]["evidence"][0]
        self.assertEqual(proof["body_sha256"],hashlib.sha256(body.encode()).hexdigest())
        self.assertEqual(proof["source"],"host_recorded_historical_result")
        self.assertFalse(proof["remote_verified"])
        self.assertNotIn("result",proof)
        self.assertEqual(self.context()["recent_results"]["items"],[proof])
        self.assertEqual(self.show(nid)["record"]["source"],"owner_statement")

    def test_k05_unlinked_wrong_event_and_atomic_failure(self):
        ref,_=self.ledger_result(link=False)
        with self.assertRaisesRegex(ValueError,"evidence_not_found"):
            self.remember(self.patch(evidence=[ref]))
        self.assertEqual(self.context()["revision"],0)
        self.k.link(self.oid,ref["mission_id"],owner=10,policy=self.p,message_id=21)
        with self.assertRaises(ValueError):
            self.remember(self.patch(evidence=[{**ref,"event_id":"unknown"}]))
        self.assertIsNotNone(self.remember(self.patch(evidence=[ref])))

    def test_k06_context_change_fences_planning(self):
        g=TaskGraph(self.k)
        i=IntentInbox(self.k)
        lane=PlanningLane(g,i,Mock(),Mock(),SimpleNamespace(main_id="main",get=lambda k:k))
        rid=lane.request(self.oid,owner=10,policy=self.p,message_id=4)
        c=lane.claim(self.p)
        self.assertEqual(c["context"]["knowledge"]["revision"],0)
        self.remember()
        self.assertFalse(lane.live(c,self.p))
        lane.finish(c,self.p,decision=dict(request_sha256=c["request_sha256"],reason="No change",ops=[]),cid="fresh")
        self.assertEqual(lane.status(rid,owner=10,policy=self.p)["state"],"stale")
        rid=lane.request(self.oid,owner=10,policy=self.p,message_id=5)
        c=lane.claim(self.p)
        self.assertEqual(c["context"]["knowledge"]["active_notes"][0]["title"],"Use SQLite")
        self.ledger_result()
        self.assertFalse(lane.live(c,self.p))

    def test_k07_bounds_and_history(self):
        for n in range(24):
            self.remember(self.patch(n),msg=100+n)
        with self.assertRaisesRegex(ValueError,"knowledge_capacity"):
            self.remember(self.patch(24),msg=200)
        old=self.context()["active_notes"][0]["id"]
        self.remember(self.patch(24,supersedes=old),msg=200)
        h=self.n.history(self.pid,owner=10,policy=self.p)
        self.assertEqual(h["active_count"],24)
        self.assertEqual(h["revision"],25)
        self.assertEqual(len(h["items"]),10)
        older=self.n.history(self.pid,owner=10,policy=self.p,before=h["next_before"])
        self.assertEqual(older["items"][0]["revision"],15)

    def test_k08_host_control_and_read_only_history(self):
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},mission_allowed_user_ids={10})
        h.control=ControlState(str(self.root/"control.json"))
        h.project_kernel=self.k
        h.project_knowledge=self.n
        h._mission_policy=lambda generation:replace(self.p,generation=generation)
        h.api=Mock()
        h.work=Mock()
        h.client=Mock()
        raw="/project@RagnaBot remember "+self.pid+" | "+json.dumps(self.patch())
        message=dict(chat=dict(id=-123,type="supergroup"),message_id=3,text=raw,
            **{"from":dict(id=10,is_bot=False)})
        h.control.stop()
        h._handle_project_command(message)
        self.assertEqual(self.context()["revision"],0)
        h.control.resume()
        h._handle_project_command(message)
        self.assertEqual(self.context()["revision"],1)
        h.control.stop()
        h._handle_project_command({**message,"text":"/project@RagnaBot knowledge "+self.pid})
        self.assertIn("Knowledge revision 1",h.api.call.call_args.args[1]["text"])
        h.work.start.assert_not_called()
        h.client.send.assert_not_called()
        self.assertIsNone(self.m.latest(self.p))
