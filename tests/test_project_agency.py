"""NA-09.6a grant source, budget CAS, scope, restart and no dispatch."""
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
from project_task_graph import TaskGraph
from project_mission_fence import MissionFence
from project_agency import AgencyStore


class AgencyTests(TestCase):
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
        self.f=MissionFence(TaskGraph(self.k))
        self.a=AgencyStore(self.k)

    def start(self,msg=3,minutes=10,plans=2,missions=1,oid=None,policy=None,owner=10):
        return self.a.start(oid or self.oid,minutes,plans,missions,owner=owner,
            policy=policy or self.p,message_id=msg)

    def show(self,gid,policy=None):
        return self.a.show(gid,owner=10,policy=policy or self.p)

    def reserve(self,gid,kind="plan",op="a"*64,policy=None):
        with self.k.transaction(write=True) as db:
            return self.a.reserve(db,gid,kind,op,policy or self.p)

    def test_a01_durable_grant_and_source_replay(self):
        gid=self.start()
        self.a=AgencyStore(ProjectKernel(EventJournal(self.j.path,"bot-5"),clock=lambda:self.now))
        self.assertEqual(self.start(),gid)
        v=self.show(gid)
        self.assertEqual(v["state"],"live")
        self.assertEqual(v["remaining"],{"plan":2,"mission":1})
        self.assertEqual(v["grant"]["objective"]["goal"],"Goal")
        self.assertEqual(v["grant"]["per_mission"]["max_worker_turns"],1)
        self.assertFalse(v["grant"]["merge_allowed"])
        self.assertFalse(v["dispatch_implemented"])
        self.assertIsNone(self.m.latest(self.p))
        with self.assertRaises(ValueError):
            self.start(plans=3)
        with self.assertRaisesRegex(ValueError,"agency_already_live"):
            self.start(msg=4)

    def test_a02_independent_budgets_duplicate_and_exhaustion(self):
        gid=self.start()
        self.assertIsNotNone(self.reserve(gid))
        self.assertIsNone(self.reserve(gid))
        self.assertIsNotNone(self.reserve(gid,op="b"*64))
        self.assertIsNone(self.reserve(gid,op="c"*64))
        self.assertEqual(self.show(gid)["remaining"],{"plan":0,"mission":1})
        self.assertIsNotNone(self.reserve(gid,"mission"))
        self.assertEqual(self.show(gid)["state"],"exhausted")
        gid2=self.start(msg=4)
        self.assertIsNone(self.reserve(gid2))
        self.assertIsNotNone(self.reserve(gid2,op="d"*64))
        self.assertIsNone(self.m.latest(self.p))

    def test_a03_debit_rolls_back_with_admission(self):
        gid=self.start()
        with self.assertRaises(RuntimeError):
            with self.k.transaction(write=True) as db:
                self.assertIsNotNone(self.a.reserve(db,gid,"plan","a"*64,self.p))
                raise RuntimeError("admission failed")
        self.assertEqual(self.show(gid)["used"]["plan"],0)
        self.assertIsNotNone(self.reserve(gid))

    def test_a04_expiry_generation_and_policy(self):
        gid=self.start()
        self.assertIsNone(self.reserve(gid,policy=replace(self.p,generation=1)))
        self.assertIsNone(self.reserve(gid,policy=replace(self.p,projects={"demo":"owner/changed"})))
        self.assertIsNone(self.reserve(gid,policy=replace(self.p,owners=frozenset({11}))))
        self.assertIsNone(self.reserve(gid,"mission",policy=replace(self.p,execution_enabled=False)))
        self.now=1590
        self.assertIsNone(self.reserve(gid,"mission"))
        self.assertIsNotNone(self.reserve(gid))
        self.now=1600
        self.assertEqual(self.show(gid)["state"],"expired")
        self.assertIsNone(self.reserve(gid,op="b"*64))
        self.assertNotEqual(self.start(msg=4),gid)

    def test_a05_revoke_and_new_allowance_no_revival(self):
        gid=self.start()
        self.reserve(gid)
        self.a.revoke(gid,owner=10,policy=self.p,message_id=4)
        self.a.revoke(gid,owner=10,policy=self.p,message_id=4)
        self.assertEqual(self.show(gid)["state"],"revoked")
        self.assertIsNone(self.reserve(gid,op="b"*64))
        new=self.start(msg=5)
        self.assertNotEqual(new,gid)
        self.assertIsNone(self.reserve(new))
        self.assertIsNotNone(self.reserve(new,op="b"*64))
        self.assertEqual(self.show(gid)["used"]["plan"],1)

    def test_a06_project_pause_and_isolation(self):
        gid=self.start()
        self.f.set_pause(self.pid,True,owner=10,policy=self.p,message_id=4)
        self.assertEqual(self.show(gid)["state"],"paused")
        self.assertIsNone(self.reserve(gid))
        other=self.k.register("other","Other","Direction",owner=10,policy=self.p,message_id=5)
        oid=self.k.objective(other,"Other",["Pass"],owner=10,policy=self.p,message_id=6)
        new=self.start(msg=7,oid=oid)
        self.assertIsNotNone(self.reserve(new))
        self.f.set_pause(self.pid,False,owner=10,policy=self.p,message_id=8)
        self.assertEqual(self.show(gid)["state"],"live")
        self.assertIsNotNone(self.reserve(gid))

    def test_a07_limits_owner_and_execution_mode(self):
        for kw in (dict(minutes=0),dict(plans=True),dict(plans=25),dict(missions=13),
            dict(plans=0,missions=0),dict(owner=11),dict(policy=replace(self.p,execution_enabled=False))):
            with self.assertRaises(ValueError):
                self.start(**kw)
        gid=self.start(missions=0,policy=replace(self.p,execution_enabled=False))
        with self.assertRaises(ValueError):
            self.a.show(gid,owner=11,policy=self.p)
        with self.assertRaises(ValueError):
            self.a.revoke(gid,owner=11,policy=self.p,message_id=4)
        self.assertIsNone(self.reserve(gid,"mission"))
        self.assertEqual(self.show(gid)["remaining"]["plan"],2)

    def test_a08_host_records_only_and_reads_while_stopped(self):
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},mission_allowed_user_ids={10})
        h.control=ControlState(str(self.root/"control.json"))
        h.project_kernel=self.k
        h.project_agency=self.a
        h._mission_policy=lambda generation:replace(self.p,generation=generation)
        h.api=Mock()
        h.client=Mock()
        h.work=Mock()
        message=dict(chat=dict(id=-123,type="supergroup"),message_id=3,
            text=f"/project@RagnaBot agency-start {self.oid} 10 2 1",
            **{"from":dict(id=10,is_bot=False)})
        h.control.stop()
        h._handle_project_command(message)
        self.assertEqual(self.a.status(self.oid,owner=10,policy=self.p)["items"],[])
        h.control.resume()
        h._handle_project_command(message)
        self.assertIn("automatic dispatch not implemented",h.api.call.call_args.args[1]["text"])
        h.control.stop()
        h._handle_project_command({**message,"text":"/project@RagnaBot agency "+self.oid})
        self.assertIn("generation_changed",h.api.call.call_args.args[1]["text"])
        h.client.send.assert_not_called()
        h.work.start.assert_not_called()
        self.assertIsNone(self.m.latest(self.p))

    def test_a09_four_live_allowance_cap(self):
        self.start()
        for n in range(3):
            oid=self.k.objective(self.pid,"Other "+str(n),["Pass"],owner=10,policy=self.p,message_id=10+n)
            self.start(msg=20+n,oid=oid)
        oid=self.k.objective(self.pid,"Fifth",["Pass"],owner=10,policy=self.p,message_id=14)
        with self.assertRaisesRegex(ValueError,"agency_capacity"):
            self.start(msg=24,oid=oid)
        self.now+=600
        self.assertIsNotNone(self.start(msg=24,oid=oid))
