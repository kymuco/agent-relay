"""AR4d.3b: protected Host, real stores, simulated model and Telegram."""
from contextlib import closing
from dataclasses import replace
import sqlite3
from threading import Event
import time
from unittest import TestCase
from unittest.mock import patch

from gateway_cognition import GatewayCognition
import test_gateway_route_fence as fixture


class OutboxEgressTests(TestCase):
    def setUp(self):
        self.f = fixture.RouteFenceTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.cfg = replace(self.f.cfg, catchup_mode="off",
            natural_work_enabled=False, action_mode="observe",
            action_observe_read_only_ack=True, mission_allowed_user_ids=frozenset({10}),
            min_interval_seconds=0, telegram_durable_inbox_enabled=True,
            telegram_durable_outbox_enabled=True)
        self.app = self.start()
        self.now = int(time.time())

    def start(self):
        self.f.api.call.side_effect = None
        self.f.api.call.return_value = {"id":5,"username":"RagnaBot"}
        app = self.f.start(self.cfg,self.f.factory())
        app._gateway_cognition = object.__new__(GatewayCognition)
        self.f.api.reset_mock()
        return app

    def update(self,uid=100,mid=7, text="@RagnaBot inspect"):
        return {"update_id":uid,"message":{"message_id":mid,"date":self.now,
            "chat":{"id":-123,"type":"supergroup"},
            "from":{"id":10,"is_bot":False},"text":text}}

    def ack(self,text="Saved answer",mid=700):
        return {"message_id":mid,"chat":{"id":-123,"type":"supergroup"},
                "from":{"id":5,"is_bot":True},"text":text}

    def generate(self,uid=100,mid=7):
        with patch.object(GatewayCognition,"main_text",return_value="Saved answer") as model:
            self.assertTrue(self.app._capture_durable_telegram(self.update(uid,mid)))
            self.assertTrue(self.app._drain_durable_telegram())
            model.assert_called_once()
        self.assertEqual(self.app.telegram_outbox.get(uid,owner=10)["state"],"queued")
        self.assertEqual(self.app.telegram_inbox.get(uid,owner=10)["state"],"handled")
        self.f.api.call.assert_not_called()

    def test_save_before_send_and_ack_without_model_replay(self):
        self.generate()
        def send(method,payload,**kw):
            self.assertEqual(method,"sendMessage")
            self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"claimed")
            self.assertEqual(payload["text"],"Saved answer")
            self.assertEqual(payload["reply_parameters"]["message_id"],7)
            return self.ack()
        self.f.api.call.side_effect=send
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertTrue(self.app._drain_durable_outbox())
            self.assertFalse(self.app._drain_durable_outbox())
            model.assert_not_called()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"delivered")

    def test_writer_contention_before_send_defers_without_shutdown(self):
        self.generate()
        self.f.api.call.return_value=self.ack()
        generation=self.app.control.generation()
        # Another connection holds the write reservation. This is a real
        # SQLite BUSY at or before the durable claim, not an invented error.
        with closing(sqlite3.connect(self.app.events.path)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            try:
                self.assertFalse(self.app._drain_durable_outbox())
                self.assertFalse(self.app.control.paused)
                self.assertFalse(self.app._shutdown.is_set())
                self.f.api.call.assert_not_called()
            finally:
                lock.rollback()
        self.assertEqual(self.app.control.generation(),generation)
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"queued")
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertTrue(self.app._drain_durable_outbox())
            self.assertFalse(self.app._drain_durable_outbox())
            model.assert_not_called()
        self.f.api.call.assert_called_once()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"delivered")

    def test_stop_after_contention_never_sends_old_generation(self):
        self.generate()
        with closing(sqlite3.connect(self.app.events.path)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            try:
                self.assertFalse(self.app._drain_durable_outbox())
            finally:
                lock.rollback()
        self.assertTrue(self.app.control.stop())
        self.assertTrue(self.app.control.resume())
        self.assertFalse(self.app._drain_durable_outbox())
        self.f.api.call.assert_not_called()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"stale")

    def test_persistent_writer_contention_keeps_bounded_fail_closed_behavior(self):
        self.generate()
        with closing(sqlite3.connect(self.app.events.path)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            try:
                for _ in range(2):
                    self.assertFalse(self.app._drain_durable_outbox())
                    self.assertFalse(self.app.control.paused)
                # A third consecutive BUSY must still fail closed, not leave
                # a permanently broken storage lane silently healthy.
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    self.app._drain_durable_outbox()
                self.assertEqual(caught.exception.sqlite_errorcode,sqlite3.SQLITE_BUSY)
            finally:
                lock.rollback()
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._shutdown.is_set())
        self.f.api.call.assert_not_called()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"queued")

    def test_busy_after_send_is_not_a_retryable_delivery(self):
        self.generate()
        with closing(sqlite3.connect(self.app.events.path)) as lock:
            def send(method,payload,**kwargs):
                self.assertEqual(method,"sendMessage")
                self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"claimed")
                lock.execute("BEGIN IMMEDIATE")
                return self.ack()
            self.f.api.call.side_effect=send
            try:
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    self.app._drain_durable_outbox()
                self.assertEqual(caught.exception.sqlite_errorcode,sqlite3.SQLITE_BUSY)
            finally:
                lock.rollback()
        self.f.api.call.assert_called_once()
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._shutdown.is_set())
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"claimed")
        self.assertTrue(self.app.shutdown())
        self.app=self.start()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"unknown")
        self.assertFalse(self.app._drain_durable_outbox())
        self.f.api.call.assert_not_called()

    def test_timeout_preserves_answer_and_never_retries(self):
        self.generate()
        self.f.api.call.side_effect=TimeoutError("private fixture")
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertTrue(self.app._drain_durable_outbox())
            self.assertFalse(self.app._drain_durable_outbox())
            model.assert_not_called()
        self.f.api.call.assert_called_once()
        row=self.app.telegram_outbox.get(100,owner=10)
        self.assertEqual((row["state"],row["text"]),("unknown","Saved answer"))

    def test_delivery_error_diagnostics_preserve_unknown_without_leaking_reason(self):
        import socket
        from urllib.error import URLError
        self.generate()
        self.f.api.call.side_effect=URLError(socket.gaierror(-2,"private-token"))
        with patch.object(GatewayCognition,"main_text") as model, \
             self.assertLogs("agentrelay",level="WARNING") as logs:
            self.assertTrue(self.app._drain_durable_outbox())
            self.assertFalse(self.app._drain_durable_outbox())
            model.assert_not_called()
        self.assertIn("reason=dns", " ".join(logs.output))
        self.assertNotIn("private-token", " ".join(logs.output))
        self.f.api.call.assert_called_once()
        row=self.app.telegram_outbox.get(100,owner=10)
        self.assertEqual((row["state"],row["text"]),("unknown","Saved answer"))

    def test_delivery_error_labels_are_diagnostic_only(self):
        import socket
        import ssl
        from urllib.error import URLError, HTTPError
        from agent_relay import telegram_delivery_error_kind
        cases = (
            (URLError(socket.gaierror(-2,"secret")), "dns"),
            (URLError(ConnectionRefusedError("secret")), "connection_refused"),
            (URLError(ConnectionResetError("secret")), "connection_reset"),
            (URLError(TimeoutError("secret")), "timeout"),
            (URLError(ssl.SSLCertVerificationError("secret")), "tls_certificate"),
            (URLError(ssl.SSLError("secret")), "tls"),
            (URLError("secret"), "url_other"),
            (HTTPError("https://example.invalid/secret",429,"secret",{},None), "http_429"),
            (TimeoutError("secret"), "timeout"),
            (ValueError("secret"), "other"),
        )
        for exc, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(telegram_delivery_error_kind(exc),expected)

    def test_restart_drains_queued_answer_without_model(self):
        self.generate()
        self.assertTrue(self.app.shutdown())
        self.app=self.start()
        self.f.api.call.return_value=self.ack()
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertTrue(self.app._drain_durable_outbox())
            self.assertFalse(self.app._drain_durable_telegram())
            model.assert_not_called()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"delivered")

    def test_stop_resume_prevents_old_delivery(self):
        self.generate()
        self.app.process_update(self.update(101,8,"/stop@RagnaBot"))
        self.app.process_update(self.update(102,9,"/resume@RagnaBot"))
        self.f.api.reset_mock()
        self.assertFalse(self.app._drain_durable_outbox())
        self.f.api.call.assert_not_called()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"stale")

    def test_store_failure_fences_without_direct_send_fallback(self):
        self.app._capture_durable_telegram(self.update())
        with patch.object(GatewayCognition,"main_text",return_value="Saved answer"), \
             patch.object(self.app.telegram_outbox,"enqueue",side_effect=OSError("disk")):
            self.assertTrue(self.app._drain_durable_telegram())
        self.assertTrue(self.app.control.paused)
        self.assertTrue(self.app._shutdown.is_set())
        self.f.api.call.assert_not_called()
        self.assertEqual(self.app.telegram_inbox.get(100,owner=10)["state"],"unknown")

    def test_full_outbox_blocks_next_model_before_claim(self):
        self.generate()
        self.app.telegram_outbox.capacity=1
        self.app._capture_durable_telegram(self.update(101,8))
        with patch.object(GatewayCognition,"main_text") as model:
            self.assertFalse(self.app._drain_durable_telegram())
            model.assert_not_called()
        self.assertEqual(self.app.telegram_inbox.get(101,owner=10)["state"],"received")
        self.f.api.call.assert_not_called()

    def test_stop_during_model_does_not_enqueue(self):
        self.app._capture_durable_telegram(self.update())
        def stopped(**kwargs):
            self.app.control.stop()
            return "Saved answer"
        with patch.object(GatewayCognition,"main_text",side_effect=stopped):
            self.assertTrue(self.app._drain_durable_telegram())
        self.assertIsNone(self.app.telegram_outbox.get(100,owner=10))
        self.f.api.call.assert_not_called()

    def test_startup_stop_is_processed_before_recovered_delivery(self):
        self.generate()
        self.assertTrue(self.app.shutdown())
        self.app=self.start()
        stop=self.update(101,8,"/stop@RagnaBot")
        pages=iter([[stop],[]])
        def api(method,*args,**kwargs):
            if method=="getWebhookInfo":
                return {"url":""}
            if method=="getUpdates":
                try:
                    return next(pages)
                except StopIteration:
                    raise KeyboardInterrupt()
            self.fail("Unexpected send before startup control")
        self.f.api.call.side_effect=api
        with patch.object(GatewayCognition,"main_text") as model:
            self.app.serve()
            model.assert_not_called()
        self.assertTrue(self.app.control.paused)
        self.assertNotEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"delivered")

    def test_restart_with_interrupted_claim_never_posts_again(self):
        self.generate()
        self.assertIsNotNone(self.app.telegram_outbox.claim(100,owner=10,control=self.app.control))
        self.assertTrue(self.app.shutdown())
        self.app=self.start()
        self.assertFalse(self.app._drain_durable_outbox())
        self.f.api.call.assert_not_called()
        self.assertEqual(self.app.telegram_outbox.get(100,owner=10)["state"],"unknown")

    def test_outbox_requires_durable_inbox(self):
        self.assertTrue(self.app.shutdown())
        with self.assertRaisesRegex(ValueError,"[Oo]utbox"):
            self.f.start(replace(self.cfg,telegram_durable_inbox_enabled=False),self.f.factory())
