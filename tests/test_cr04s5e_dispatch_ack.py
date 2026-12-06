"""Local SQLite ACK, migration, negative fences; no model or network calls."""
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch
import sqlite3
import cwa_decision_receipts as r
import test_cwa_decision_receipts as base


class DispatchAckTests(TestCase):
    setUp = base.ReceiptTests.setUp
    bind = base.ReceiptTests.bind
    ack = base.ReceiptTests.ack
    result = base.ReceiptTests.result
    record = base.ReceiptTests.record

    def prepared(self, **kw):
        return dict({'conversation_id':None,'parent_message_id':'root',
                     'user_message_id':'user','temporary':True}, **kw)

    def acknowledge(self, **kw):
        return r.acknowledge_dispatch(self.neg,self.claim,self.prompt,self.prepared(**kw),
            generation=3,owners={42},encode=base.encode)

    def callback(self, control, permitted=lambda:True):
        return r.dispatch_callback(self.neg,self.claim,self.prompt,control=control,
            generation=3,owners={42},encode=base.encode,permitted=permitted)

    def row(self):
        with closing(self.neg.ledger.connect()) as db:
            return db.execute('SELECT dispatch_required,user_message_id,dispatch_parent_message_id,dispatch_sha256,raw FROM dynamic_cwa_responses WHERE turn_id=?',(self.claim['id'],)).fetchone()

    def test_ack_commit_visible_to_another_connection_before_return(self):
        self.bind()
        class Control:
            def admit(_, generation, reserve):
                self.assertEqual(generation,3)
                out=reserve()
                required,user,parent,ack_sha,raw=self.row()
                self.assertEqual((required,user,parent,raw),(1,'user','root',None))
                self.assertTrue(r.digest(ack_sha))
                return out
        self.assertIsNone(self.callback(Control())(self.prepared()))
        self.record()
        self.assertEqual(self.row()[-1],b'{"action":"wait"}')

    def test_no_ack_without_bound_prompt(self):
        with self.assertRaisesRegex(r.ReceiptError,'already_bound_or_changed'):
            self.ack()
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_ack_is_cas_not_reusable_after_reopen(self):
        self.bind(); self.ack(); old=self.row()
        self.neg=base.NegFixture(self.neg.ledger.path)
        for user in ('user','other'):
            with self.subTest(user=user),self.assertRaisesRegex(r.ReceiptError,'already_bound_or_changed'):
                self.ack(uid=user)
        self.assertEqual(self.row(),old)

    def test_malformed_dispatch_identity_never_writes_ack(self):
        self.bind()
        for kw in ({'conversation_id':'existing'},{'temporary':False},{'temporary':1},
                   {'parent_message_id':None},{'user_message_id':'root'},
                   {'user_message_id':'bad\n'},{'user_message_id':'x'*201},{'extra':'x'}):
            with self.subTest(kw=kw),self.assertRaises(r.ReceiptError):
                self.acknowledge(**kw)
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_stale_scope_or_snapshot_at_dispatch_denied(self):
        self.bind()
        with patch.object(self.neg,'_scope',return_value=None),self.assertRaisesRegex(r.ReceiptError,'stale'):
            self.ack()
        with patch.object(self.neg,'_snapshot',return_value={'objective':'changed'}),self.assertRaisesRegex(r.ReceiptError,'stale'):
            self.ack()
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_frozen_and_forbidden_identity_denied(self):
        self.bind()
        with patch('collaboration_dynamic_completion.frozen',return_value=True),self.assertRaisesRegex(r.ReceiptError,'frozen'):
            self.ack()
        with self.assertRaisesRegex(r.ReceiptError,'forbidden'):
            r.acknowledge_dispatch(self.neg,self.claim,self.prompt,self.prepared(),
                generation=3,owners={42},encode=base.encode,forbidden_ids={'user'})
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_wrong_prompt_never_acknowledged(self):
        self.bind()
        with self.assertRaisesRegex(r.ReceiptError,'already_bound_or_changed'):
            r.acknowledge_dispatch(self.neg,self.claim,'other prompt',self.prepared(),
                generation=3,owners={42},encode=base.encode)
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_control_denial_does_not_ack(self):
        self.bind()
        class Control:
            def admit(_, generation, reserve): return None
        with self.assertRaisesRegex(r.ReceiptError,'not_admitted'):
            self.callback(Control())(self.prepared())
        with self.assertRaisesRegex(r.ReceiptError,'not_permitted'):
            self.callback(Control(),permitted=lambda:False)(self.prepared())
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_connection_failure_propagates_not_ack(self):
        self.bind()
        class Control:
            def admit(_, generation, reserve): return reserve()
        with patch.object(self.neg.ledger,'connect',side_effect=sqlite3.OperationalError('fixture')):
            with self.assertRaises(sqlite3.OperationalError): self.callback(Control())(self.prepared())
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_actual_commit_boundary_failure_rolls_back(self):
        self.bind()
        original=self.neg.ledger.connect
        class BrokenCommit:
            def __init__(self): self.db=original()
            def execute(self,*args,**kwargs): return self.db.execute(*args,**kwargs)
            def __enter__(self): return self
            def __exit__(self,typ,value,tb):
                self.db.rollback()
                if typ is None: raise sqlite3.OperationalError('fixture commit failure')
            def close(self): self.db.close()
        class Control:
            def admit(_, generation, reserve): return reserve()
        with patch.object(self.neg.ledger,'connect',side_effect=BrokenCommit):
            with self.assertRaisesRegex(sqlite3.OperationalError,'commit failure'):
                self.callback(Control())(self.prepared())
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_receipt_requires_ack_and_matching_user(self):
        self.bind()
        with self.assertRaisesRegex(r.ReceiptError,'dispatch_absent'): self.record()
        self.ack()
        for result in (self.result(uid='other'),self.result(aid='root')):
            with self.assertRaisesRegex(r.ReceiptError,'response_mismatch'): self.record(result)
        self.assertIsNone(self.row()[-1])
        self.record()

    def test_dispatch_digest_tamper_detected_on_restart(self):
        self.bind(); self.ack(); self.record()
        with closing(self.neg.ledger.connect()) as db,db:
            db.execute("UPDATE dynamic_cwa_responses SET dispatch_parent_message_id='changed'")
        self.neg=base.NegFixture(self.neg.ledger.path)
        with self.assertRaisesRegex(r.ReceiptError,'dispatch_changed'):
            r.load_pending(self.neg,self.claim,self.prompt,encode=base.encode)

    def test_ack_only_not_pending_receipt(self):
        self.bind(); self.ack()
        self.assertIsNone(r.pending(self.neg,decode=base.json.loads))
        with self.assertRaisesRegex(r.ReceiptError,'already_bound'): self.bind()

    def test_duplicate_prepared_user_across_turns(self):
        self.bind()
        with closing(self.neg.ledger.connect()) as db,db:
            db.execute("INSERT INTO dynamic_cwa_responses(turn_id,snapshot_sha256,user_message_id) VALUES ('old','old-hash','user')")
        with self.assertRaisesRegex(r.ReceiptError,'duplicate_user'): self.ack()
        self.assertEqual(self.row(),(1,None,None,None,None))

    def test_existing_v1_receipt_migrates_without_fabricated_ack(self):
        raw=b'{"action":"wait"}'
        with closing(self.neg.ledger.connect()) as db,db:
            db.execute('DROP TABLE dynamic_cwa_responses')
            db.execute('''CREATE TABLE dynamic_cwa_responses(turn_id TEXT PRIMARY KEY,
                snapshot_sha256 TEXT NOT NULL,prompt_sha256 TEXT,conversation_id TEXT UNIQUE,
                user_message_id TEXT,assistant_message_id TEXT,raw_sha256 TEXT,raw BLOB,format_reason TEXT,
                FOREIGN KEY(turn_id) REFERENCES dynamic_turns(id))''')
            db.execute('INSERT INTO dynamic_cwa_responses VALUES(?,?,?,?,?,?,?,?,NULL)',
                (self.claim['id'],r.sha(base.encode(self.claim['snapshot'])),r.sha(r.render_prompt(self.prompt)),
                 'chat','user','assistant',r.sha(raw),raw))
            r.install(db); r.install(db)
        self.assertEqual(self.row(),(0,'user',None,None,raw))
        restored=r.load_pending(self.neg,self.claim,self.prompt,encode=base.encode)
        self.assertEqual(restored.decode(),{'action':'wait'})
        with self.assertRaises(r.ReceiptError): self.ack()

    def test_legacy_marker_never_authorizes_new_send(self):
        with closing(self.neg.ledger.connect()) as db,db:
            db.execute('UPDATE dynamic_cwa_responses SET dispatch_required=0')
        with self.assertRaisesRegex(r.ReceiptError,'already_bound'): self.bind()
        self.assertEqual(self.row(),(0,None,None,None,None))
