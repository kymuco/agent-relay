"""NA-08.8.2: offline negotiation recovery regression tests."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock
from agent_control import ControlState
from collaboration_state import CollaborationStore
from collaboration_cognition import DialogueStore
from collaboration_shared import start, configure, admit, JoinPolicy, status
from collaboration_dialogue_runtime import run_dialogue_once
from collaboration_capabilities import parse_action
from collaboration_protocol import ProtocolError


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.now = 1000
        self.repo = "example/repo"
        self.thread = self.repo + "#1"
        self.a = CollaborationStore(root/"a.db", "ragna", ["yuki"], [self.repo], threads=[self.thread])
        self.b = CollaborationStore(root/"b.db", "yuki", ["ragna"], [self.repo], threads=[self.thread])
        self.da = DialogueStore(self.a, clock=lambda:self.now)
        self.db = DialogueStore(self.b, clock=lambda:self.now)
        self.control = ControlState(root/"control.json")
        self.policy = JoinPolicy(2,60,12)
        configure(self.da,None,0,{1})
        configure(self.db,self.policy,0,{2})
        self.m = start(self.da,"yuki",self.thread,30,12,"Build two utilities",["Test both"],
                       owner=1,generation=0,message_id=123,work_paths=["a.py","b.py"])
        self.move(self.a,self.b)
        admit(self.db,self.policy,0,{2})
        self.move(self.b,self.a)
        admit(self.da,None,0,{1})
        self.tasks = [dict(agent="ragna",goal="Build A",criteria=["Test A"],paths=["a.py"]),
                      dict(agent="yuki",goal="Build B",criteria=["Test B"],paths=["b.py"])]

    def move(self,a,b):
        event, = a.pending()
        b.receive(event,thread=self.thread,github_created_at=self.now)
        a.mark_sent(event["event_id"])

    def run_turn(self,raw,cid):
        send = Mock(return_value=Mock(text=raw,conversation=Mock(conversation_id=cid)))
        result = run_dialogue_once(self.da,self.control,Mock(),send,generation=0,
            permitted=lambda:self.control.permits(0),owners={1},shared_work_enabled=True)
        return result,send

    def test_exact_parser_reason(self):
        with self.assertRaisesRegex(ProtocolError,"capability_denied"):
            parse_action('{"action":"unknown"}',{"reply":""})
        with self.assertRaisesRegex(ProtocolError,"task_plan_format"):
            parse_action('{"action":"propose_task","text":""}',{"propose_task":""})

    def test_format_recovery_survives_restart_and_publishes_once(self):
        import json
        self.assertTrue(self.run_turn('{"action":"unknown"}',"a1")[0])
        self.assertIn("capability_denied",status(self.da,0)[0][0]["diagnostics"])
        self.assertEqual(self.a.pending(),[])
        self.da = DialogueStore(self.a,clock=lambda:self.now)
        result,send = self.run_turn(json.dumps(dict(action="propose_task",tasks=self.tasks)),"a2")
        self.assertTrue(result)
        self.assertIn("capability_denied",send.call_args.args[0])
        self.assertIsNone(send.call_args.kwargs["conversation"])
        self.assertEqual(self.a.pending()[0]["type"],"shared.plan.proposed")
        self.assertFalse(self.run_turn("bad","a3")[0])
        self.assertEqual(status(self.da,0)[0][0]["used"],2)

    def test_repair_limit_and_no_new_effect(self):
        for i in range(3):
            self.assertTrue(self.run_turn("not json",f"c{i}")[0])
        self.assertFalse(self.run_turn("not json","c3")[0])
        self.assertIn("Recovery: blocked",status(self.da,0)[0][0]["diagnostics"])
        self.assertEqual(status(self.da,0)[0][0]["used"],3)
        self.assertEqual(self.a.pending(),[])

    def test_interrupted_repair_not_replayed(self):
        self.run_turn("bad","a1")
        self.assertIsNotNone(self.da.claim(0,owners={1},shared_work_enabled=True))
        self.da=DialogueStore(self.a,clock=lambda:self.now)
        self.assertFalse(self.run_turn("bad","a2")[0])
        self.assertIn("interrupted",status(self.da,0)[0][0]["diagnostics"])

    def test_actionable_ignore_repaired_and_stop_not_replayed(self):
        self.assertTrue(self.run_turn('{"action":"ignore","text":""}',"a1")[0])
        self.assertTrue(self.run_turn('{"action":"stop","text":""}',"a2")[0])
        self.assertFalse(self.run_turn("bad","a3")[0])

    def test_expiry_blocks_pending_repair(self):
        self.run_turn("bad","a1")
        self.now += 1801
        self.assertFalse(self.run_turn("bad","a2")[0])
        self.assertEqual(self.a.pending(),[])

    def test_duplicate_conversation_identity_not_retried(self):
        self.run_turn("bad","a1")
        self.run_turn("bad","a1")
        self.assertFalse(self.run_turn("bad","a2")[0])
        self.assertIn("identity_failed",status(self.da,0)[0][0]["diagnostics"])

    def test_host_rejected_plan_repaired(self):
        import json
        self.tasks[1]["paths"]=["outside.py"]
        self.assertTrue(self.run_turn(json.dumps(dict(action="propose_task",tasks=self.tasks)),"a1")[0])
        self.assertIn("plan_not_admitted",status(self.da,0)[0][0]["diagnostics"])
        self.tasks[1]["paths"]=["b.py"]
        self.assertTrue(self.run_turn(json.dumps(dict(action="propose_task",tasks=self.tasks)),"a2")[0])
        self.assertEqual(len(self.a.pending()),1)
