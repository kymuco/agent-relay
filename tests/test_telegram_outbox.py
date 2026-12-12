"""AR4d.3a: durable text delivery record, no external calls."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from agent_control import ControlState
from agent_events import EventJournal
from telegram_inbox import Inbox


class OutboxTests(TestCase):
    def setUp(self):
        from telegram_outbox import Outbox
        self.Outbox = Outbox
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.now = 20000
        self.journal = EventJournal(self.root / "events.db", "bot-5")
        self.control = ControlState(str(self.root / "control.json"))
        self.inbox = self.open_inbox()
        self.store = self.open()

    def open_inbox(self, owners=frozenset({10, 11})):
        return Inbox(self.journal, bot_id=5, bot_username="MyBot",
                     chat_id=-123, owners=owners, clock=lambda: self.now)

    def open(self, inbox=None):
        return self.Outbox(inbox or self.inbox, capacity=2, clock=lambda: self.now)

    def source(self, uid=100, owner=10):
        update = {"update_id": uid, "message": {
            "message_id": uid-90, "date": self.now,
            "chat": {"id": -123, "type": "supergroup"},
            "from": {"id": owner, "is_bot": False},
            "text": "@MyBot inspect"}}
        self.inbox.receive(update, generation=self.control.generation())
        return self.inbox.claim(uid, owner=owner, control=self.control)

    def queue(self, uid=100, owner=10, text="Verified answer"):
        return self.store.enqueue(uid, owner=owner, text=text, control=self.control)

    def claim(self, uid=100, owner=10, store=None):
        return (store or self.store).claim(uid, owner=owner, control=self.control)

    def ack(self, text="Verified answer", **changes):
        return dict(message_id=700, chat={"id": -123, "type": "supergroup"},
                    **{"from": {"id": 5, "is_bot": True}}, text=text, **changes)

    def test_queue_requires_exact_live_claim_and_is_immutable(self):
        with self.assertRaises(ValueError):
            self.queue()
        self.source()
        receipt = self.queue()
        self.assertEqual(receipt["state"], "queued")
        self.assertFalse(receipt["execution_authorized"])
        self.assertEqual(self.queue(), receipt)
        with self.assertRaises(ValueError):
            self.queue(text="different")
        with self.assertRaises(ValueError):
            self.queue(owner=11)
        self.assertEqual(self.store.get(100, owner=10)["text"], "Verified answer")

    def test_queued_reply_survives_restart_without_model_replay(self):
        self.source()
        self.queue()
        self.inbox.finish(100, owner=10, handled=True)
        other = self.open(self.open_inbox())
        other.recover()
        item = self.claim(store=other)
        self.assertEqual(item["payload"], {
            "chat_id": -123, "text": "Verified answer",
            "reply_parameters": {"message_id": 10, "allow_sending_without_reply": True},
            "link_preview_options": {"is_disabled": True}})
        self.assertIsNone(self.claim(store=other))

    def test_concurrent_claim_only_one_sender(self):
        self.source()
        self.queue()
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.claim) for _ in range(2)]
            results = [j.result() for j in jobs]
        self.assertEqual(sum(r is not None for r in results), 1)

    def test_crash_after_claim_is_unknown_and_preserves_exact_answer(self):
        self.source()
        self.queue()
        self.claim()
        other = self.open(self.open_inbox())
        other.recover()
        row = other.get(100, owner=10)
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["text"], "Verified answer")
        self.assertIsNone(self.claim(store=other))
        with self.assertRaises(ValueError):
            other.finish(100, owner=10, response=self.ack())

    def test_only_exact_provider_ack_is_delivered(self):
        self.source()
        self.queue()
        self.claim()
        self.store.finish(100, owner=10, response=self.ack())
        row = self.store.get(100, owner=10)
        self.assertEqual(row["state"], "delivered")
        self.assertEqual(row["remote_message_id"], 700)
        self.assertIsNone(row["text"])
        self.assertIsNone(self.claim())
        with self.assertRaises(ValueError):
            self.store.finish(100, owner=10, response=self.ack())

    def test_timeout_or_mismatched_ack_remains_unknown(self):
        for uid, response in [(100, None), (101, self.ack("other"))]:
            self.source(uid)
            self.queue(uid)
            self.claim(uid)
            self.store.finish(uid, owner=10, response=response)
            row = self.store.get(uid, owner=10)
            self.assertEqual(row["state"], "unknown")
            self.assertEqual(row["text"], "Verified answer")
            self.assertIsNone(row["remote_message_id"])
            self.assertIsNone(self.claim(uid))
            self.inbox.finish(uid, owner=10, handled=False)

    def test_stop_resume_or_expiry_does_not_send_old_result(self):
        self.source()
        self.queue()
        self.control.stop()
        self.assertIsNone(self.claim())
        self.control.resume()
        self.assertIsNone(self.claim())
        self.assertEqual(self.store.get(100,owner=10)["state"],"stale")
        self.inbox.finish(100,owner=10,handled=True)
        self.source(101)
        self.queue(101)
        self.now += 901
        self.assertIsNone(self.claim(101))
        self.assertEqual(self.store.get(101,owner=10)["state"],"stale")

    def test_scope_changes_and_capacity_never_evict_unknown_answer(self):
        self.source()
        self.queue()
        self.claim()
        self.store.finish(100,owner=10,response=None)
        self.inbox.finish(100,owner=10,handled=False)
        self.source(101,11)
        self.queue(101,11)
        other=self.open(self.open_inbox(frozenset({10})))
        with self.assertRaises(ValueError):
            other.get(101,owner=11)
        with self.assertRaises(ValueError):
            self.claim(101,11,store=other)
        self.inbox.finish(101,owner=11,handled=True)
        self.source(102)
        with self.assertRaises(OverflowError):
            self.queue(102)
        self.assertEqual(self.store.get(100,owner=10)["text"],"Verified answer")
        self.assertIsNone(self.store.get(102,owner=10))

    def test_invalid_payload_and_rejected_ack_never_confirm(self):
        self.source()
        for text in ("", " ", "\x00", "😀"*2049, "\ud800"):
            with self.subTest(text=repr(text)),self.assertRaises(ValueError):
                self.queue(text=text)
        self.queue()
        self.claim()
        response=self.ack()
        response["chat"]["id"]=-999
        self.store.finish(100,owner=10,response=response)
        self.assertEqual(self.store.get(100,owner=10)["state"],"unknown")
