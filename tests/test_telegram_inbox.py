"""AR4d.2a: receipt durability, not authority or delivery.

Use real SQLite, real persistent ControlState and two independently bound
profiles. No external requests or synthetic successful worker outcomes.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from dataclasses import replace
import sqlite3

from agent_events import EventJournal
from agent_control import ControlState


class InboxStoreTests(TestCase):
    def setUp(self):
        from telegram_inbox import Inbox
        self.Inbox = Inbox
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.now = 20000
        self.control = ControlState(str(self.root / "control.json"))
        self.journal = EventJournal(self.root / "events.db", "bot-5")
        self.store = self.open()

    def open(self, journal=None, **overrides):
        options = dict(bot_id=5, bot_username="MyBot", chat_id=-123,
                       owners=frozenset({10}), capacity=2,
                       clock=lambda: self.now)
        options.update(overrides)
        return self.Inbox(journal or self.journal, **options)

    def update(self, uid=100, mid=7, **changes):
        message = dict(message_id=mid, date=19999,
                       chat={"id": -123, "type": "supergroup"},
                       text="@MyBot examine the tests",
                       **{"from": {"id": 10, "is_bot": False}})
        message.update(changes)
        return {"update_id": uid, "message": message}

    def receive(self, update=None):
        return self.store.receive(self.update() if update is None else update,
                                  generation=self.control.generation())

    def test_exact_receipt_survives_reopen_without_execution_permission(self):
        self.assertEqual(self.receive()["state"], "received")
        other = self.open()
        saved = other.get(100, owner=10)
        self.assertEqual(saved["text"], "@MyBot examine the tests")
        self.assertEqual(saved["generation"], 0)
        self.assertEqual(saved["message_id"], 7)
        self.assertFalse(saved["execution_authorized"])
        self.assertIsNone(other.claim(100, owner=10, control=self.control))
        self.assertEqual(other.get(100, owner=10)["state"], "received")

    def test_duplicate_source_does_not_rebind_generation_or_consume_capacity(self):
        first = self.receive()
        self.control.stop()
        self.control.resume()
        duplicate = self.receive()
        self.assertEqual(first, duplicate)
        self.assertEqual(duplicate["generation"], 0)
        self.assertEqual(self.receive(self.update(101, 8))["state"], "received")
        with self.assertRaises(OverflowError):
            self.receive(self.update(102, 9))
        self.assertIsNone(self.store.get(102, owner=10))
        self.assertIsNone(self.store.claim(100, owner=10, control=self.control))

    def test_conflicting_update_and_conflicting_message_never_overwrite(self):
        self.receive()
        for item in (self.update(text="@MyBot other"),
                     self.update(101, 7), self.update(100, 8)):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.receive(item)
        self.assertEqual(self.store.get(100, owner=10)["text"],
                         "@MyBot examine the tests")
        self.assertIsNone(self.store.get(101, owner=10))

    def test_scope_and_untrusted_source_rejected_before_storage(self):
        cases = [
            {"from": {"id": 11, "is_bot": False}},
            {"from": {"id": 10, "is_bot": True}},
            {"from": {"id": True, "is_bot": False}},
            {"chat": {"id": -999, "type": "supergroup"}},
            {"chat": {"id": -123, "type": "private"}},
            {"forward_origin": {}}, {"reply_to_message": {}},
            {"sender_chat": {}}, {"photo": []}, {"via_bot": {}},
            {"text": "/stop@MyBot"}, {"text": "@OtherBot hello"},
            {"text": "@MyBot " + "a" * 4096},
        ]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.receive(self.update(**changes))
        self.assertIsNone(self.store.get(100, owner=10))
        self.receive()
        with self.assertRaises(ValueError):
            self.store.get(100, owner=11)
        with self.assertRaises(ValueError):
            self.store.claim(100, owner=11, control=self.control)

    def test_single_claim_and_terminal_receipt_redacts_payload(self):
        self.receive()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.store.claim, 100, owner=10,
                                   control=self.control) for _ in range(2)]
            claims = [f.result() for f in futures]
        self.assertEqual(sum(c is not None for c in claims), 1)
        self.assertEqual(self.store.get(100, owner=10)["state"], "claimed")
        self.store.finish(100, owner=10, handled=True)
        final = self.store.get(100, owner=10)
        self.assertEqual(final["state"], "handled")
        self.assertIsNone(final["text"])
        self.assertFalse(final["execution_authorized"])
        self.assertIsNone(self.store.claim(100, owner=10, control=self.control))
        self.assertEqual(self.receive()["state"], "handled")
        with self.assertRaises(ValueError):
            self.store.finish(100, owner=10, handled=False)

    def test_interrupted_claim_becomes_unknown_never_replayed(self):
        self.receive()
        self.assertIsNotNone(self.store.claim(100, owner=10, control=self.control))
        self.receive(self.update(101, 8))
        other = self.open()
        other.recover()
        self.assertEqual(other.get(100, owner=10)["state"], "unknown")
        self.assertIsNone(other.get(100, owner=10)["text"])
        self.assertIsNone(other.claim(100, owner=10, control=self.control))
        self.assertEqual(other.get(101, owner=10)["state"], "received")
        self.assertIsNone(other.claim(101, owner=10, control=self.control))

    def test_pause_generation_and_freshness_do_not_authorize_replay(self):
        self.receive()
        self.control.stop()
        self.assertIsNone(self.store.claim(100, owner=10, control=self.control))
        self.control.resume()
        self.assertIsNone(self.store.claim(100, owner=10, control=self.control))
        self.receive(self.update(101, 8))
        self.now += 901
        self.assertIsNone(self.store.claim(101, owner=10, control=self.control))
        self.store.recover()
        for uid in (100, 101):
            final = self.store.get(uid, owner=10)
            self.assertEqual(final["state"], "stale")
            self.assertIsNone(final["text"])

    def test_profiles_are_isolated_and_journal_identity_is_checked(self):
        self.receive()
        journal = EventJournal(self.root / "other.db", "bot-6")
        other = self.open(journal, bot_id=6, bot_username="OtherBot")
        self.assertIsNone(other.get(100, owner=10))
        self.assertEqual(other.receive(self.update(text="@OtherBot hello"),
                                       generation=0)["state"], "received")
        self.assertEqual(self.store.get(100, owner=10)["text"],
                         "@MyBot examine the tests")
        with self.assertRaises(ValueError):
            self.open(journal)
        with self.assertRaises(ValueError):
            EventJournal(self.journal.path, "bot-6")

    def test_full_inbox_never_evicts_unprocessed_receipt(self):
        self.receive()
        self.receive(self.update(101, 8))
        with self.assertRaises(OverflowError):
            self.receive(self.update(102, 9))
        self.assertEqual(self.store.get(100, owner=10)["state"], "received")
        self.assertEqual(self.store.get(101, owner=10)["state"], "received")
        self.store.claim(100, owner=10, control=self.control)
        self.store.finish(100, owner=10, handled=False)
        self.assertEqual(self.receive(self.update(102, 9))["state"], "received")
        self.assertEqual(self.store.get(100, owner=10)["state"], "unknown")
