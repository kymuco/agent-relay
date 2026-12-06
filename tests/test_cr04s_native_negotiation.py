"""Full AgentRelay fixture integration; run only in the target checkout."""
from contextlib import closing
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cwa_decision_receipts as receipts
from collaboration_commitment_negotiation import run_turn
import test_collaboration_commitment_negotiation as fixtures


class NativeNegotiationReceiptTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.NegotiationTests(); self.addCleanup(self.f.doCleanups); self.f.setUp()
        self.sends=0
        self.prompts=[]

    def turn(self,n,raw=None,*,interrupt=False):
        def send(prompt,**kw):
            self.sends+=1
            self.prompts.append(prompt)
            kw['on_dispatch_identity'](dict(conversation_id=None,parent_message_id=f'root-{self.sends}',
                user_message_id=f'user-{self.sends}',temporary=True))
            if interrupt: raise KeyboardInterrupt()
            result=SimpleNamespace(text=raw,request=object(),submitted_user_message_id=f'user-{self.sends}',
                conversation=SimpleNamespace(conversation_id=f'temp-{self.sends}',message_id=f'assistant-{self.sends}'))
            return receipts.StreamDecision.from_admitted_stream(result,prompt)
        f=self.f
        return run_turn(n,f.control,object(),send,generation=f.gen,owners=f.owners,
                        permitted=f.permitted,temporary_decisions=True)

    def test_wrapped_offer_retains_raw_and_exact_ledger_admission(self):
        f=self.f; raw='<escape>'+json.dumps(f.offer())+'</escape>'
        self.assertTrue(self.turn(f.a,raw))
        self.assertEqual(f.view(f.a)['commitments'],[])
        with closing(f.a.ledger.connect()) as db:
            self.assertEqual(db.execute('SELECT raw,raw_sha256 FROM dynamic_cwa_responses').fetchone(),(raw.encode(),receipts.sha(raw)))
        self.assertIsNotNone(f.reserve(f.a)); self.assertIsNone(f.reserve(f.a)); self.assertEqual(self.sends,1)

    def test_interrupted_send_stays_ambiguous_even_if_context_recovery_enabled(self):
        f=self.f; f.a.context_required=True
        from collaboration_protocol import encode
        with closing(f.a.ledger.connect()) as db,db:
            for number in (1,2):
                db.execute("INSERT INTO dynamic_route_context VALUES (?,?,?,?)",
                           (99,number,f.now,encode({"usable":True})))
        with self.assertRaises(KeyboardInterrupt): self.turn(f.a,interrupt=True)
        n=f.node('ragna'); n.context_required=True
        self.assertFalse(self.turn(n,'{"action":"wait"}'))
        self.assertEqual(self.sends,1); self.assertIsNone(f.reserve(n))
        # Changing the route back to legacy does not reopen this intent.
        self.assertIsNone(n.claim(f.gen,f.owners))

    def test_receipt_restart_finishes_without_second_send(self):
        f=self.f; raw='<escape>'+json.dumps(f.offer())+'</escape>'
        with patch.object(f.a,'finish',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt): self.turn(f.a,raw)
        n=f.node('ragna')
        self.assertTrue(self.turn(n,'unexpected resend'))
        self.assertEqual(self.sends,1)
        self.assertIsNotNone(f.reserve(n)); self.assertIsNone(f.reserve(n))

    def test_one_repair_then_terminal_and_no_new_send(self):
        f=self.f
        self.assertTrue(self.turn(f.a,'{"action":}'))
        self.assertTrue(self.turn(f.a,'{"action":}'))
        self.assertFalse(self.turn(f.a,'{"action":"wait"}'))
        self.assertEqual(self.sends,2)
        self.assertIsNone(f.reserve(f.a))
        self.assertEqual(f.states(f.a)[-1][1],'format_failed')

    def test_stop_between_intent_and_dispatch_denies_generation(self):
        f=self.f
        calls=[]
        def send(prompt,**kw):
            f.control.stop()
            kw['on_dispatch_identity'](dict(conversation_id=None,parent_message_id='root',
                user_message_id='user',temporary=True))
            calls.append('generation')
        self.assertTrue(run_turn(f.a,f.control,object(),send,generation=f.gen,owners=f.owners,
                                permitted=f.permitted,temporary_decisions=True))
        self.assertEqual(calls,[])
        with closing(f.a.ledger.connect()) as db:
            self.assertEqual(db.execute('SELECT dispatch_sha256,raw FROM dynamic_cwa_responses').fetchone(),(None,None))
        self.assertIsNone(f.reserve(f.a))

    def test_missing_ack_does_not_admit_even_valid_response(self):
        f=self.f
        def send(prompt,**kw):
            self.sends+=1
            return receipts.StreamDecision.from_admitted_stream(SimpleNamespace(
                text=json.dumps(f.offer()),request=object(),submitted_user_message_id='user',
                conversation=SimpleNamespace(conversation_id='temp',message_id='assistant')),prompt)
        self.assertTrue(run_turn(f.a,f.control,object(),send,generation=f.gen,owners=f.owners,
                                permitted=f.permitted,temporary_decisions=True))
        self.assertIsNone(f.reserve(f.a))
        self.assertIsNone(f.a.claim(f.gen,f.owners))
        self.assertEqual(self.sends,1)

    def test_duplicate_keys_terminal_never_repair(self):
        f=self.f
        self.assertTrue(self.turn(f.a,'<escape>{"action":"wait","action":"offer"}</escape>'))
        self.assertFalse(self.turn(f.a,'{"action":"wait"}'))
        self.assertEqual(self.sends,1); self.assertIsNone(f.reserve(f.a))

    def test_cr07_typed_offer_contract_and_invalid_array_denial(self):
        f=self.f
        # Live experiment 11 used a valid JSON object with an invalid
        # supersedes array; keep the real ledger validator fail-closed.
        bad=f.offer(supersedes=[])
        bad["offer"].update(mode="development",paths=["a.py"])
        raw='<escape>'+json.dumps(bad)+'</escape>'
        self.assertTrue(self.turn(f.a,raw))
        self.assertIn('"dependencies":[],"supersedes":null',self.prompts[0])
        self.assertIn('supersedes is null for a new offer, never []',self.prompts[0])
        self.assertEqual(f.states(f.a),[("initial","format_failed")])
        self.assertIsNone(f.reserve(f.a))
        self.assertFalse(self.turn(f.a,'{"action":"wait"}'))
        self.assertEqual(self.sends,1)
        with closing(f.a.ledger.connect()) as db:
            self.assertEqual(db.execute('SELECT raw FROM dynamic_cwa_responses').fetchone(),(raw.encode(),))
        good=f.offer(performer="ragna",supersedes=None)
        good["offer"].update(mode="development",paths=["a.py"])
        self.assertTrue(self.turn(f.b,'<escape>'+json.dumps(good)+'</escape>'))
        p=f.reserve(f.b)
        self.assertIsNotNone(p)
        self.assertIsNone(f.reserve(f.b))

    def test_cr07_pre_upgrade_receipt_still_recovers_exactly_once(self):
        f=self.f
        raw='<escape>'+json.dumps(f.offer())+'</escape>'
        with patch("collaboration_commitment_negotiation.OFFER_CONTRACT",""), \
                patch.object(f.a,'finish',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.turn(f.a,raw)
        n=f.node('ragna')
        self.assertTrue(self.turn(n,'unexpected resend'))
        self.assertEqual(self.sends,1)
        self.assertIsNotNone(f.reserve(n))
        self.assertIsNone(f.reserve(n))
