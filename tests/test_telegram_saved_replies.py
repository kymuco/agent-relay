"""Read-only owner DM access to saved text; no model, replay or mutation."""
from dataclasses import replace
from queue import Queue
from unittest import TestCase
from unittest.mock import patch
import sqlite3

from gateway_cognition import GatewayCognition
import test_telegram_outbox_egress as fixture


class SavedRepliesTests(TestCase):
    def setUp(self):
        self.f=fixture.OutboxEgressTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.app=self.f.app
        # Use the actual protected Host on the same profile.
        self.assertTrue(self.app.shutdown())
        self.f.cfg=replace(self.f.cfg,telegram_independent_polling_enabled=True,
                           telegram_private_saved_replies_enabled=True)
        self.app=self.f.app=self.f.start()
        self.f.generate()
        self.f.f.api.call.side_effect=TimeoutError("fixture")
        self.assertTrue(self.app._drain_durable_outbox())
        self.f.f.api.call.side_effect=None
        self.f.f.api.call.reset_mock()

    def dm(self,uid,text,owner=10,**extra):
        return {"update_id":uid,"message":{"message_id":uid,"date":self.f.now,
            "chat":{"id":owner,"type":"private"},
            "from":{"id":owner,"is_bot":False},"text":text,**extra}}

    def dispatch(self,item):
        q=Queue()
        with patch.object(GatewayCognition,"main_text") as model:
            self.app._dispatch_telegram_page([item],q)
            model.assert_not_called()
        self.assertTrue(q.empty())

    def record(self):
        return self.app.telegram_outbox.get(100,owner=10)

    def test_list_then_read_exact_saved_text_no_reexecution(self):
        before=self.record()
        self.dispatch(self.dm(101,"/saved"))
        args=self.f.f.api.call.call_args.args
        self.assertEqual(args[0],"sendMessage")
        self.assertIn("/saved 100",args[1]["text"])
        self.assertNotIn("Saved answer",args[1]["text"])
        self.assertEqual(args[1]["chat_id"],10)
        self.assertTrue(args[1]["protect_content"])
        self.dispatch(self.dm(102,"/saved 100"))
        args=self.f.f.api.call.call_args.args
        self.assertEqual(args[1]["text"],"Saved answer")
        self.assertEqual(args[1]["chat_id"],10)
        self.assertTrue(args[1]["protect_content"])
        self.assertEqual(self.record(),before)
        self.assertEqual(self.app.cursor.offset,103)
        self.assertEqual(self.f.f.api.call.call_count,2)
        self.assertFalse(self.app._drain_durable_outbox())

    def test_private_read_while_paused_never_resumes(self):
        self.app.control.stop()
        gen=self.app.control.generation()
        self.dispatch(self.dm(101,"/saved@RagnaBot 100"))
        self.assertEqual(self.f.f.api.call.call_args.args[1]["text"],"Saved answer")
        self.assertTrue(self.app.control.paused)
        self.assertEqual(self.app.control.generation(),gen)
        self.assertEqual(self.record()["state"],"unknown")

    def test_group_foreign_sender_and_forwarded_command_denied(self):
        for item in (self.dm(101,"/saved 100",owner=11),
                     self.dm(102,"/saved 100",chat={"id":-123,"type":"supergroup"}),
                     self.dm(103,"/saved 100",forward_origin={}),
                     self.dm(104,"/saved 100",**{"from":{"id":10,"is_bot":True}}),
                     self.dm(105,"/saved 100",chat={"id":11,"type":"private"})):
            self.dispatch(item)
        self.f.f.api.call.assert_not_called()

    def test_disabled_consumes_without_disclosure(self):
        self.app.config=replace(self.app.config,telegram_private_saved_replies_enabled=False)
        self.dispatch(self.dm(101,"/saved 100"))
        self.f.f.api.call.assert_not_called()

    def test_tampered_text_is_not_returned(self):
        with self.app.telegram_inbox._tx(write=True) as db:
            db.execute("UPDATE telegram_outbox_v1 SET text='tampered' WHERE update_id=100")
        self.dispatch(self.dm(101,"/saved 100"))
        self.assertNotIn("tampered",self.f.f.api.call.call_args.args[1]["text"])
        self.assertEqual(self.record()["state"],"unknown")

    def test_failed_private_delivery_does_not_retry_or_change_original(self):
        before=self.record()
        self.f.f.api.call.side_effect=TimeoutError("secret fixture")
        with self.assertLogs("agentrelay",level="WARNING") as logs:
            self.dispatch(self.dm(101,"/saved 100"))
            self.dispatch(self.dm(101,"/saved 100"))
        self.f.f.api.call.assert_called_once()
        self.assertNotIn("secret fixture"," ".join(logs.output))
        self.assertEqual(self.record(),before)
        self.assertFalse(self.app._drain_durable_outbox())
