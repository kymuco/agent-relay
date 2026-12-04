"""NA-09.7a independent replicas and authenticated observation seam."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from contextlib import closing
import uuid

from agent_events import EventJournal
from agent_control import ControlState
from agent_relay import AgentRelay
from mission_state import MissionStore,MissionPolicy
from project_kernel import ProjectKernel
from collaboration_natural import NaturalStore
from collaboration_commitment_negotiation import render_message
from project_shared_direction import SharedDirection,SCHEMA,vote


class DirectionTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.accounts={"ragna":101,"yuki":202}
        self.p=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0)
        self.m=dict(schema=SCHEMA,id="a"*32,revision=1,previous_sha256=None,
            repository="owner/repo",repository_id=55,number=7,participants=self.accounts,
            direction="Implement independently, coordinate by evidence",criteria=["Agreed interface"])
        self.a,self.pid,self.k=self.replica("ragna",10)
        self.b,self.pid2,self.k2=self.replica("yuki",11)

    def replica(self,agent,owner):
        j=EventJournal(self.root/(agent+".db"),"bot-"+str(owner))
        MissionStore(j)
        k=ProjectKernel(j,clock=lambda:1000)
        p=k.register("demo",agent,"Local baseline",owner=owner,policy=self.p,message_id=1)
        store=NaturalStore(self.root/(agent+"-natural.db"),agent,self.accounts,["owner/repo"])
        with closing(store.connect()) as db,db:
            db.execute("INSERT INTO natural_repos VALUES (?,?)",("owner/repo",55))
            db.execute("""INSERT INTO natural_objects(repo,kind,remote_id,number,surface_kind,author_id,created_at)
                VALUES (?,?,?,?,?,?,?)""",("owner/repo","surface",700,7,"issue",101,"2026-12-04T00:00:00Z"))
        return SharedDirection(k,store),p,k

    def prep(self,rep=None,pid=None,owner=10,m=None,msg=2):
        return (rep or self.a).prepare(pid or self.pid,m or self.m,owner=owner,policy=self.p,message_id=msg)

    def observe(self,actor,rep=None,**kw):
        params=dict(author_id=self.accounts[actor],repository="owner/repo",repository_id=55,
            number=7,remote_id=self.accounts[actor]+1000,policy=self.p)
        params.update(kw)
        return (rep or self.a).observe(render_message(vote(self.m,actor),"Accept"),**params)

    def view(self):
        return self.a.show(self.pid,owner=10,policy=self.p)

    def test_d01_preparation_is_not_agreement_and_idempotent(self):
        self.assertEqual(self.prep(),self.m["id"])
        self.assertEqual(self.prep(),self.m["id"])
        self.assertEqual(self.view()["state"],"awaiting_observations")
        self.assertEqual(self.view()["receipts"],[])
        self.assertFalse(self.view()["execution_authorized"])
        self.a.local_vote(self.pid,owner=10,policy=self.p)
        self.assertEqual(self.view()["receipts"],[])

    def test_d02_two_independent_replicas_converge_on_same_manifest(self):
        self.prep()
        self.prep(self.b,self.pid2,11)
        self.observe("ragna")
        self.observe("yuki",self.b)
        self.assertEqual(self.view()["state"],"awaiting_observations")
        self.observe("yuki")
        self.observe("ragna",self.b)
        a=self.view()
        b=self.b.show(self.pid2,owner=11,policy=self.p)
        self.assertEqual(a["state"],"agreed_observed")
        self.assertEqual(a["manifest_sha256"],b["manifest_sha256"])
        self.assertEqual(a["receipts"],b["receipts"])
        self.assertFalse(a["transport_connected"])

    def test_d03_wrong_author_route_repo_and_hash_rejected(self):
        self.prep()
        for kw in (dict(author_id=101),dict(number=8),dict(repository_id=56),dict(repository="other/repo")):
            with self.assertRaises(ValueError):
                self.observe("yuki",**kw)
        other={**self.m,"direction":"Different"}
        with self.assertRaises(ValueError):
            self.a.observe(render_message(vote(other,"yuki"),"Accept"),author_id=202,
                repository="owner/repo",repository_id=55,number=7,remote_id=1202,policy=self.p)
        self.assertEqual(self.view()["receipts"],[])

    def test_d04_replay_conflict_and_restart(self):
        self.prep()
        self.assertTrue(self.observe("ragna"))
        self.a=SharedDirection(self.k,self.a.store)
        self.assertFalse(self.observe("ragna"))
        with self.assertRaises(ValueError):
            self.observe("ragna",remote_id=2222)
        self.observe("yuki")
        self.assertEqual(self.view()["state"],"agreed_observed")

    def test_d05_scope_generation_and_unprepared_replica(self):
        self.prep()
        with self.assertRaises(ValueError):
            self.observe("yuki",self.b)
        with self.assertRaises(ValueError):
            self.observe("yuki",policy=replace(self.p,generation=1))
        with self.assertRaises(ValueError):
            self.a.show(self.pid,owner=11,policy=self.p)
        self.assertFalse(self.a.show(self.pid,owner=10,policy=replace(self.p,generation=1))["local_scope_current"])
        self.assertEqual(self.view()["receipts"],[])

    def test_d06_no_unilateral_replacement_or_unpinned_route(self):
        with self.assertRaises(ValueError):
            self.prep(m={**self.m,"number":8})
        with self.assertRaises(ValueError):
            self.prep(m={**self.m,"participants":{"ragna":101,"yuki":303}})
        self.prep()
        with self.assertRaises(ValueError):
            self.prep(m={**self.m,"direction":"Different"},msg=3)
        with self.assertRaises(ValueError):
            self.prep(m={**self.m,"revision":2},msg=3)
        self.assertEqual(self.view()["manifest"],self.m)

    def test_d07_host_prepare_guarded_and_read_only_no_dispatch(self):
        import json
        h=object.__new__(AgentRelay)
        h.bot_username="RagnaBot"
        h.config=SimpleNamespace(chat_id=-123,allowed_user_ids={10,11},mission_allowed_user_ids={10})
        h.control=ControlState(str(self.root/"control.json"))
        h.project_kernel=self.k
        h.project_shared_direction=self.a
        h._mission_policy=lambda generation:replace(self.p,generation=generation)
        h.api=Mock()
        h.work=Mock()
        h.client=Mock()
        msg=dict(chat=dict(id=-123,type="supergroup"),message_id=2,
            text="/project@RagnaBot direction-prepare "+self.pid+" | "+json.dumps(self.m),
            **{"from":dict(id=10,is_bot=False)})
        h.control.stop()
        h._handle_project_command(msg)
        with self.assertRaises(ValueError):
            self.view()
        h.control.resume()
        h._handle_project_command(msg)
        self.assertIn("awaiting two authenticated observations",h.api.call.call_args.args[1]["text"])
        h.control.stop()
        h._handle_project_command({**msg,"text":"/project@RagnaBot direction-show "+self.pid})
        self.assertIn("awaiting_observations",h.api.call.call_args.args[1]["text"])
        h.work.start.assert_not_called()
        h.client.send.assert_not_called()
