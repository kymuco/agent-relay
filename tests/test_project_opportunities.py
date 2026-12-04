"""NA-09.6b read-only event opportunities, no autonomous effects."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from mission_state import MissionPolicy,MissionRequest,MissionStore
from project_kernel import ProjectKernel
from project_task_graph import TaskGraph
from project_intent import IntentInbox
from project_steering import Steering
from project_mission_fence import MissionFence
from project_knowledge import ProjectKnowledge
from project_planning import PlanningLane
from project_agency import AgencyStore
from project_opportunities import OpportunityDiscovery


def task(k,deps=(),priority=50,op="add"):
    return dict(op=op,key=k,title=k,description="Work "+k,criteria=["Check"],
        priority=priority,depends_on=list(deps))


class OpportunityTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.now=1000
        self.j=EventJournal(self.root/"events.db","bot-5")
        self.m=MissionStore(self.j,clock=lambda:self.now)
        self.k=ProjectKernel(self.j,clock=lambda:self.now)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo","other":"owner/other"},-123,0,
            execution_enabled=True)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.g=TaskGraph(self.k)
        self.i=IntentInbox(self.k)
        self.s=Steering(self.g,self.i)
        self.f=MissionFence(self.g)
        self.n=ProjectKnowledge(self.k)
        self.send=Mock()
        self.l=PlanningLane(self.g,self.i,Mock(),self.send,SimpleNamespace(main_id="main",get=lambda k:k))
        self.a=AgencyStore(self.k)
        self.d=OpportunityDiscovery(self.a,self.l)

    def grant(self,plans=2,missions=2,msg=3,oid=None):
        return self.a.start(oid or self.oid,10,plans,missions,owner=10,policy=self.p,message_id=msg)

    def preview(self,gid,policy=None):
        return self.d.preview(gid,owner=10,policy=policy or self.p)

    def debit(self,gid,c):
        # Fixture only; future admission must bind an operation atomically.
        with self.k.transaction(write=True) as db:
            return self.a.reserve(db,gid,c["kind"],c["opportunity"],self.p)

    def patch(self,rev,ops,msg=4):
        return self.g.revise(self.oid,dict(base_revision=rev,ops=ops),owner=10,policy=self.p,message_id=msg)

    def test_o01_stable_preview_no_budget_or_effect(self):
        gid=self.grant()
        a=self.preview(gid)
        self.now+=20
        self.assertEqual(self.preview(gid),a)
        self.assertEqual(a["candidate"]["kind"],"plan")
        self.assertFalse(a["execution_authorized"])
        self.assertEqual(self.d.discover(self.p),[a])
        self.assertEqual(self.a.show(gid,owner=10,policy=self.p)["used"],{"plan":0,"mission":0})
        self.assertIsNone(self.m.latest(self.p))
        self.send.assert_not_called()

    def test_o02_model_patch_does_not_self_trigger(self):
        gid=self.grant()
        a=self.preview(gid)["candidate"]
        self.debit(gid,a)
        rid=self.l.request(self.oid,owner=10,policy=self.p,message_id=5)
        self.assertEqual(self.preview(gid)["reason"],"planning_pending")
        c=self.l.claim(self.p)
        self.l.finish(c,self.p,decision=dict(request_sha256=c["request_sha256"],reason="Useful",ops=[task("a")]),cid="fresh")
        self.assertEqual(self.l.status(rid,owner=10,policy=self.p)["state"],"applied")
        b=self.preview(gid)["candidate"]
        self.assertEqual(b["kind"],"mission")
        self.assertNotEqual(a["context_sha256"],b["context_sha256"])
        self.patch(1,[task("a",priority=80,op="revise")],6)
        self.assertEqual(self.preview(gid)["candidate"]["kind"],"plan")
        self.assertNotEqual(self.preview(gid)["candidate"]["opportunity"],a["opportunity"])

    def test_o03_intent_and_knowledge_trigger(self):
        gid=self.grant(plans=4)
        a=self.preview(gid)["candidate"]
        self.debit(gid,a)
        iid=self.i.receive("demo","New idea",raw="New idea",owner=10,policy=self.p,message_id=4,update_id=100)
        b=self.preview(gid)["candidate"]
        self.assertNotEqual(a["opportunity"],b["opportunity"])
        self.debit(gid,b)
        self.i.classify(iid,"idea","Consider later",raw="classify",owner=10,policy=self.p,message_id=5,update_id=101)
        c=self.preview(gid)["candidate"]
        self.assertNotEqual(c["opportunity"],b["opportunity"])
        self.debit(gid,c)
        self.n.remember(self.pid,dict(base_revision=0,kind="decision",title="Choice",body="New knowledge"),
            owner=10,policy=self.p,message_id=6)
        self.assertEqual(self.preview(gid)["candidate"]["kind"],"plan")

    def test_o04_priority_fingerprint_and_cross_grant_dedup(self):
        gid=self.grant(plans=0,missions=1)
        self.patch(0,[task("a",priority=90),task("b",["a"],100),task("c")])
        a=self.preview(gid)["candidate"]
        self.assertEqual(a["task_key"],"a")
        self.patch(1,[task("c",priority=60,op="revise")],5)
        self.assertEqual(self.preview(gid)["candidate"]["opportunity"],a["opportunity"])
        self.debit(gid,a)
        gid2=self.grant(plans=0,msg=6)
        self.assertEqual(self.preview(gid2)["candidate"]["task_key"],"c")
        self.patch(2,[task("a",priority=95,op="revise")],7)
        b=self.preview(gid2)["candidate"]
        self.assertEqual(b["task_key"],"a")
        self.assertNotEqual(b["opportunity"],a["opportunity"])

    def test_o05_unresolved_intent_and_holds(self):
        gid=self.grant(plans=0)
        self.patch(0,[task("a",priority=90),task("b")])
        iid=self.i.receive("demo","New constraint",raw="New constraint",owner=10,policy=self.p,message_id=5,update_id=100)
        self.assertEqual(self.preview(gid)["reason"],"human_intent_unresolved")
        self.i.classify(iid,"requirement","New constraint",raw="classify",owner=10,policy=self.p,message_id=6,update_id=101)
        self.assertEqual(self.preview(gid)["reason"],"human_intent_unresolved")
        self.s.apply(self.oid,iid,1,0,["a"],owner=10,policy=self.p,message_id=7)
        self.assertEqual(self.preview(gid)["candidate"]["task_key"],"b")

    def test_o06_bound_mission_and_terminal_signal(self):
        gid=self.grant()
        self.patch(0,[task("a")])
        a=self.preview(gid)["candidate"]
        self.debit(gid,a)
        m=self.m.create(MissionRequest("demo",10,2,1,1,"Work a",("Check",)),
            owner_user_id=10,message_id=20,policy=self.p)
        self.f.bind(self.oid,"a",m["mission_id"],1,owner=10,policy=self.p,message_id=21)
        self.assertEqual(self.preview(gid)["reason"],"native_mission_slot_busy")
        self.m.revoke(m["mission_id"],owner_user_id=10,policy=self.p)
        b=self.preview(gid)["candidate"]
        self.assertEqual(b["kind"],"plan")
        self.assertNotEqual(b["opportunity"],a["opportunity"])
        self.debit(gid,b)
        self.assertEqual(self.preview(gid)["reason"],"ready_tasks_already_attempted")

    def test_o07_pause_expiry_scope_and_other_project(self):
        gid=self.grant()
        other=self.k.register("other","Other","Direction",owner=10,policy=self.p,message_id=4)
        oid=self.k.objective(other,"Other",["Check"],owner=10,policy=self.p,message_id=5)
        second=self.grant(msg=6,oid=oid)
        a=self.preview(second)["candidate"]
        self.patch(0,[task("a")],7)
        self.assertEqual(self.preview(second)["candidate"],a)
        self.f.set_pause(self.pid,True,owner=10,policy=self.p,message_id=8)
        self.assertEqual(self.preview(gid)["reason"],"paused")
        self.assertEqual([v["grant_id"] for v in self.d.discover(self.p)],[second])
        self.assertEqual(self.preview(second,replace(self.p,generation=1))["reason"],"generation_changed")
        with self.assertRaises(ValueError):
            self.d.preview(second,owner=11,policy=self.p)
        self.now+=600
        self.assertEqual(self.d.discover(self.p),[])

    def test_o08_order_and_restart(self):
        gid=self.grant()
        oid=self.k.objective(self.pid,"Other",["Check"],owner=10,policy=self.p,message_id=4)
        second=self.grant(msg=5,oid=oid)
        self.assertEqual([v["grant_id"] for v in self.d.discover(self.p)],[gid,second])
        self.debit(gid,self.preview(gid)["candidate"])
        self.patch(0,[task("a")],6)
        self.d=OpportunityDiscovery(AgencyStore(ProjectKernel(EventJournal(self.j.path,"bot-5"),clock=lambda:self.now)),self.l)
        self.assertEqual([v["grant_id"] for v in self.d.discover(self.p)],[second,gid])

    def test_o09_host_preview_no_effect(self):
        gid=self.grant()
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},mission_allowed_user_ids={10})
        h.control=ControlState(str(self.root/"control.json"))
        h.project_kernel=self.k
        h.project_opportunities=self.d
        h._mission_policy=lambda generation:replace(self.p,generation=generation)
        h.api=Mock()
        h.client=Mock()
        h.work=Mock()
        msg=dict(chat=dict(id=-123,type="supergroup"),message_id=4,
            text=f"/project@RagnaBot opportunities {gid}",**{"from":dict(id=10,is_bot=False)})
        h._handle_project_command(msg)
        self.assertIn("new_planning_signal",h.api.call.call_args.args[1]["text"])
        h.control.stop()
        h._handle_project_command(msg)
        self.assertIn("generation_changed",h.api.call.call_args.args[1]["text"])
        self.assertEqual(self.a.show(gid,owner=10,policy=self.p)["used"],{"plan":0,"mission":0})
        h.client.send.assert_not_called()
        h.work.start.assert_not_called()
