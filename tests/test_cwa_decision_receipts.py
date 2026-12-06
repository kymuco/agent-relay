"""Offline tests against existing dynamic-turn schema shape, not live CWA."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cwa_decision_receipts as r
from cwa_response import parse_json, ResponseError


def encode(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(',',':'), allow_nan=False).encode()


class LedgerFixture:
    def __init__(self,path): self.path=path
    def connect(self): return sqlite3.connect(self.path)


class NegFixture:
    def __init__(self,path): self.ledger=LedgerFixture(path)
    def _scope(self,db,oid,generation,owners):
        return {'live':True} if generation==3 and 42 in owners else None
    def _snapshot(self,db,oid,scope): return {'objective':oid}
    def _identity_used(self,db,cid,*,turn_id=None):
        return bool(db.execute('SELECT 1 FROM dynamic_cwa_responses WHERE conversation_id=? AND turn_id!=?',(cid,turn_id)).fetchone())


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.neg=NegFixture(Path(self.temp.name)/'db.sqlite3')
        self.claim=dict(id='turn-1',objective_id='goal',trigger='initial',snapshot=dict(objective='goal',remaining_turns=2))
        self.prompt='exact request'
        with closing(self.neg.ledger.connect()) as db,db:
            db.execute('CREATE TABLE dynamic_turns(id TEXT PRIMARY KEY,objective_id TEXT,trigger TEXT,snapshot BLOB,state TEXT,conversation_id TEXT)')
            r.install(db)
            db.execute('INSERT INTO dynamic_turns VALUES (?,?,?,?,?,NULL)',('turn-1','goal','initial',encode(self.claim['snapshot']),'claimed'))
            r.reserve(db,'turn-1',encode(self.claim['snapshot']))
        self.frozen=patch.dict('sys.modules',{'collaboration_dynamic_completion':SimpleNamespace(frozen=lambda db,oid:False)})
        self.frozen.start(); self.addCleanup(self.frozen.stop)

    def bind(self,prompt=None):
        return r.bind_prompt(self.neg,self.claim,prompt or self.prompt,generation=3,owners={42},encode=encode)

    def ack(self, uid='user', parent='root'):
        return r.acknowledge_dispatch(self.neg,self.claim,self.prompt,
            dict(conversation_id=None,parent_message_id=parent,user_message_id=uid,temporary=True),
            generation=3,owners={42},encode=encode)

    def result(self,raw='{"action":"wait"}',prompt=None,uid='user',aid='assistant'):
        return r.StreamDecision.from_admitted_stream(SimpleNamespace(text=raw,request=object(),
            conversation=SimpleNamespace(conversation_id='chat',message_id=aid),submitted_user_message_id=uid),prompt or self.prompt)

    def record(self,result=None):
        return r.record(self.neg,self.claim,result or self.result(),self.prompt,encode=encode)

    def test_intent_cas_and_no_second_send_permission(self):
        self.assertTrue(self.bind())
        with self.assertRaisesRegex(r.ReceiptError,'already_bound'):
            self.bind()
        self.assertIsNone(r.pending(self.neg,decode=json.loads))
        # Reopening does not clear the reservation.
        self.neg=NegFixture(self.neg.ledger.path)
        with self.assertRaisesRegex(r.ReceiptError,'already_bound'):
            self.bind()

    def test_exact_raw_receipt_survives_restart_without_mutation(self):
        raw='<CodeBlock language="json" editable={false}>{"action":"wait"}</CodeBlock>'
        self.bind(); self.ack(); receipt=self.record(self.result(raw))
        self.assertEqual(receipt.raw,raw)
        self.assertEqual(receipt.decode(),{'action':'wait'})
        self.neg=NegFixture(self.neg.ledger.path)
        self.assertIsNone(r.pending(self.neg,decode=json.loads,objective_id='other'))
        claim=r.pending(self.neg,decode=json.loads,objective_id='goal')
        restored=r.load_pending(self.neg,claim,self.prompt,encode=encode)
        self.assertEqual(restored,receipt)
        with self.assertRaises(r.ReceiptError): self.record(self.result(raw))

    def test_wrong_prompt_and_forbidden_identity_fail_before_receipt(self):
        self.bind(); self.ack()
        with self.assertRaisesRegex(r.ReceiptError,'prompt'):
            self.record(self.result(prompt='different'))
        with self.assertRaisesRegex(r.ReceiptError,'forbidden_chat'):
            r.record(self.neg,self.claim,self.result(),self.prompt,encode=encode,forbidden_ids={'chat'})
        self.assertIsNone(r.pending(self.neg,decode=json.loads))

    def test_missing_or_reused_message_identity_rejected(self):
        for uid,aid in ((None,'a'),('','a'),('same','same')):
            with self.subTest(uid=uid,aid=aid),self.assertRaisesRegex(r.ReceiptError,'identity'):
                self.result(uid=uid,aid=aid)

    def test_tampered_raw_and_prompt_fail_closed(self):
        self.bind(); self.ack(); self.record()
        with closing(self.neg.ledger.connect()) as db,db:
            db.execute('UPDATE dynamic_cwa_responses SET raw=?',(b'{"action":"offer"}',))
        with self.assertRaisesRegex(r.ReceiptError,'changed'):
            r.load_pending(self.neg,self.claim,self.prompt,encode=encode)
        with self.assertRaisesRegex(r.ReceiptError,'already_bound'):
            self.bind()

    def test_no_receipt_on_stale_scope(self):
        with self.assertRaisesRegex(r.ReceiptError,'stale'):
            r.bind_prompt(self.neg,self.claim,self.prompt,generation=4,owners={42},encode=encode)
        self.assertIsNone(r.pending(self.neg,decode=json.loads))

    def test_only_actual_syntax_error_is_repairable(self):
        for raw,expected in [(' {"action":} ',True),('<escape>{"a":}</escape>',True),
                             ('{"a":1e999}',False),('{"a":NaN}',False),
                             ('{"a":1,"a":2}',False),('<escape><escape>{}</escape></escape>',False),
                             ('prose {}',False)]:
            with self.subTest(raw=raw):
                try: parse_json(raw)
                except ResponseError as exc: self.assertEqual(r.syntax_only(exc),expected)
                else: self.fail('Invalid object accepted')

    def test_repair_basis_pins_raw_digest_and_single_attempt(self):
        self.bind(); self.ack(); receipt=self.record(self.result('{"action":}'))
        with closing(self.neg.ledger.connect()) as db,db:
            r.mark_format(db,self.claim,'chat','SYNTAX_JSON',encode=encode)
            db.execute("UPDATE dynamic_turns SET state='format_recoverable',conversation_id='chat' WHERE id='turn-1'")
        next_claim=dict(id='turn-2',objective_id='goal',trigger='format-recovery:turn-1:1',snapshot=dict(objective='goal',remaining_turns=1))
        context=r.repair_context(self.neg,next_claim,decode=json.loads)
        self.assertEqual(context['raw'],receipt.raw)
        self.assertEqual(context['response_sha256'],receipt.raw_sha256)
        with self.assertRaisesRegex(r.ReceiptError,'budget'):
            r.repair_context(self.neg,{**next_claim,'trigger':'format-recovery:turn-1:2'},decode=json.loads)
        with self.assertRaisesRegex(r.ReceiptError,'snapshot'):
            r.repair_context(self.neg,{**next_claim,'snapshot':{'objective':'changed'}},decode=json.loads)
