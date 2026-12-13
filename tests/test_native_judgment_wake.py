"""Offline event admission: actual SQLite, actual control, fixture receipts."""
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace

from cognitive_response_contract import ContractError, canonical, sha
import test_native_judgment_history as fixture


class NativeWakeTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.NativeJudgmentHistoryTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.binding = self.f.binding
        self.gen = self.f.generation
        self.catalog = self.f.catalog
        self.trusted = {}

    def history(self):
        return self.f.history()

    def wake(self, number=1, *, kind='initial_evidence', previous=None,
             condition='', catalog=None):
        catalog = self.catalog if catalog is None else catalog
        value = dict(event_id=format(number,'032x'), kind=kind,
                     activity_event_id=self.binding['event_id'], generation=self.gen,
                     previous_receipt_sha256=previous, condition=condition,
                     evidence_sha256=sha(canonical(catalog)))
        self.trusted[value['event_id']] = canonical(value)
        return value

    def allowed_wake(self, scope, wake, catalog):
        return (scope['binding'] == self.binding
                and self.trusted.get(wake['event_id']) == canonical(wake)
                and wake['evidence_sha256'] == sha(canonical(catalog)))

    def reserve(self, wake, catalog=None, *, allowed_wake=None):
        return self.history().reserve_wake(self.binding,self.gen,
            self.catalog if catalog is None else catalog,wake,allowed=self.f.allowed,
            allowed_wake=self.allowed_wake if allowed_wake is None else allowed_wake)

    def ack(self, prepared, ack, *, parent='initial-parent'):
        return self.history().acknowledge_wake(self.binding,self.gen,prepared.intent,
            ack,expected_parent=parent,allowed=self.f.allowed,allowed_wake=self.allowed_wake)

    def finish(self, prepared, receipt):
        return self.history().settle_wake(self.binding,self.gen,prepared.intent,
            receipt,allowed=self.f.allowed,allowed_wake=self.allowed_wake)

    def pending(self):
        return self.history().pending_wake(self.binding,self.gen,allowed=self.f.allowed)

    def test_entry_point(self):
        self.assertTrue(callable(getattr(self.history(),'reserve_wake',None)))

    def test_reserve_once_across_restart_and_no_direct_record_bypass(self):
        event = self.wake()
        prepared = self.reserve(event)
        self.assertIsNotNone(prepared)
        self.assertEqual(json.loads(prepared.snapshot)['wake'],event)
        self.assertEqual(self.pending()['phase'],'reserved')
        self.assertIsNone(self.reserve(event))
        self.assertIsNone(self.reserve(self.wake(2)))
        ack,receipt,_ = self.f.make_receipt(prepared)
        self.assertFalse(self.f.record(prepared,ack,receipt))
        self.assertFalse(self.finish(prepared,receipt))
        self.assertTrue(self.ack(prepared,ack))
        self.assertEqual(self.pending()['phase'],'acknowledged_unknown')
        self.assertFalse(self.ack(prepared,ack))
        self.assertIsNone(self.reserve(event))
        self.assertTrue(self.finish(prepared,receipt))
        self.assertFalse(self.finish(prepared,receipt))
        self.assertIsNone(self.pending())
        self.assertIsNone(self.reserve(event))
        self.assertEqual(self.history().read(self.binding,self.gen,
            allowed=self.f.allowed)['count'],1)
        self.assertIsNone(self.f.prepare(dict(self.catalog,new='bypass')))

    def test_concurrent_reservation_only_one_winner(self):
        event = self.wake()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.reserve(event), range(2)))
        self.assertEqual(sum(r is not None for r in results),1)

    def test_event_scope_and_trusted_source_required(self):
        event=self.wake()
        self.assertIsNone(self.reserve(event,allowed_wake=lambda *_:False))
        for changes in (dict(activity_event_id='a'*32),dict(generation=True),
                        dict(kind='timer'),dict(evidence_sha256='0'*64),
                        dict(previous_receipt_sha256='1'*64),dict(condition='unspecified')):
            bad=dict(event,**changes)
            self.trusted[event['event_id']]=canonical(bad)
            with self.subTest(changes=changes),self.assertRaises(ContractError):
                self.reserve(bad)
        self.trusted[event['event_id']]=canonical(event)
        self.assertIsNotNone(self.reserve(event))

    def test_ack_exact_intent_parent_and_live_event(self):
        prepared=self.reserve(self.wake())
        ack,receipt,_=self.f.make_receipt(prepared)
        with self.assertRaises(ContractError):
            self.ack(prepared,ack,parent='wrong-parent')
        with self.assertRaises(ContractError):
            self.ack(replace(prepared,intent=replace(prepared.intent,attempt_id='foreign')),ack)
        saved=dict(self.trusted)
        self.trusted.clear()
        self.assertFalse(self.ack(prepared,ack))
        self.trusted.update(saved)
        self.assertTrue(self.ack(prepared,ack))
        self.assertTrue(self.finish(prepared,receipt))

    def test_unknown_after_ack_blocks_new_event_and_requires_exact_receipt(self):
        prepared=self.reserve(self.wake())
        ack,receipt,_=self.f.make_receipt(prepared)
        self.assertTrue(self.ack(prepared,ack))
        _,foreign,_=self.f.make_receipt(prepared,user='foreign-user')
        with self.assertRaises(ContractError):
            self.finish(prepared,foreign)
        self.assertEqual(self.pending()['phase'],'acknowledged_unknown')
        self.assertIsNone(self.reserve(self.wake(2)))
        self.assertTrue(self.finish(prepared,receipt))

    def test_wait_matches_previous_condition_and_semantic_continuation(self):
        prepared=self.reserve(self.wake())
        ack,receipt,record=self.f.make_receipt(prepared,decision='wait')
        self.assertTrue(self.ack(prepared,ack))
        self.assertTrue(self.finish(prepared,receipt))
        catalog=dict(self.catalog,source='Additional observed result')
        wrong=self.wake(2,kind='evidence_changed',previous=receipt.receipt_sha256,catalog=catalog)
        with self.assertRaises(ContractError):
            self.reserve(wrong,catalog)
        wrong=self.wake(2,kind='wait_satisfied',previous=receipt.receipt_sha256,
                        condition='wrong condition',catalog=catalog)
        with self.assertRaises(ContractError):
            self.reserve(wrong,catalog)
        event=self.wake(2,kind='wait_satisfied',previous=receipt.receipt_sha256,
                        condition=record['success_condition'],catalog=catalog)
        nxt=self.reserve(event,catalog)
        ack2,receipt2,_=self.f.make_receipt(nxt,parent='assistant-1',user='user-2',
                                          assistant='assistant-2')
        self.assertTrue(self.ack(nxt,ack2,parent='assistant-1'))
        self.assertTrue(self.finish(nxt,receipt2))
        catalog2=dict(catalog,source='Further evidence')
        event2=self.wake(3,kind='evidence_changed',previous=receipt2.receipt_sha256,catalog=catalog2)
        third=self.reserve(event2,catalog2)
        ack3,receipt3,_=self.f.make_receipt(third,parent='assistant-2',user='user-3',
                     assistant='assistant-3',decision='stop',stop_reason='no_further_value')
        self.assertTrue(self.ack(third,ack3,parent='assistant-2'))
        self.assertTrue(self.finish(third,receipt3))
        catalog3=dict(catalog2,new='Another event')
        self.assertIsNone(self.reserve(self.wake(4,kind='evidence_changed',
                        previous=receipt3.receipt_sha256,catalog=catalog3),catalog3))

    def test_revocation_after_ack_preserves_unknown_without_reopening(self):
        prepared=self.reserve(self.wake())
        ack,receipt,_=self.f.make_receipt(prepared)
        self.assertTrue(self.ack(prepared,ack))
        self.assertTrue(self.f.control.stop())
        self.assertTrue(self.f.control.resume())
        self.assertFalse(self.finish(prepared,receipt))
        self.assertIsNone(self.reserve(self.wake(2)))
        with closing(sqlite3.connect(self.f.f.path)) as db:
            self.assertEqual(db.execute("SELECT settled_receipt_sha256 FROM native_judgment_admissions").fetchall(),[(None,)])

    def test_history_tamper_cannot_be_used_as_wake_authority(self):
        prepared=self.reserve(self.wake())
        ack,receipt,_=self.f.make_receipt(prepared)
        self.assertTrue(self.ack(prepared,ack))
        self.assertTrue(self.finish(prepared,receipt))
        with closing(sqlite3.connect(self.f.f.path)) as db,db:
            db.execute("UPDATE native_judgment_admissions SET settled_receipt_sha256=?",('0'*64,))
        with self.assertRaises(ContractError):
            self.history().read(self.binding,self.gen,allowed=self.f.allowed)

    def test_reserved_snapshot_corruption_fails_closed(self):
        self.reserve(self.wake())
        with closing(sqlite3.connect(self.f.f.path)) as db,db:
            db.execute("UPDATE native_judgment_admissions SET snapshot=?",(b'{}',))
        with self.assertRaises(ContractError):
            self.pending()
        with self.assertRaises(ContractError):
            self.reserve(self.wake(2))


if __name__=='__main__':
    unittest.main()
