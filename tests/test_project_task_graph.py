"""NA-09.3a durable task graph, owner revision CAS and no execution."""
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
from project_task_graph import TaskGraph,command


def task(k,deps=(),priority=50,op="add"):
    return dict(op=op,key=k,title=k,description="Work "+k,
        criteria=["Check result"],priority=priority,depends_on=list(deps))


class TaskGraphTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.journal=EventJournal(self.root/"events.db","bot-5")
        self.missions=MissionStore(self.journal)
        self.k=ProjectKernel(self.journal)
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0)
        self.pid=self.k.register("demo","Demo","Direction",owner=10,policy=self.p,message_id=1)
        self.oid=self.k.objective(self.pid,"Goal",["Pass"],owner=10,policy=self.p,message_id=2)
        self.g=TaskGraph(self.k)

    def patch(self,rev,ops,msg=3,oid=None,policy=None,owner=10):
        return self.g.revise(oid or self.oid,dict(base_revision=rev,ops=ops),
            owner=owner,policy=policy or self.p,message_id=msg)

    def view(self,policy=None):
        return self.g.snapshot(self.oid,owner=10,policy=policy or self.p)

    def test_g01_restart_and_priority_readiness(self):
        self.assertEqual(self.patch(0,[task("build",["design"],100),task("design",priority=20),
            task("research",priority=80)]),1)
        self.g=TaskGraph(ProjectKernel(EventJournal(self.journal.path,"bot-5")))
        v=self.view(replace(self.p,generation=8))
        self.assertEqual(v["revision"],1)
        self.assertEqual(v["next_candidate"],"research")
        self.assertEqual({t["key"]:t["readiness"] for t in v["tasks"]},
            {"build":"blocked","design":"ready","research":"ready"})
        self.assertFalse(v["execution_authorized"])
        self.assertIsNone(self.missions.latest(self.p))

    def test_g02_atomic_reject_cycle_and_missing_dependencies(self):
        for ops in ([task("a",["b"]),task("b",["a"])],[task("a",["a"])],
                    [task("a",["missing"])],[task("a"),task("a")]):
            with self.assertRaises(ValueError):
                self.patch(0,ops)
            self.assertEqual(self.view()["tasks"],[])
            self.assertEqual(self.view()["revision"],0)
        self.patch(0,[task("a")])
        with self.assertRaises(ValueError):
            self.patch(1,[task("b"),task("a",["missing"],op="revise")],4)
        self.assertEqual([t["key"] for t in self.view()["tasks"]],["a"])

    def test_g03_replay_and_stale_revision(self):
        ops=[task("a")]
        self.patch(0,ops)
        self.assertEqual(self.patch(0,ops),1)
        with self.assertRaisesRegex(ValueError,"source_conflict"):
            self.patch(0,[task("b")])
        with self.assertRaisesRegex(ValueError,"stale_revision"):
            self.patch(0,[task("b")],4)
        self.patch(1,[task("b")],4)
        self.assertEqual(self.patch(0,ops),1)
        self.assertEqual(self.view()["revision"],2)

    def test_g04_acceptance_unlocks_only_after_prior_ready(self):
        self.patch(0,[task("a"),task("b",["a"])])
        a=dict(op="accept",key="a",reason="Owner reviewed")
        b=dict(op="accept",key="b",reason="Owner reviewed")
        with self.assertRaisesRegex(ValueError,"not_ready"):
            self.patch(1,[a,b],4)
        self.assertEqual(self.view()["revision"],1)
        self.patch(1,[a],4)
        self.assertEqual(self.view()["next_candidate"],"b")
        self.patch(2,[b],5)
        self.assertIsNone(self.view()["next_candidate"])
        self.assertIsNone(self.missions.latest(self.p))
        with self.assertRaises(ValueError):
            self.patch(3,[task("a",op="revise")],6)

    def test_g05_cancel_blocks_descendants_until_explicit_replan(self):
        self.patch(0,[task("a"),task("b",["a"])])
        self.patch(1,[dict(op="cancel",key="a",reason="Alternative"),
            task("c"),task("b",["c"],op="revise")],4)
        v=self.view()
        self.assertEqual(v["next_candidate"],"c")
        self.assertEqual(next(t for t in v["tasks"] if t["key"]=="a")["state"],"cancelled")
        self.patch(2,[dict(op="cancel",key="c",reason="Deferred")],5)
        self.assertIsNone(self.view()["next_candidate"])
        self.assertEqual(next(t for t in self.view()["tasks"] if t["key"]=="b")["blocked_by"],["c"])
        with self.assertRaises(ValueError):
            self.patch(3,[task("a")],6)

    def test_g06_owner_repo_and_objective_isolation(self):
        self.patch(0,[task("a")])
        other=self.k.objective(self.pid,"Other",["Pass"],owner=10,policy=self.p,message_id=8)
        with self.assertRaises(ValueError):
            self.patch(0,[task("b",["a"])],4,oid=other)
        with self.assertRaises(ValueError):
            self.patch(1,[task("b")],4,owner=11)
        changed=replace(self.p,projects={"demo":"owner/changed"})
        self.assertFalse(self.view(changed)["objective"]["scope_current"])
        self.assertIsNone(self.view(changed)["next_candidate"])
        with self.assertRaises(ValueError):
            self.patch(1,[task("b")],4,policy=changed)
        self.assertEqual(self.view()["revision"],1)

    def test_g07_validation_and_history(self):
        for invalid in (dict(task("a"),priority=True),dict(task("a"),criteria=[]),
                        dict(task("a"),depends_on=["b","b"]),dict(task("a"),grant=True)):
            with self.assertRaises(ValueError):
                self.patch(0,[invalid])
        self.patch(0,[task("a")])
        for n in range(1,12):
            self.patch(n,[task("a",op="revise",priority=n)],n+3)
        h=self.g.history(self.oid,owner=10,policy=self.p)
        self.assertEqual(len(h["items"]),10)
        self.assertEqual(h["items"][0]["revision"],12)
        older=self.g.history(self.oid,owner=10,policy=self.p,before=h["next_before"])
        self.assertEqual([r["revision"] for r in older["items"]],[2,1])

    def test_g08_task_capacity_and_batch_limits(self):
        with self.assertRaises(ValueError):
            self.patch(0,[task("a"+str(i)) for i in range(13)])
        for n in range(6):
            self.patch(n,[task("a"+str(i)) for i in range(n*10,(n+1)*10)],3+n)
        with self.assertRaises(ValueError):
            self.patch(6,[task("a"+str(i)) for i in range(60,65)],9)
        self.assertEqual(len(self.view()["tasks"]),60)

    def test_g09_host_control_and_read_only_board(self):
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},mission_allowed_user_ids={10})
        h.control=ControlState(str(self.root/"control.json"))
        h.project_kernel=self.k
        h.project_task_graph=self.g
        h._mission_policy=lambda generation:replace(self.p,generation=generation)
        h.api=Mock()
        h.client=Mock()
        h.work=Mock()
        import json
        raw="/project@RagnaBot plan "+self.oid+" | "+json.dumps(dict(base_revision=0,ops=[task("a")]))
        message=dict(chat=dict(id=-123,type="supergroup"),message_id=3,text=raw,
            **{"from":dict(id=10,is_bot=False)})
        h._handle_project_command({**message,"from":dict(id=11,is_bot=False)})
        h.api.call.assert_not_called()
        h.control.stop()
        h._handle_project_command(message)
        self.assertEqual(self.view()["revision"],0)
        h.control.resume()
        h._handle_project_command(message,expected_generation=0)
        self.assertEqual(self.view()["revision"],0)
        h._handle_project_command(message)
        self.assertEqual(self.view()["revision"],1)
        h.control.stop()
        h._handle_project_command({**message,"text":"/project@RagnaBot tasks "+self.oid})
        self.assertIn("Next candidate (not dispatched): a",h.api.call.call_args.args[1]["text"])
        h.client.send.assert_not_called()
        h.work.start.assert_not_called()
        self.assertIsNone(self.missions.latest(self.p))
