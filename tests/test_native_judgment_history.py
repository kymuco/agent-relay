"""AJ-02 offline persistence witness using the real journal and control."""
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace

from agent_control import ControlState
from agent_events import AssessmentWaits, EventJournal
from cognitive_response_contract import Observation, bind_dispatch, capture_receipt, ContractError
import test_activity_waits as fixture


class NativeJudgmentHistoryTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.AssessmentWaitTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.binding = self.f.binding
        self.control = ControlState(str(self.f.path.parent / 'control.json'))
        self.generation = self.control.generation()
        waits = AssessmentWaits(self.f.journal)
        self.assertTrue(waits.arm(self.binding, self.generation,
                                  poll=self.f.poll(), context=self.f.context()))
        poll = waits.reserve_poll(self.generation, 1000, lambda _: True)
        self.assertTrue(waits.finish_poll(poll, fixture.observation(), 1001))
        self.catalog = {'ci': 'Pinned CI passed', 'gap': 'Coverage incomplete'}

    def history(self):
        import native_judgment_history
        return native_judgment_history.JudgmentHistory(
            AssessmentWaits(EventJournal(self.f.path, fixture.BOT)), self.control)

    def allowed(self, claim):
        return (claim['owner_id'] == 10 and claim['chat_id'] == -123
                and claim['project'] == 'demo' and claim['context'] == self.f.context()
                and claim['binding'] == self.binding)

    def prepare(self, catalog=None, **kw):
        return self.history().prepare(self.binding, self.generation,
                    self.catalog if catalog is None else catalog,
                    allowed=self.allowed, **kw)

    def make_receipt(self, prepared, decision='continue', *, parent='initial-parent',
                     user='user-1', assistant='assistant-1', state='uncertain',
                     stop_reason='', **changes):
        record = dict(schema='agentrelay.native-judgment.v2', goal_state=state,
                      decision=decision, reason='Evidence based judgment',
                      description='' if decision == 'stop' else 'Investigate a useful gap',
                      success_condition='' if decision == 'stop' else 'Observe the result',
                      evidence_refs=['ci'], stop_reason=stop_reason) | changes
        intent = prepared.intent
        ack = bind_dispatch(intent, dict(conversation_id=intent.bound_conversation_id,
                           parent_message_id=parent, user_message_id=user, temporary=False))
        obs = Observation(intent.bound_conversation_id, user, assistant, json.dumps(record),
                          'gpt-6-2-thinking', 'gpt-6-2-thinking', 'gpt-6-2-thinking',
                          'extended', 'extended', False, True, 'stop', 'canonical-final')
        return ack, capture_receipt(intent, ack, obs), record

    def record(self, prepared, ack, receipt, catalog=None, allowed=None):
        return self.history().record(self.binding, self.generation,
                    self.catalog if catalog is None else catalog,
                    prepared.intent, ack, receipt,
                    allowed=self.allowed if allowed is None else allowed)

    def test_entry_point_exists(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('native_judgment_history'))

    def test_roundtrip_and_reopen_without_changing_legacy(self):
        before = self.f.journal.read()
        old = AssessmentWaits(self.f.journal).assessment_result(self.binding)
        prepared = self.prepare()
        ack, receipt, record = self.make_receipt(prepared)
        self.assertTrue(self.record(prepared, ack, receipt))
        view = self.history().read(self.binding, self.generation, allowed=self.allowed)
        self.assertEqual(view['judgment'], record)
        self.assertEqual(view['receipt_sha256'], receipt.receipt_sha256)
        self.assertEqual(view['count'], 1)
        self.assertFalse(view['execution_authorized'])
        self.assertFalse(view['semantic_certification'])
        self.assertFalse(view['task_status_changed'])
        self.assertEqual(self.f.journal.read(), before)
        self.assertEqual(AssessmentWaits(self.f.journal).assessment_result(self.binding), old)
        self.assertFalse(self.record(prepared, ack, receipt))
        self.assertIsNone(self.prepare())

    def test_multiple_advisory_continuations_not_limited_to_one_repair(self):
        parent = 'initial-parent'
        for i in range(1, 5):
            catalog = dict(self.catalog, result='Observed fact '+str(i))
            prepared = self.prepare(catalog)
            ack, receipt, _ = self.make_receipt(prepared, parent=parent,
                        user='user-'+str(i), assistant='assistant-'+str(i),
                        decision='wait' if i == 2 else 'continue')
            self.assertTrue(self.record(prepared, ack, receipt, catalog))
            parent = 'assistant-'+str(i)
        view = self.history().read(self.binding, self.generation, allowed=self.allowed)
        self.assertEqual(view['count'], 4)
        self.assertIsNone(self.prepare(catalog))

    def test_stop_or_attention_does_not_autonomously_reopen(self):
        for decision, stop_reason in [('ask_owner',''), ('stop','no_further_value')]:
            with self.subTest(decision=decision):
                # Use isolated real fixture per case, rather than erasing history.
                other = NativeJudgmentHistoryTests('test_entry_point_exists')
                other.setUp()
                try:
                    prepared = other.prepare()
                    ack, receipt, _ = other.make_receipt(prepared, decision, stop_reason=stop_reason)
                    self.assertTrue(other.record(prepared, ack, receipt))
                    self.assertIsNone(other.prepare(dict(other.catalog, new='New observation')))
                finally:
                    other.doCleanups()

    def test_exact_snapshot_and_attempt_binding(self):
        prepared = self.prepare()
        ack, receipt, _ = self.make_receipt(prepared)
        with self.assertRaises(ContractError):
            self.record(prepared, ack, receipt, dict(self.catalog, gap='Changed fact'))
        self.assertIsNone(self.history().read(self.binding, self.generation, allowed=self.allowed))
        with self.assertRaises(ContractError):
            self.record(prepared, ack, replace(receipt, receipt_sha256='0'*64))
        self.assertTrue(self.record(prepared, ack, receipt))

    def test_wrong_lineage_and_reused_identity_rejected(self):
        prepared = self.prepare()
        ack, receipt, _ = self.make_receipt(prepared)
        self.assertTrue(self.record(prepared, ack, receipt))
        catalog = dict(self.catalog, new='Additional source')
        nxt = self.prepare(catalog)
        ack, receipt, _ = self.make_receipt(nxt, parent='wrong-parent', user='user-2', assistant='assistant-2')
        with self.assertRaises(ContractError):
            self.record(nxt, ack, receipt, catalog)
        ack, receipt, _ = self.make_receipt(nxt, parent='assistant-1', user='user-1', assistant='assistant-2')
        with self.assertRaises(ContractError):
            self.record(nxt, ack, receipt, catalog)
        ack, receipt, _ = self.make_receipt(nxt, parent='assistant-1', user='user-2', assistant='assistant-2')
        self.assertTrue(self.record(nxt, ack, receipt, catalog))

    def test_invalid_semantics_never_become_history(self):
        prepared = self.prepare()
        ack, receipt, _ = self.make_receipt(prepared, evidence_refs=['foreign'])
        with self.assertRaises(ContractError):
            self.record(prepared, ack, receipt)
        self.assertIsNone(self.history().read(self.binding, self.generation, allowed=self.allowed))

    def test_stop_and_scope_change_reject_late_receipt(self):
        prepared = self.prepare()
        ack, receipt, _ = self.make_receipt(prepared)
        self.assertFalse(self.record(prepared, ack, receipt, allowed=lambda _: False))
        self.assertTrue(self.control.stop())
        self.assertTrue(self.control.resume())
        self.assertFalse(self.record(prepared, ack, receipt))
        self.assertIsNone(self.prepare())
        with closing(sqlite3.connect(self.f.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='native_judgment_history'").fetchone()[0], 0)

    def test_tampered_history_cannot_prepare_or_project(self):
        prepared = self.prepare()
        ack, receipt, _ = self.make_receipt(prepared)
        self.assertTrue(self.record(prepared, ack, receipt))
        with closing(sqlite3.connect(self.f.path)) as db, db:
            db.execute("UPDATE native_judgment_history SET receipt=?", (b'{}',))
        with self.assertRaises(ContractError):
            self.history().read(self.binding, self.generation, allowed=self.allowed)
        with self.assertRaises(ContractError):
            self.prepare(dict(self.catalog, new='Other fact'))

    def test_scope_anchor_cannot_be_substituted(self):
        prepared = self.prepare()
        ack, receipt, _ = self.make_receipt(prepared)
        with closing(sqlite3.connect(self.f.path)) as db, db:
            db.execute("UPDATE assessment_polls SET owner_id=11 WHERE event_id=?",
                       (self.binding['event_id'],))
        self.assertFalse(self.record(prepared, ack, receipt))
        self.assertIsNone(self.prepare())

    def test_old_catalog_reordering_is_not_a_new_observation(self):
        prepared = self.prepare()
        ack, receipt, _ = self.make_receipt(prepared)
        self.assertTrue(self.record(prepared, ack, receipt))
        self.assertIsNone(self.prepare(dict(reversed(list(self.catalog.items())))))
        catalog = dict(self.catalog, new='Another fact')
        nxt = self.prepare(catalog)
        ack, receipt, _ = self.make_receipt(nxt, parent='assistant-1', user='user-2', assistant='assistant-2')
        self.assertTrue(self.record(nxt, ack, receipt, catalog))
        self.assertIsNone(self.prepare(self.catalog))


if __name__ == '__main__':
    unittest.main()
