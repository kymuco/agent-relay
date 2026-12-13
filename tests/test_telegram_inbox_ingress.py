"""AR4d.2b: real Host and SQLite with controlled external transport."""
from contextlib import closing
from dataclasses import replace
import sqlite3
import time
from unittest import TestCase
from unittest.mock import patch

from agent_relay import AgentRelay, Cursor
from telegram_inbox import Inbox
import test_gateway_route_fence as fixture


class InboxIngressTests(TestCase):
    def setUp(self):
        self.f = fixture.RouteFenceTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.cfg = replace(self.f.cfg, catchup_mode="off", natural_work_enabled=False,
            action_mode="observe", action_observe_read_only_ack=True,
            mission_allowed_user_ids=frozenset({10}), min_interval_seconds=0)
        # A real protected Host with the new explicit switch.
        self.app = self.f.start(replace(self.cfg, telegram_durable_inbox_enabled=True),
                                self.f.factory())
        self.now = int(time.time())

    def update(self, uid=100, mid=7, **extra):
        return {"update_id": uid, "message": {
            "message_id": mid, "date": self.now,
            "chat": {"id": -123, "type": "supergroup", "title": "Fixture"},
            "from": {"id": 10, "is_bot": False, "first_name": "Owner"},
            "text": "@RagnaBot inspect", "entities": [{"type": "mention", "offset": 0,
                                                    "length": 9}], **extra}}

    def test_receipt_precedes_cursor_and_exact_update_is_used(self):
        update = self.update()
        advance = self.app.cursor.advance
        def check(offset):
            self.assertEqual(self.app.telegram_inbox.get(100, owner=10)["state"], "received")
            self.assertIsNone(self.app.telegram_inbox.next_claim(
                through_offset=self.app.cursor.offset, control=self.app.control))
            advance(offset)
        with patch.object(self.app.cursor, "advance", side_effect=check), \
             patch.object(self.app, "_gateway_main_reply", return_value=True) as reply:
            self.assertTrue(self.app._capture_durable_telegram(update))
            self.assertTrue(self.app._drain_durable_telegram())
            reply.assert_called_once_with(update["message"], 0, update_id=100)
            self.assertFalse(self.app._drain_durable_telegram())
        self.assertEqual(Cursor(self.app.config.state_file).offset, 101)
        self.assertEqual(self.app.telegram_inbox.get(100, owner=10)["state"], "handled")

    def test_more_than_32_receipts_drained_without_volatile_queue(self):
        updates = [self.update(100+n, 7+n) for n in range(40)]
        with patch.object(self.app, "_gateway_main_reply", return_value=True) as reply:
            for item in updates:
                self.assertTrue(self.app._capture_durable_telegram(item))
            for _ in updates:
                self.assertTrue(self.app._drain_durable_telegram())
            self.assertFalse(self.app._drain_durable_telegram())
            self.assertEqual([c.kwargs["update_id"] for c in reply.call_args_list],
                             list(range(100,140)))
        self.assertEqual(self.app.cursor.offset, 140)
        self.assertTrue(all(self.app.telegram_inbox.get(n, owner=10)["state"] == "handled"
                            for n in range(100,140)))

    def test_duplicate_and_uncertain_handler_never_resend(self):
        item = self.update()
        with patch.object(self.app, "_gateway_main_reply", return_value=None) as reply:
            self.app._capture_durable_telegram(item)
            self.app._capture_durable_telegram(item)
            self.assertTrue(self.app._drain_durable_telegram())
            self.assertEqual(self.app.telegram_inbox.get(100, owner=10)["state"], "unknown")
            self.app._capture_durable_telegram(item)
            self.assertFalse(self.app._drain_durable_telegram())
            reply.assert_called_once()

    def test_writer_contention_before_handling_defers_without_shutdown(self):
        item=self.update()
        self.assertTrue(self.app._capture_durable_telegram(item))
        generation=self.app.control.generation()
        with patch.object(self.app,"_gateway_main_reply",return_value=True) as reply:
            with closing(sqlite3.connect(self.app.events.path)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                try:
                    self.assertFalse(self.app._drain_durable_telegram())
                    self.assertFalse(self.app.control.paused)
                    self.assertFalse(self.app._shutdown.is_set())
                    reply.assert_not_called()
                finally:
                    lock.rollback()
            self.assertEqual(self.app.control.generation(),generation)
            self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"received")
            self.assertEqual(self.app.cursor.offset,101)
            self.assertTrue(self.app._drain_durable_telegram())
            self.assertFalse(self.app._drain_durable_telegram())
            reply.assert_called_once_with(item["message"],generation,update_id=100)
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"handled")

    def test_stop_after_inbox_contention_does_not_reauthorize(self):
        self.app._capture_durable_telegram(self.update())
        with patch.object(self.app,"_gateway_main_reply") as reply:
            with closing(sqlite3.connect(self.app.events.path)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                try:
                    self.assertFalse(self.app._drain_durable_telegram())
                finally:
                    lock.rollback()
            self.assertTrue(self.app.control.stop())
            self.assertTrue(self.app.control.resume())
            self.assertFalse(self.app._drain_durable_telegram())
            reply.assert_not_called()
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"stale")

    def test_persistent_inbox_contention_remains_fail_closed(self):
        self.app._capture_durable_telegram(self.update())
        with patch.object(self.app,"_gateway_main_reply") as reply:
            with closing(sqlite3.connect(self.app.events.path)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                try:
                    for _ in range(2):
                        self.assertFalse(self.app._drain_durable_telegram())
                        self.assertFalse(self.app.control.paused)
                    with self.assertRaises(sqlite3.OperationalError) as caught:
                        self.app._drain_durable_telegram()
                    self.assertEqual(caught.exception.sqlite_errorcode,sqlite3.SQLITE_BUSY)
                finally:
                    lock.rollback()
            reply.assert_not_called()
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._shutdown.is_set())
        self.assertEqual(self.app.cursor.offset,101)
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"received")

    def test_busy_after_handling_never_replays_claimed_input(self):
        self.app._capture_durable_telegram(self.update())
        with closing(sqlite3.connect(self.app.events.path)) as lock:
            def handled(*args,**kwargs):
                self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"claimed")
                lock.execute("BEGIN IMMEDIATE")
                return True
            with patch.object(self.app,"_gateway_main_reply",side_effect=handled) as reply:
                try:
                    with self.assertRaises(sqlite3.OperationalError) as caught:
                        self.app._drain_durable_telegram()
                    self.assertEqual(caught.exception.sqlite_errorcode,sqlite3.SQLITE_BUSY)
                finally:
                    lock.rollback()
                reply.assert_called_once()
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._shutdown.is_set())
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"claimed")
        self.assertTrue(self.app.shutdown())
        other=self.f.start(self.app.config,self.f.factory())
        self.assertEqual(other.telegram_inbox.get(100,owner=10)["state"],"unknown")
        with patch.object(other,"_gateway_main_reply") as reply:
            self.assertFalse(other._drain_durable_telegram())
            reply.assert_not_called()

    def test_disk_failure_preserves_cursor_and_fences_new_work(self):
        with patch.object(self.app.telegram_inbox, "receive", side_effect=OSError("disk")), \
             patch.object(self.app, "_gateway_main_reply") as reply:
            with self.assertRaises(OSError):
                self.app._capture_durable_telegram(self.update())
            self.assertEqual(self.app.cursor.offset, 0)
            self.assertTrue(self.app.control.paused)
            self.assertTrue(self.app._shutdown.is_set())
            self.assertFalse(self.app._run_permitted(0))
            reply.assert_not_called()

    def test_full_store_fences_admission_before_later_control(self):
        self.app.telegram_inbox = Inbox(self.app.events, bot_id=5,
            bot_username="RagnaBot", chat_id=-123, owners=frozenset({10}), capacity=1)
        self.app._capture_durable_telegram(self.update())
        with self.assertRaises(OverflowError):
            self.app._capture_durable_telegram(self.update(101,8))
        self.assertEqual(self.app.cursor.offset, 101)
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._shutdown.is_set())
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"], "received")
        self.assertIsNone(self.app.telegram_inbox.get(101,owner=10))
        self.assertFalse(self.app._run_permitted(0))

    def test_stop_resume_does_not_reauthorize_saved_message(self):
        self.app._capture_durable_telegram(self.update())
        self.app.process_update(self.update(101,8,text="/stop@RagnaBot"))
        self.app.process_update(self.update(102,9,text="/resume@RagnaBot"))
        with patch.object(self.app, "_gateway_main_reply") as reply:
            self.assertFalse(self.app._drain_durable_telegram())
            reply.assert_not_called()
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"stale")

    def test_historical_backlog_is_captured_but_not_dispatched(self):
        self.f.api.call.side_effect = [[self.update()], []]
        with patch.object(self.app, "_gateway_main_reply") as reply:
            self.assertEqual(self.app._drain_startup_backlog(self.now), [])
            self.assertEqual(self.app.cursor.offset,101)
            self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"received")
            self.assertFalse(self.app._drain_durable_telegram())
            reply.assert_not_called()

    def test_restart_retains_receipt_without_dispatch(self):
        self.app._capture_durable_telegram(self.update())
        self.assertTrue(self.app.shutdown())
        other=self.f.start(self.app.config,self.f.factory())
        with patch.object(other,"_gateway_main_reply") as reply:
            self.assertEqual(other.telegram_inbox.get(100,owner=10)["state"],"received")
            self.assertFalse(other._drain_durable_telegram())
            reply.assert_not_called()

    def test_scope_rejection_does_not_change_legacy_cursor(self):
        for item in (self.update(**{"from":{"id":11,"is_bot":False}}),
                     self.update(text="/stop@RagnaBot"),
                     self.update(reply_to_message={}), self.update(text="@OtherBot hi")):
            self.assertFalse(self.app._capture_durable_telegram(item))
        self.assertEqual(self.app.cursor.offset,0)
        self.assertIsNone(self.app.telegram_inbox.get(100,owner=10))

    def test_poll_loop_routes_through_durable_capture(self):
        from threading import Event
        arrived=Event()
        item=self.update()
        def api_call(method,*args,**kwargs):
            if method=="getWebhookInfo":
                return {"url":""}
            if method=="getUpdates":
                return next_page()
            return {"message_id":777}
        pages=iter([[],[item]])
        def next_page():
            try:
                return next(pages)
            except StopIteration:
                if not arrived.wait(4):
                    raise KeyboardInterrupt()
                raise KeyboardInterrupt()
        def observed(message,generation,*,update_id):
            self.assertEqual(message,item["message"])
            arrived.set()
            return True
        self.f.api.call.side_effect=api_call
        with patch.object(self.app,"_gateway_main_reply",side_effect=observed) as reply:
            self.app.serve()
        self.assertTrue(arrived.is_set())
        reply.assert_called_once()
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"handled")
