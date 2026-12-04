"""Persistent project bootstrap on the real local mission/event database."""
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


class ProjectKernelTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.now=1000
        self.journal=EventJournal(self.root/"events.db","bot-5")
        self.missions=MissionStore(self.journal,clock=lambda:self.now)
        self.k=ProjectKernel(self.journal,clock=lambda:self.now)
        self.policy=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo","other":"owner/other"},-123,0)
        self.req=MissionRequest("demo",1,2,1,1,"Implement parser",("Tests pass",))

    def args(self,msg=1,owner=10,policy=None):
        return dict(owner=owner,policy=self.policy if policy is None else policy,message_id=msg)

    def register(self):
        return self.k.register("demo","Parser","Improve reliability",**self.args())

    def objective(self,pid,msg=2):
        return self.k.objective(pid,"Implement parser",["Tests pass"],**self.args(msg))

    def view(self,pid,policy=None,owner=10):
        return self.k.show(pid,owner=owner,policy=self.policy if policy is None else policy)

    def mission(self,msg=20,owner=10,request=None):
        return self.missions.create(request or self.req,owner_user_id=owner,message_id=msg,policy=self.policy)

    def test_p01_durable_identity_independent_of_generation_and_mission(self):
        pid=self.register()
        oid=self.objective(pid)
        self.k=ProjectKernel(EventJournal(self.journal.path,"bot-5"))
        p=self.view(pid,replace(self.policy,generation=9))
        self.assertEqual(p["objectives"][0]["id"],oid)
        self.assertEqual(p["direction"],"Improve reliability")
        self.assertIsNone(self.missions.latest(self.policy))
        self.assertEqual(self.journal.read(),[])

    def test_p02_replay_is_idempotent_and_conflict_denied(self):
        pid=self.register()
        self.assertEqual(self.register(),pid)
        oid=self.objective(pid)
        self.assertEqual(self.objective(pid),oid)
        with self.assertRaisesRegex(ValueError,"source_conflict"):
            self.k.objective(pid,"Different",["Test"],**self.args(2))
        with self.assertRaisesRegex(ValueError,"project_exists"):
            self.k.register("demo","Another","Direction",**self.args(3))
        self.assertEqual(self.view(pid)["objective_count"],1)

    def test_p03_explicit_link_keeps_grant_and_reads_real_mission_status(self):
        pid=self.register()
        oid=self.objective(pid)
        m=self.mission()
        self.assertEqual(self.view(pid)["objectives"][0]["mission_count"],0)
        self.k.link(oid,m["mission_id"],**self.args(3))
        self.assertEqual(self.missions.latest(self.policy),m)
        self.now=m["expires_at"]
        self.assertEqual(self.missions.latest(self.policy)["status"],"expired")
        new=self.mission(21)
        self.k.link(oid,new["mission_id"],**self.args(4))
        links=self.view(pid)["objectives"][0]["missions"]
        self.assertEqual({x["mission_id"]:x["stored_status"] for x in links},
                         {m["mission_id"]:"expired",new["mission_id"]:"active"})

    def test_p04_owner_chat_scope_and_agent_isolation(self):
        pid=self.register()
        oid=self.objective(pid)
        with self.assertRaises(ValueError):
            self.view(pid,owner=11)
        with self.assertRaises(ValueError):
            self.view(pid,replace(self.policy,chat_id=-999))
        changed=replace(self.policy,projects={"demo":"owner/renamed"})
        self.assertFalse(self.view(pid,changed)["scope_current"])
        with self.assertRaises(ValueError):
            self.k.objective(pid,"New",["Test"],**self.args(5,policy=changed))
        m=self.mission(owner=11)
        with self.assertRaises(ValueError):
            self.k.link(oid,m["mission_id"],**self.args(6))
        other=EventJournal(self.root/"other.db","bot-6")
        MissionStore(other)
        self.assertEqual(ProjectKernel(other).list(owner=10,policy=self.policy)["total"],0)

    def test_p05_cross_repo_and_rebinding_denied(self):
        pid=self.register()
        oid=self.objective(pid)
        other=self.mission(request=replace(self.req,project="other"))
        with self.assertRaisesRegex(ValueError,"mission_scope_mismatch"):
            self.k.link(oid,other["mission_id"],**self.args(3))
        self.missions.revoke(other["mission_id"],owner_user_id=10,policy=self.policy)
        m=self.mission(21)
        self.k.link(oid,m["mission_id"],**self.args(4))
        oid2=self.objective(pid,5)
        with self.assertRaisesRegex(ValueError,"mission_already_linked"):
            self.k.link(oid2,m["mission_id"],**self.args(6))
        self.assertEqual(self.k.link(oid,m["mission_id"],**self.args(4)),m["mission_id"])

    def test_p06_failure_rolls_back_source_and_metadata(self):
        pid=self.register()
        with self.assertRaises(ValueError):
            self.k.objective("f"*32,"New",["Test"],**self.args(2))
        self.objective(pid)
        self.assertEqual(self.view(pid)["objective_count"],1)

    def host(self):
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},mission_allowed_user_ids={10})
        h.control=ControlState(self.root/"control.json")
        h.project_kernel=self.k
        h._mission_policy=lambda generation:replace(self.policy,generation=generation,owners=frozenset({10}))
        h.api=Mock()
        h.client=Mock()
        h.work=Mock()
        return h

    def test_p07_host_commands_authority_pause_and_no_execution(self):
        h=self.host()
        message=dict(chat=dict(id=-123,type="supergroup"),message_id=1,
                     text="/project@RagnaBot register demo | Parser | Reliability",
                     **{"from":dict(id=10,is_bot=False)})
        for extra in (dict(quote={}),{"from":dict(id=11,is_bot=False)},
                      {"from":dict(id=10,is_bot=True)}):
            self.assertTrue(h._handle_project_command({**message,**extra}))
        h.api.call.assert_not_called()
        h.control.stop()
        self.assertTrue(h._handle_project_command(message))
        self.assertEqual(self.k.list(owner=10,policy=self.policy)["total"],0)
        h.control.resume()
        self.assertTrue(h._handle_project_command(message,expected_generation=0))
        self.assertEqual(self.k.list(owner=10,policy=self.policy)["total"],0)
        self.assertTrue(h._handle_project_command(message))
        self.assertEqual(self.k.list(owner=10,policy=self.policy)["total"],1)
        h.control.stop()
        self.assertTrue(h._handle_project_command({**message,"text":"/project@RagnaBot list"}))
        self.assertIn("Projects · 1/1",h.api.call.call_args.args[1]["text"])
        h.client.send.assert_not_called()
        h.work.start.assert_not_called()
        self.assertIsNone(self.missions.latest(self.policy))
