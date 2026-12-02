"""Goal-start triggers and native capability reservation without real network."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from agent_control import ControlState
from collaboration_state import CollaborationStore
from collaboration_cognition import DialogueStore
from collaboration_dialogue_runtime import dialogue_command,run_dialogue_once
from collaboration_initiative import claim_launch,launch_result,observe_local_missions
from collaboration_capabilities import parse_action,available
from collaboration_protocol import ProtocolError,message


class InitiativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.repo="example/repo"
        self.thread=self.repo+"#42"
        self.store=CollaborationStore(root/"state.db","ragna",["yuki"],[self.repo],threads=[self.thread])
        self.now=1000
        self.d=DialogueStore(self.store,clock=lambda:self.now)
        self.control=ControlState(root/"control.json")

    def start(self,work=False):
        if work:
            arg=f"yuki {self.thread} 10 4 demo 8 2 2 | Build component | Tests pass"
            verb="start-work"
        else:
            arg=f"yuki {self.thread} 10 4 | Discuss architecture"
            verb="start"
        dialogue_command(self.d,verb,arg,owner=1,generation=0,message_id=123,work_policy=lambda *args:None)

    def run_once(self,text,*,enabled=False,cid="fresh"):
        send=Mock(return_value=Mock(text=text,conversation=Mock(conversation_id=cid)))
        ran=run_dialogue_once(self.d,self.control,Mock(),send,generation=0,
            permitted=lambda:self.control.permits(0),development_enabled=enabled,owners={1})
        return ran,send

    def test_goal_initiates_without_peer_and_no_replay(self):
        self.start()
        ran,send=self.run_once('{"action":"reply","text":"Let us discuss"}')
        self.assertTrue(ran)
        self.assertIn("goal_started",send.call_args.args[0])
        self.assertEqual(self.store.pending()[0]["payload"]["text"],"Let us discuss")
        self.d=DialogueStore(self.store,clock=lambda:self.now)
        self.assertFalse(self.run_once('{"action":"ignore","text":""}')[0])
        with self.assertRaises(ProtocolError):
            self.start()

    def test_develop_not_available_on_discussion(self):
        self.start()
        ran,_=self.run_once('{"action":"develop","text":""}',enabled=True)
        self.assertTrue(ran)
        self.assertIsNone(claim_launch(self.d,0,{1}))
        self.assertEqual(self.store.pending(),[])

    def test_development_reserves_once_and_terminal_wakes(self):
        self.start(work=True)
        self.assertTrue(self.run_once('{"action":"develop","text":""}',enabled=True)[0])
        claim=claim_launch(self.d,0,{1})
        self.assertEqual(claim["message_id"],123)
        self.assertEqual(claim["goal"],"Build component")
        self.assertEqual(claim["work"]["criteria"],["Tests pass"])
        self.assertIsNone(claim_launch(self.d,0,{1}))
        # Simulate process loss after creation, before linkage.
        self.d=DialogueStore(self.store,clock=lambda:self.now)
        self.assertIsNone(claim_launch(self.d,0,{1}))
        mission=dict(mission_id="a"*32,owner_user_id=1,message_id=123,goal="Build component",
                     project="demo",repository=self.repo,criteria=["Tests pass"],status="completed",
                     integration={"head_sha":"b"*40},completion={"digest":"c"*64})
        observe_local_missions(self.d,lambda msg:mission)
        ran,send=self.run_once('{"action":"reply","text":"Local mission completed"}',enabled=True,cid="fresh2")
        self.assertTrue(ran)
        self.assertIn("local_mission_terminal",send.call_args.args[0])
        self.assertIn("b"*40,send.call_args.args[0])
        self.assertIsNone(claim_launch(self.d,0,{1}))
        self.assertFalse(self.run_once('{"action":"ignore","text":""}')[0])

    def test_propose_exact_sha_without_execution(self):
        self.start()
        self.run_once('{"action":"propose_review","commit_sha":"'+"a"*40+'","goal":"Review","criteria":["Correctness"]}')
        event=self.store.pending()[0]
        self.assertEqual(event["type"],"commitment.proposed")
        self.assertEqual(event["payload"]["mode"],"read_only_review")
        self.assertIsNone(claim_launch(self.d,0,{1}))

    def test_expired_or_removed_owner_no_launch(self):
        self.start(work=True)
        self.run_once('{"action":"develop","text":""}',enabled=True)
        self.now+=601
        self.assertIsNone(claim_launch(self.d,0,{1}))
        self.assertFalse(self.run_once('{"action":"reply","text":"late"}')[0])
