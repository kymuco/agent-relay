"""NA-09.4a objective steering, selective holds, history and scope fences."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from mission_state import MissionPolicy,MissionStore
from project_kernel import ProjectKernel
from project_intent import IntentInbox
from project_task_graph import TaskGraph
from project_steering import Steering
from project_planning import PlanningLane


def task(k,deps=(),op="add"):
    return dict(op=op,key=k,title=k,description="Work "+k,criteria=["Check"],
        priority=70,depends_on=list(deps))


class SteeringTests(TestCase):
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
        self.s=Steering(self.g,self.i)
        self.patch(0,[task("a"),task("b",["a"]),task("c")],3)
        self.iid=self.i.receive("demo","New requirement",raw="New requirement",owner=10,policy=self.p,
            message_id=4,update_id=100)

    def classify(self,kind="requirement"):
        self.i.classify(self.iid,kind,"New requirement",raw="classify",owner=10,
            policy=self.p,message_id=5,update_id=101)

    def patch(self,rev,ops,msg):
        return self.g.revise(self.oid,dict(base_revision=rev,ops=ops),owner=10,policy=self.p,message_id=msg)

    def apply(self,gr=1,sr=0,targets=None,msg=6,owner=10,policy=None,oid=None):
        return self.s.apply(oid or self.oid,self.iid,gr,sr,["a"] if targets is None else targets,
            owner=owner,policy=policy or self.p,message_id=msg)

    def view(self):
        return self.g.snapshot(self.oid,owner=10,policy=self.p)

    def states(self):
        return {t["key"]:t["readiness"] for t in self.view()["tasks"]}

    def review(self,k,gr,sr,msg):
        return self.s.review(self.oid,k,gr,sr,"Owner re-evaluated",owner=10,policy=self.p,message_id=msg)

    def test_s01_selective_holds_and_recovery(self):
        self.classify()
        self.assertEqual(self.apply(),1)
        self.assertEqual(self.apply(),1)
        self.assertEqual(self.states(),{"a":"review_required","b":"review_required","c":"ready"})
        self.assertEqual(self.view()["next_candidate"],"c")
        self.g=TaskGraph(ProjectKernel(EventJournal(self.j.path,"bot-5")))
        self.assertEqual(self.view()["revision"],2)
        self.assertEqual(self.view()["steering"]["holds"],{"a":1,"b":1})
        v=self.i.show(self.iid,owner=10,policy=self.p)
        self.assertTrue(v["applied"])
        self.assertEqual(v["applications"],[dict(objective_id=self.oid,revision=1)])
        self.assertIsNone(self.m.latest(self.p))

    def test_s02_accepted_history_and_transitive_readiness(self):
        self.classify()
        self.patch(1,[dict(op="accept",key="a",reason="Owner accepted")],7)
        self.patch(2,[dict(op="accept",key="b",reason="Owner accepted")],8)
        self.apply(gr=3,msg=9)
        self.patch(4,[task("d",["b"])],10)
        self.assertEqual(self.states()["d"],"blocked")
        self.assertEqual(next(t for t in self.view()["tasks"] if t["key"]=="a")["state"],"accepted")
        self.review("b",5,1,11)
        self.assertEqual(self.states()["b"],"review_required")
        self.assertEqual(self.states()["d"],"blocked")
        self.review("a",6,2,12)
        self.assertEqual(self.states()["b"],"accepted")
        self.assertEqual(self.states()["d"],"ready")

    def test_s03_hold_survives_replan_and_blocks_acceptance(self):
        self.classify()
        self.apply()
        with self.assertRaisesRegex(ValueError,"task_not_ready"):
            self.patch(2,[dict(op="accept",key="a",reason="Done")],7)
        self.patch(2,[task("a",op="revise")],7)
        self.assertEqual(self.states()["a"],"review_required")
        self.review("a",3,1,8)
        self.assertEqual(self.states()["a"],"ready")
        self.patch(4,[dict(op="accept",key="a",reason="Done")],9)
        self.assertEqual(self.states()["b"],"review_required")
        self.review("b",5,2,10)
        self.assertEqual(self.states()["b"],"ready")

    def test_s04_invalid_scope_classification_and_stale_versions(self):
        with self.assertRaises(ValueError):
            self.apply()
        self.classify()
        for kw in (dict(owner=11),dict(gr=0),dict(sr=1),dict(targets=["missing"]),
                   dict(policy=replace(self.p,projects={"demo":"owner/other"}))):
            with self.assertRaises(ValueError):
                self.apply(**kw)
        self.assertEqual(self.view()["revision"],1)
        self.apply()
        with self.assertRaises(ValueError):
            self.apply(gr=2,sr=1,msg=7)
        with self.assertRaises(ValueError):
            self.patch(1,[task("x")],8)
        self.assertEqual(self.view()["revision"],2)

    def test_s05_other_objective_and_planning_fence(self):
        other=self.k.objective(self.pid,"Other",["Pass"],owner=10,policy=self.p,message_id=7)
        lane=PlanningLane(self.g,self.i,Mock(),Mock(),SimpleNamespace(main_id="main",get=lambda k:k))
        self.classify()
        rid=lane.request(self.oid,owner=10,policy=self.p,message_id=8)
        c=lane.claim(self.p)
        self.apply()
        self.assertFalse(lane.live(c,self.p))
        lane.finish(c,self.p,decision=dict(request_sha256=c["request_sha256"],reason="New",ops=[task("x")]),cid="fresh")
        self.assertEqual(lane.status(rid,owner=10,policy=self.p)["state"],"stale")
        self.assertEqual(self.g.snapshot(other,owner=10,policy=self.p)["revision"],0)
        rid=lane.request(self.oid,owner=10,policy=self.p,message_id=9)
        c=lane.claim(self.p)
        self.assertEqual(c["context"]["steering"]["requirements"][0]["summary"],"New requirement")

    def test_s06_idea_not_applied_and_all_scope(self):
        self.classify("idea")
        with self.assertRaises(ValueError):
            self.apply(targets="*")
        iid=self.i.receive("demo","New direction",raw="direction",owner=10,policy=self.p,message_id=7,update_id=103)
        self.i.classify(iid,"direction","New direction",raw="classify",owner=10,policy=self.p,message_id=8,update_id=104)
        self.iid=iid
        self.apply(targets="*")
        self.assertIsNone(self.view()["next_candidate"])

    def test_s07_host_controls(self):
        self.classify()
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},mission_allowed_user_ids={10})
        h.control=ControlState(str(self.root/"control.json"))
        h.project_kernel=self.k
        h.project_steering=self.s
        h._mission_policy=lambda generation:replace(self.p,generation=generation)
        h.api=Mock()
        h.work=Mock()
        h.client=Mock()
        message=dict(chat=dict(id=-123,type="supergroup"),message_id=6,
            text=f"/project@RagnaBot steer {self.oid} {self.iid} 1 0 | a",
            **{"from":dict(id=10,is_bot=False)})
        h.control.stop()
        h._handle_project_command(message)
        self.assertEqual(self.view()["revision"],1)
        h.control.resume()
        h._handle_project_command(message)
        self.assertEqual(self.view()["revision"],2)
        h.control.stop()
        h._handle_project_command({**message,"text":"/project@RagnaBot steering "+self.oid})
        self.assertIn("Review holds: a, b",h.api.call.call_args.args[1]["text"])
        h.work.start.assert_not_called()
        h.client.send.assert_not_called()
        self.assertIsNone(self.m.latest(self.p))
