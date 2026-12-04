"""NA-09.2 durable capture, replay, and no execution."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch
import sqlite3

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay,Cursor
from mission_state import MissionPolicy,MissionStore
from project_kernel import ProjectKernel
from project_intent import IntentInbox,command


class IntentTests(TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.journal=EventJournal(self.root/"events.db","bot-5")
        self.missions=MissionStore(self.journal)
        self.k=ProjectKernel(self.journal)
        self.policy=MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0)
        self.pid=self.k.register("demo","Demo","Original",owner=10,policy=self.policy,message_id=1)
        self.i=IntentInbox(self.k)

    def src(self,msg=2,update=100,raw="/intent@RagnaBot demo |  New idea\n",owner=10,policy=None):
        return dict(raw=raw,owner=owner,policy=self.policy if policy is None else policy,
            message_id=msg,update_id=update)

    def receive(self,**kw):
        return self.i.receive("demo","  New idea\n",**self.src(**kw))

    def test_i01_reopen_and_replay_exact_source(self):
        iid=self.receive()
        self.i=IntentInbox(ProjectKernel(EventJournal(self.journal.path,"bot-5")))
        self.assertEqual(self.receive(),iid)
        v=self.i.show(iid,owner=10,policy=replace(self.policy,generation=8))
        self.assertEqual(v["raw"],self.src()["raw"])
        self.assertEqual(v["body"],"  New idea\n")
        self.assertEqual(v["state"],"received")
        self.assertFalse(v["applied"])
        self.assertEqual(self.i.list("demo",owner=10,policy=self.policy)["total"],1)

    def test_i02_collisions_and_owner_scope(self):
        iid=self.receive()
        for kw in (dict(raw="different"),dict(update=101),dict(msg=3)):
            with self.assertRaises(ValueError):
                self.receive(**kw)
        with self.assertRaises(ValueError):
            self.i.show(iid,owner=11,policy=self.policy)
        with self.assertRaises(ValueError):
            self.receive(msg=3,update=101,policy=replace(self.policy,projects={"demo":"other/repo"}))
        self.assertIsNotNone(self.receive(msg=3,update=101))

    def test_i03_interpretation_is_distinct_and_immutable(self):
        iid=self.receive()
        kw=self.src(msg=3,update=101,raw="/intent classify "+iid+" direction | Mobile first")
        self.assertEqual(self.i.classify(iid,"direction","Mobile first",**kw),iid)
        self.assertEqual(self.i.classify(iid,"direction","Mobile first",**kw),iid)
        with self.assertRaises(ValueError):
            self.i.classify(iid,"idea","Change",**self.src(msg=4,update=102,raw="other"))
        v=self.i.show(iid,owner=10,policy=self.policy)
        self.assertEqual(v["state"],"classified")
        self.assertEqual(v["interpretation"]["kind"],"direction")
        self.assertFalse(v["applied"])
        self.assertEqual(self.k.show(self.pid,owner=10,policy=self.policy)["direction"],"Original")
        self.assertIsNone(self.missions.latest(self.policy))

    def host(self):
        h=object.__new__(AgentRelay)
        h.config=SimpleNamespace(project_intent_enabled=True,chat_id=-123,
            allowed_user_ids={10,11},mission_allowed_user_ids={10},catchup_max_messages=5,
            catchup_max_age_minutes=60)
        h.bot_username="RagnaBot"
        h.bot_id=5
        h.project_intents=self.i
        h.cursor=Cursor(str(self.root/"cursor.json"))
        h.control=ControlState(str(self.root/"control.json"))
        h._mission_policy=lambda:replace(self.policy,generation=h.control.generation(),owners=frozenset({10}))
        h.api=Mock()
        h.client=Mock()
        h.work=Mock()
        return h

    def event(self,**extra):
        msg=dict(chat=dict(id=-123,type="supergroup"),message_id=2,date=1,
            text=self.src()["raw"],**{"from":dict(id=10,is_bot=False)})
        return dict(update_id=100,message={**msg,**extra})

    def test_i04_commit_precedes_cursor_and_ack_even_paused(self):
        h=self.host()
        h.control.stop()
        old=h.cursor.advance
        def advance(offset):
            self.assertEqual(self.i.list("demo",owner=10,policy=self.policy)["total"],1)
            h.api.call.assert_not_called()
            old(offset)
        with patch.object(h.cursor,"advance",side_effect=advance):
            h.process_update(self.event())
        self.assertEqual(h.cursor.offset,101)
        self.assertIn("not interpreted or applied",h.api.call.call_args.args[1]["text"])
        h.client.send.assert_not_called()
        h.work.start.assert_not_called()

    def test_i05_storage_failure_does_not_advance_or_ack(self):
        h=self.host()
        with patch.object(self.i,"receive",side_effect=sqlite3.OperationalError("busy")):
            with self.assertRaises(sqlite3.OperationalError):
                h.process_update(self.event())
        self.assertEqual(h.cursor.offset,0)
        self.assertTrue(h.control.paused)
        h.work.stop.assert_called_once()
        h.api.call.assert_not_called()
        self.assertTrue(h._consume_project_intent(self.event()))
        self.assertEqual(h.cursor.offset,101)

    def test_i06_crash_after_commit_replay_and_ack_failure(self):
        h=self.host()
        with patch.object(h.cursor,"advance",side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                h.process_update(self.event())
        self.assertEqual(h.cursor.offset,0)
        h.api.call.assert_not_called()
        h.api.call.side_effect=OSError("network")
        h.process_update(self.event())
        self.assertEqual(h.cursor.offset,101)
        self.assertEqual(self.i.list("demo",owner=10,policy=self.policy)["total"],1)

    def test_i10_identity_failure_is_not_a_consumed_rejection(self):
        h=self.host()
        with patch.object(self.i,"receive",side_effect=ValueError("Event journal identity mismatch")):
            with self.assertRaises(ValueError):
                h.process_update(self.event())
        self.assertEqual(h.cursor.offset,0)
        self.assertTrue(h.control.paused)
        h.api.call.assert_not_called()

    def test_i11_validation_rejection_does_not_pause(self):
        h=self.host()
        h.process_update(self.event(text="/intent@RagnaBot absent | hello"))
        self.assertEqual(h.cursor.offset,101)
        self.assertFalse(h.control.paused)
        self.assertIn("отклонено",h.api.call.call_args.args[1]["text"])

    def test_i07_startup_historical_intent_not_replayed_as_dialogue(self):
        h=self.host()
        h.api.call.side_effect=[[self.event()],[]]
        h._control_command=Mock(return_value=None)
        fresh=h._drain_startup_backlog(1000)
        self.assertEqual(fresh,[])
        self.assertEqual(h.cursor.offset,101)
        self.assertEqual(h._catchup_history,[])
        self.assertEqual(self.i.list("demo",owner=10,policy=self.policy)["total"],1)
        self.assertEqual([c.args[0] for c in h.api.call.call_args_list],["getUpdates","getUpdates"])

    def test_i08_forwards_peers_other_owner_and_off_switch(self):
        h=self.host()
        for extra in (dict(quote={}),{"from":dict(id=11,is_bot=False)},
                      {"from":dict(id=10,is_bot=True)},dict(chat=dict(id=-999,type="group"))):
            self.assertTrue(h._consume_project_intent(self.event(**extra)))
        self.assertEqual(self.i.list("demo",owner=10,policy=self.policy)["total"],0)
        h.api.call.assert_not_called()
        h.config.project_intent_enabled=False
        self.assertFalse(h._consume_project_intent(self.event()))

    def test_i09_pagination_and_no_unknown_project(self):
        for n in range(12):
            self.receive(msg=2+n,update=100+n)
        v=self.i.list("demo",owner=10,policy=self.policy)
        self.assertEqual((len(v["items"]),v["total"]),(10,12))
        tail=self.i.list("demo",owner=10,policy=self.policy,before=v["next_before"])
        self.assertEqual(len(tail["items"]),2)
        self.assertFalse(set(x["id"] for x in v["items"]) & set(x["id"] for x in tail["items"]))
        with self.assertRaises(ValueError):
            command(self.i,"/intent@RagnaBot absent | hello",owner=10,policy=self.policy,
                message_id=30,update_id=130)
