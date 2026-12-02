"""NA-08.2: durable dialogue reservation and bounded fake cognition."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from agent_control import ControlState
from collaboration_state import CollaborationStore
from collaboration_protocol import message, ProtocolError
from collaboration_cognition import DialogueStore,parse_reply
from collaboration_dialogue_runtime import run_dialogue_once


class DialogueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.repo="example/repo"
        self.thread=self.repo+"#42"
        self.store=CollaborationStore(root/"store.db","ragna",["yuki"],[self.repo],threads=[self.thread])
        self.now=1000
        self.d=DialogueStore(self.store,clock=lambda:self.now)
        self.control=ControlState(root/"control.json")
        self.send=Mock(return_value=Mock(text='{"action":"reply","text":"Agreed."}',
                                        conversation=Mock(conversation_id="fresh")))
        self.client=Mock()

    def start(self,turns=2):
        return self.d.start("yuki",self.thread,1,turns,"Architecture",owner=1,generation=self.control.generation())

    def receive(self,text="peer",stamp=None):
        event=message("yuki","ragna",self.repo,text)
        self.store.receive(event,thread=self.thread,github_created_at=self.now if stamp is None else stamp)
        return event

    def run_once(self):
        generation=self.control.generation()
        return run_dialogue_once(self.d,self.control,self.client,self.send,generation=generation,
                                 permitted=lambda:self.control.permits(generation),forbidden_ids={"main"})

    def test_autonomous_reply_is_durable_and_bounded(self):
        self.start(turns=1)
        e=self.receive()
        self.assertTrue(self.run_once())
        reply,=self.store.pending()
        self.assertEqual(reply["payload"]["text"],"Agreed.")
        self.assertEqual(self.store.event_thread(reply["event_id"]),self.thread)
        self.assertEqual(self.d.status(0)[0]["state"],"exhausted")
        self.assertTrue(self.d.publishable(reply["event_id"],0))
        self.receive("more")
        self.assertFalse(self.run_once())
        self.assertEqual(self.send.call_count,1)
        self.assertIsNone(self.send.call_args.kwargs["conversation"])
        self.assertTrue(self.send.call_args.kwargs["verify_final_text"])
        self.assertIn("Architecture",self.send.call_args.args[0])
        self.assertEqual(self.store.recent(),[])

    def test_history_and_restart_never_replayed(self):
        self.receive("old stored")
        self.start()
        self.receive("old remote",stamp=999)
        self.assertFalse(self.run_once())
        e=self.receive("new")
        self.assertIsNotNone(self.d.claim(0))
        self.d=DialogueStore(self.store,clock=lambda:self.now)
        self.assertFalse(self.run_once())
        self.assertEqual(self.d.status(0)[0]["used"],1)
        self.send.assert_not_called()

    def test_stop_during_model_discards_and_generation_changes(self):
        self.start()
        self.receive()
        def send(*args,**kwargs):
            self.control.stop()
            return Mock(text='{"action":"reply","text":"stale"}',conversation=Mock(conversation_id="fresh"))
        self.send.side_effect=send
        self.assertTrue(self.run_once())
        self.assertEqual(self.store.pending(),[])
        self.control.resume()
        self.receive()
        self.assertFalse(self.run_once())

    def test_close_expiry_suppresses_unsent_reply(self):
        sid=self.start()
        self.receive()
        self.run_once()
        eid=self.store.pending()[0]["event_id"]
        self.assertFalse(self.d.close(sid,2))
        self.assertTrue(self.d.close(sid,1))
        self.assertFalse(self.d.publishable(eid,0))
        self.d.prune(0)
        self.assertEqual(self.store.pending(),[])
        self.start()
        self.receive()
        self.send.return_value.conversation.conversation_id="fresh2"
        self.run_once()
        self.now+=61
        self.d.prune(0)
        self.assertEqual(self.store.pending(),[])

    def test_transport_and_identity_failures_consume_only_one_turn(self):
        self.start()
        self.receive()
        self.send.side_effect=OSError("ambiguous")
        self.assertTrue(self.run_once())
        self.assertFalse(self.run_once())
        self.send.side_effect=None
        self.send.return_value.conversation.conversation_id="main"
        self.receive()
        self.assertTrue(self.run_once())
        self.assertFalse(self.run_once())
        self.assertEqual(self.store.pending(),[])
        self.assertEqual(self.d.status(0)[0]["used"],2)

    def test_response_parser(self):
        self.assertEqual(parse_reply('{"action":"stop","text":""}')["action"],"stop")
        for raw in ('{"action":"execute","text":"x"}','{"action":"reply","text":""}',
                    '{"action":"ignore","text":"x"}','{"action":"reply","text":"x","extra":1}'):
            with self.assertRaises(ProtocolError):
                parse_reply(raw)
