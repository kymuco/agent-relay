"""Two local replicas and controlled publication receipts; no live effects."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from agent_control import ControlState
from collaboration_commitments import CommitmentLedger,SCHEMA,event
from collaboration_commitment_negotiation import Negotiation,run_turn,read_message,render_message
from collaboration_protocol import new_id,ProtocolError


class NegotiationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.now=1000
        self.accounts={"ragna":1,"wolfie":2}
        self.m=dict(schema=SCHEMA,id=new_id(),repository="example/repo",repository_id=99,
            participants=sorted(self.accounts),goal="Improve stability",criteria=["Evidence supports outcome"],
            paths=["a.py","b.py"],created_at=1000,deadline=2000,max_commitments=6,max_events=30)
        self.a=self.node("ragna")
        self.b=self.node("wolfie")
        self.control=ControlState(str(self.root/"control.json"))
        self.gen=self.control.generation()
        self.owners={42}
        self.calls=0
        for n in (self.a,self.b):
            n.ledger.register(self.m,owner=42,generation=self.gen,deadline=2000)
            n.enable(self.m["id"],owner=42,generation=self.gen,routes=[1,2],turn_limit=4)

    def node(self,actor):
        return Negotiation(CommitmentLedger(self.root/(actor+".db"),actor,self.accounts,clock=lambda:self.now))

    def permitted(self):
        return self.control.permits(self.gen)

    def turn(self,n,decision,hook=None,*,raw=False,cid=None):
        def send(prompt,**kw):
            self.calls+=1
            self.assertEqual(kw["purpose"],"collaboration.dynamic_negotiation")
            self.assertIsNone(kw["conversation"])
            if hook:
                hook()
            d=decision(json.loads(prompt.split("Data JSON:\n",1)[1])) if callable(decision) else decision
            return SimpleNamespace(text=d if raw else json.dumps(d),
                conversation=SimpleNamespace(conversation_id=cid or f"fixture-{self.calls}"))
        return run_turn(n,self.control,object(),send,generation=self.gen,owners=self.owners,permitted=self.permitted)

    def reserve(self,n):
        return self.control.admit(self.gen,lambda:n.reserve(self.gen,self.owners))

    def receive(self,n,p,rid,**kw):
        e=read_message(p["body"])
        args=dict(author_id=self.accounts[e["actor"]],repository=p["repository"],
                  repository_id=p["repository_id"],number=p["number"],remote_id=rid,
                  generation=self.gen,owners=self.owners)
        args.update(kw)
        return n.observe(p["body"],**args)

    def view(self,n):
        return n.ledger.view(self.m["id"],owner=42,generation=self.gen)

    def offer(self,performer="wolfie",supersedes=None):
        return dict(action="offer",number=2,text="Could you check the evidence before we change code?",
                    offer=dict(performer=performer,mode="analysis",goal="Analyze stability",
                        criteria=["Report limitations"],paths=[],dependencies=[],deadline=1900,supersedes=supersedes))

    def decision(self,kind,payload=None,number=2):
        return lambda s:dict(action=kind,number=number,text="I can take the analysis." if kind=="accept" else "I propose another approach.",
            commitment_id=s["actions"][0]["commitment_id"],payload=payload or {})

    def send_offer(self):
        self.assertTrue(self.turn(self.a,self.offer()))
        self.assertEqual(self.view(self.a)["commitments"],[])
        p=self.reserve(self.a)
        self.assertIsNotNone(p)
        self.assertIsNone(self.reserve(self.a))
        self.assertTrue(self.receive(self.a,p,101))
        self.assertTrue(self.receive(self.b,p,101))
        return p

    def test_sec01b3b_changed_turn_ceiling_cannot_claim(self):
        from collaboration_protocol import decode
        with closing(self.a.ledger.connect()) as db,db:
            raw=db.execute("SELECT authority FROM dynamic_negotiation").fetchone()[0]
            contract=decode(raw)
            self.assertEqual(contract["max_cognitive_turns"],4)
            self.assertFalse(contract["execution_authorized"])
            db.execute("UPDATE dynamic_negotiation SET turn_limit=5")
        self.assertFalse(self.turn(self.a,self.offer()))
        self.assertEqual(self.calls,0)

    def test_sec01b3b_changed_routes_block_reserved_publication(self):
        from collaboration_protocol import encode
        self.assertTrue(self.turn(self.a,self.offer()))
        p=self.a.reserve(self.gen,self.owners,tracked=True)
        self.assertIsNotNone(p)
        with closing(self.a.ledger.connect()) as db,db:
            db.execute("UPDATE dynamic_negotiation SET routes=?",(encode([1,2,3]),))
        self.assertFalse(self.a.begin_dispatch(p,self.gen,self.owners))
        with closing(self.a.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_dispatch").fetchone(),("prepared",))

    def test_sec01b3b_legacy_grant_retains_original_scope(self):
        with closing(self.a.ledger.connect()) as db,db:
            db.execute("UPDATE dynamic_negotiation SET authority=NULL")
        self.assertTrue(self.turn(self.a,self.offer()))
        p=self.reserve(self.a)
        self.assertEqual(p["number"],2)
        with closing(self.a.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT authority,used FROM dynamic_negotiation").fetchone(),(None,1))

    def test_sec01b3b_overbudget_scope_fails_closed(self):
        with closing(self.a.ledger.connect()) as db,db:
            db.execute("UPDATE dynamic_negotiation SET used=5")
        self.assertFalse(self.turn(self.a,self.offer()))
        self.assertEqual(self.calls,0)

    def states(self,n):
        with closing(n.ledger.connect()) as db:
            return db.execute("SELECT trigger,state FROM dynamic_turns ORDER BY rowid").fetchall()

    def test_sec02f8_format_recovery_accepts_once_after_two_paid_errors(self):
        self.send_offer()
        self.assertTrue(self.turn(self.b,"bad JSON",raw=True))
        self.assertIsNone(self.reserve(self.b))
        self.assertTrue(self.turn(self.b,{"action":"accept"}))
        self.assertIsNone(self.reserve(self.b))
        self.assertTrue(self.turn(self.b,self.decision("accept")))
        p=self.reserve(self.b)
        self.assertIsNotNone(p)
        self.assertIsNone(self.reserve(self.b))
        self.receive(self.b,p,102)
        self.receive(self.a,p,102)
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"accepted")
        self.assertFalse(self.view(self.b)["execution_authorized"])
        self.assertFalse(self.turn(self.b,{"action":"wait"}))
        with closing(self.b.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(3,))
            self.assertEqual(db.execute("SELECT count(*) FROM dynamic_outbox").fetchone(),(1,))
        self.assertEqual([s for t,s in self.states(self.b) if t!="initial"],
                         ["format_recoverable","format_recoverable","queued"])

    def test_sec02f8_recovery_budget_exhausted_and_not_reset_by_restart(self):
        for _ in range(3):
            self.assertTrue(self.turn(self.a,"not json",raw=True))
        self.a=self.node("ragna")
        self.assertFalse(self.turn(self.a,self.offer()))
        self.assertIsNone(self.reserve(self.a))
        self.assertEqual([s for t,s in self.states(self.a)],["format_recoverable"]*3)
        self.assertEqual(self.calls,3)

    def test_sec02f8_invalid_route_and_duplicate_keys_are_terminal(self):
        self.send_offer()
        self.assertTrue(self.turn(self.b,self.decision("accept",number=1)))
        self.assertFalse(self.turn(self.b,self.decision("accept")))
        self.assertIsNone(self.reserve(self.b))
        self.assertIn("format_failed",[s for _,s in self.states(self.b)])

    def test_sec02f8_duplicate_keys_never_recover(self):
        self.assertTrue(self.turn(self.a,'{"action":"wait","action":"wait"}',raw=True))
        self.assertFalse(self.turn(self.a,self.offer()))
        self.assertEqual(self.states(self.a),[("initial","format_failed")])

    def test_sec02f8_failed_identity_cannot_be_reused(self):
        self.assertTrue(self.turn(self.a,"bad JSON",raw=True,cid="same"))
        self.assertTrue(self.turn(self.a,self.offer(),cid="same"))
        self.assertIsNone(self.reserve(self.a))
        self.assertFalse(self.turn(self.a,self.offer()))
        self.assertEqual([s for _,s in self.states(self.a)],["format_recoverable","identity_failed"])

    def test_sec02f8_revocation_during_recovery_prevents_event(self):
        self.assertTrue(self.turn(self.a,"bad JSON",raw=True))
        self.assertTrue(self.turn(self.a,self.offer(),hook=self.control.stop))
        self.assertIsNone(self.reserve(self.a))
        self.assertFalse(self.turn(self.a,self.offer()))

    def test_sec02f8_wait_remains_terminal_for_current_trigger(self):
        self.assertTrue(self.turn(self.a,"bad JSON",raw=True))
        self.assertTrue(self.turn(self.a,{"action":"wait"}))
        self.assertFalse(self.turn(self.a,self.offer()))
        self.assertIsNone(self.reserve(self.a))

    def test_sec02f8_legacy_failure_is_not_promoted(self):
        q=self.a.claim(self.gen,self.owners)
        self.a.fail(q,"format_failed")
        self.a=self.node("ragna")
        self.assertFalse(self.turn(self.a,self.offer()))

    def test_q01_offer_and_accept_in_existing_pr(self):
        self.send_offer()
        self.assertTrue(self.turn(self.b,self.decision("accept")))
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"offered")
        p=self.reserve(self.b)
        self.assertEqual(p["number"],2)
        self.assertTrue(p["body"].startswith("I can take the analysis."))
        self.assertTrue(self.receive(self.b,p,102))
        self.assertTrue(self.receive(self.a,p,102))
        self.assertEqual(self.view(self.a),self.view(self.b))
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"accepted")
        self.assertFalse(self.view(self.a)["execution_authorized"])
        self.assertTrue(self.turn(self.a,{"action":"wait"}))
        self.assertFalse(self.turn(self.a,{"action":"wait"}))
        self.assertFalse(self.turn(self.b,{"action":"wait"}))

    def test_q02_plain_prose_and_forged_author_not_formal_acceptance(self):
        p=self.send_offer()
        self.assertFalse(self.b.observe("I accept the task.",author_id=2,repository="example/repo",
            repository_id=99,number=2,remote_id=202,generation=self.gen,owners=self.owners))
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"offered")
        with self.assertRaises(ProtocolError):
            self.receive(self.b,p,101,author_id=2)
        with self.assertRaises(ProtocolError):
            self.receive(self.b,p,101,number=9)
        with self.assertRaises(ProtocolError):
            self.receive(self.b,p,101,repository_id=100)
        self.assertFalse(self.receive(self.b,p,101))
        with self.assertRaisesRegex(ProtocolError,"negotiation_duplicate_route"):
            self.receive(self.b,p,202)

    def test_q03_lost_receipt_restart_and_exact_authored_body(self):
        self.turn(self.a,self.offer())
        p=self.reserve(self.a)
        self.a=self.node("ragna")
        self.assertIsNone(self.reserve(self.a))
        self.assertFalse(self.turn(self.a,self.offer()))
        altered={**p,"body":"Edited "+p["body"]}
        with self.assertRaisesRegex(ProtocolError,"negotiation_unreserved_self"):
            self.receive(self.a,altered,101)
        self.assertTrue(self.receive(self.a,p,101))
        self.assertFalse(self.receive(self.a,p,101))
        self.assertEqual(len(self.view(self.a)["commitments"]),1)

    def test_q04_decline_and_new_counteroffer(self):
        self.send_offer()
        self.turn(self.b,self.decision("decline",{"reason":"I prefer to review the implementation"}))
        p=self.reserve(self.b)
        self.receive(self.b,p,102)
        self.receive(self.a,p,102)
        cid=self.view(self.a)["commitments"][0]["id"]
        self.turn(self.a,self.offer(performer="ragna",supersedes=cid))
        # Supersession must preserve parties. A self-assignment here is not
        # a valid replacement for the original bilateral obligation.
        self.assertIsNone(self.reserve(self.a))
        self.assertEqual(len(self.view(self.a)["commitments"]),1)

    def test_q05_existing_thread_affinity(self):
        self.send_offer()
        self.turn(self.b,self.decision("accept",number=1))
        self.assertIsNone(self.reserve(self.b))
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"offered")
        with closing(self.b.ledger.connect()) as db:
            self.assertIn(("format_failed",),db.execute("SELECT state FROM dynamic_turns").fetchall())

    def test_q06_stop_during_cognition_and_expiry(self):
        self.turn(self.a,self.offer(),hook=self.control.stop)
        self.assertIsNone(self.reserve(self.a))
        self.assertEqual(self.view(self.a)["commitments"],[])
        self.now=2000
        self.assertIsNone(self.b.claim(self.gen,self.owners))

    def test_q07_interrupted_turn_not_replayed_and_no_grant_reset(self):
        self.assertIsNotNone(self.a.claim(self.gen,self.owners))
        self.a=self.node("ragna")
        self.assertFalse(self.turn(self.a,self.offer()))
        self.assertFalse(self.a.enable(self.m["id"],owner=42,generation=self.gen,routes=[1,2],turn_limit=4))
        with self.assertRaisesRegex(ProtocolError,"negotiation_grant_conflict"):
            self.a.enable(self.m["id"],owner=42,generation=self.gen,routes=[1,2],turn_limit=8)
        with closing(self.a.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(1,))

    def test_q08_causal_out_of_order_delivery(self):
        self.turn(self.a,self.offer())
        p=self.reserve(self.a)
        self.receive(self.b,p,101)
        self.turn(self.b,self.decision("accept"))
        q=self.reserve(self.b)
        self.receive(self.b,q,102)
        with self.assertRaisesRegex(ProtocolError,"negotiation_reply_route"):
            self.receive(self.a,q,102)
        self.receive(self.a,p,101)
        self.assertTrue(self.receive(self.a,q,102))
        self.assertEqual(self.view(self.a),self.view(self.b))

    def test_q09_valid_counteroffer_after_decline(self):
        self.send_offer()
        self.turn(self.b,self.decision("decline",{"reason":"Need narrower scope"}))
        p=self.reserve(self.b)
        self.receive(self.b,p,102)
        self.receive(self.a,p,102)
        cid=self.view(self.a)["commitments"][0]["id"]
        d=self.offer(supersedes=cid)
        d["offer"]["goal"]="Inspect only the transition cases"
        self.turn(self.a,d)
        q=self.reserve(self.a)
        self.assertIsNotNone(q)
        self.receive(self.a,q,103)
        self.receive(self.b,q,103)
        self.assertEqual(self.view(self.a),self.view(self.b))
        self.assertEqual(len(self.view(self.a)["commitments"]),2)
